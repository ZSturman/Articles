"""Translate explicitly approved Notion articles into the repository's article folders.

Guarantees:
- Only rows whose *current* Notion content matches `Approval Fingerprint` are
  written. A mismatch withdraws the approval (never restored automatically).
- A folder is created or updated only when it belongs to the same Notion page
  (`notionPageId`). Existing articles, images, canonical URLs, `publishedAt`,
  and `.publish-state.json` are never overwritten or reset.
- Hand edits to a synced article, uncommitted changes, and slug collisions are
  reported as conflicts instead of being overwritten.
- The written file carries `approvedFingerprint` = the publisher's repository
  fingerprint of exactly what was written, re-verified after writing and after
  the pre-commit hook. If approval is later withdrawn in Notion, an unpublished
  repository copy loses its approval (`status: draft`).
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

import frontmatter
import requests

from publish.approval import APPROVAL_KEY, approval_status, repository_fingerprint
from publish.discover import _parse_article

from .digest import stable_url
from .markdown import NOTION_IMAGE, normalize_slug, notion_to_repository
from .notion import STATUS, ArticlePage, ArticlesDatabase, plain

PLATFORM_KEYS = {"dev": "DEV", "hashnode": "Hashnode", "medium": "Medium"}
FRONTMATTER_ORDER = ["title", "summary", "tags", "series", "platform", "one liner", "projects", "cover_image", "updatedAt", "status",
                     "publishAfter", "publishedAt", "approvedAt", "notionPageId", APPROVAL_KEY]


class SyncConflict(RuntimeError):
    pass


def _yaml_scalar(value: Any) -> str:
    text = str(value)
    if text == "" or re.search(r"[:#\[\]{},&*!|>'\"%@`]", text) or text.strip() != text or text.lower() in ("true", "false", "null", "yes", "no"):
        return json.dumps(text, ensure_ascii=False)
    return text


def serialize(metadata: dict[str, Any], body: str) -> str:
    ordered = [k for k in FRONTMATTER_ORDER if k in metadata] + [k for k in metadata if k not in FRONTMATTER_ORDER]
    lines = ["---"]
    for key in ordered:
        value = metadata[key]
        if value is None:
            continue
        if isinstance(value, list):
            lines.append(f"{key}: [{', '.join(_yaml_scalar(v) for v in value)}]")
        else:
            lines.append(f"{key}: {_yaml_scalar(value)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n" + body.strip() + "\n"


def parse_text(slug: str, text: str):
    """Parse candidate file text exactly as the publisher will."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / slug
        folder.mkdir()
        (folder / "index.md").write_text(text, encoding="utf-8")
        article = _parse_article(folder, folder / "index.md")
    if article is None:
        raise SyncConflict("The generated index.md could not be parsed by the publisher")
    return article


def with_approval(slug: str, metadata: dict[str, Any], body: str) -> str:
    unsigned = {k: v for k, v in metadata.items() if k != APPROVAL_KEY}
    fingerprint = repository_fingerprint(parse_text(slug, serialize(unsigned, body)))
    text = serialize({**unsigned, APPROVAL_KEY: fingerprint}, body)
    approved, reason = approval_status(parse_text(slug, text))
    if not approved:
        raise SyncConflict(f"Approval could not be recorded for {slug}: {reason}")
    return text


def _safe_name(alt: str, url: str, used: set[str]) -> str:
    path_name = unquote(Path(urlsplit(url).path).name) or "image.png"
    stem, suffix = os.path.splitext(path_name)
    suffix = suffix.lower() or mimetypes.guess_extension(mimetypes.guess_type(path_name)[0] or "") or ".png"
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("_") or "image"
    name, n = base + suffix, 2
    while name in used:
        name, n = f"{base}_{n}{suffix}", n + 1
    used.add(name)
    return name


@dataclass
class SyncResult:
    page_id: str
    title: str
    action: str
    slug: str = ""
    detail: str = ""

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class Repository:
    def __init__(self, root: Path, runner: Callable = subprocess.run) -> None:
        self.root = root
        self.run = runner

    def git(self, *args: str, check: bool = True) -> str:
        result = self.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, timeout=120)
        if check and result.returncode != 0:
            raise SyncConflict(f"git {' '.join(args[:2])} failed: {(result.stderr or result.stdout).strip()[:300]}")
        return result.stdout

    def dirty(self, slug: str) -> bool:
        return bool(self.git("status", "--porcelain", "--", slug).strip())

    def commit(self, slug: str, message: str) -> None:
        self.git("add", "--", slug)
        if not self.git("diff", "--cached", "--name-only", "--", slug).strip():
            return
        self.git("commit", "-m", message, "--", slug)


class Syncer:
    def __init__(self, db: ArticlesDatabase, config: dict, *, dry_run: bool = False, download: Callable[[str], bytes] | None = None,
                 repository: Repository | None = None) -> None:
        self.db = db
        self.config = config
        self.dry_run = dry_run
        self.root = Path(config["repo_root"])
        self.repo = repository or Repository(self.root)
        self.download = download or self._download
        self.state_path = Path(config["state_directory"]) / "synced.json"
        self.synced: dict[str, str] = json.loads(self.state_path.read_text()) if self.state_path.is_file() else {}

    @staticmethod
    def _download(url: str) -> bytes:
        response = requests.get(url, timeout=120)
        response.raise_for_status()
        return response.content

    def _save_state(self) -> None:
        if self.dry_run:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.synced, indent=2, sort_keys=True))
        tmp.replace(self.state_path)

    def _status(self, page: ArticlePage, **values: Any) -> None:
        if not self.dry_run:
            self.db.client.update(page.id, self.db.props(**values))

    def existing_by_page(self) -> dict[str, tuple[str, dict]]:
        found = {}
        for folder in sorted(self.root.iterdir()):
            index = folder / "index.md"
            if folder.is_dir() and index.is_file() and not folder.name.startswith("."):
                try:
                    meta = frontmatter.load(str(index)).metadata
                except Exception:
                    continue
                page_id = str(meta.get("notionPageId") or "").replace("-", "")
                if page_id:
                    found[page_id] = (folder.name, meta)
        return found

    def project_labels(self, page: ArticlePage) -> str:
        labels = []
        for project_id in page.project_ids[:6]:
            try:
                project = self.db.client.page(project_id)
            except Exception:
                continue
            title = next((plain(v) for v in project.get("properties", {}).values() if v.get("type") == "title"), "")
            if title:
                labels.append(f"{title} ({project.get('url', '')})")
        return ", ".join(labels)

    def run(self) -> list[dict]:
        lock_path = Path(self.config["state_directory"]) / "sync.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db.schema.require("approval", "slug", "sync", "sync_error", "status")
            rows = self.db.all_rows()
            linked = self.existing_by_page()
            results = []
            for page in rows:
                try:
                    result = self.sync_page(page, linked)
                except SyncConflict as exc:
                    result = SyncResult(page.id, page.title, "conflict", page.slug, str(exc))
                    self._status(page, sync="Conflict", sync_error=str(exc)[:1800])
                except Exception as exc:
                    result = SyncResult(page.id, page.title, "error", page.slug, f"{type(exc).__name__}: {str(exc)[:300]}")
                    self._status(page, sync="Error", sync_error=result.detail)
                if result:
                    results.append(result.as_dict())
            self._save_state()
            if not self.dry_run and self.config.get("sync_push") and any(r["action"] in ("written", "withdrawn") for r in results):
                self.repo.git("push")
            return results

    def sync_page(self, page: ArticlePage, linked: dict[str, tuple[str, dict]]) -> SyncResult | None:
        compact = page.id.replace("-", "")
        linked_slug, linked_meta = linked.get(compact, (None, None))
        if not page.approval:
            if linked_slug:
                return self.withdraw(page, linked_slug, linked_meta, "approval was removed in Notion")
            return None
        if page.review_decision == "Declined" or page.status not in (STATUS["approved"], STATUS["scheduled"], STATUS["published"]):
            return None
        _, markdown, meta = self.db.load(page.id)
        if meta.get("truncated"):
            raise SyncConflict("Notion returned a truncated Markdown body; the article was not synced")
        digest = page.digest(markdown)
        if digest != page.approval:
            # The approved version no longer exists in Notion: withdraw, never re-approve.
            self._status(page, approval="", approved_at="", status=STATUS["reviewing"], sync="Error",
                         sync_error="Content changed after approval. Review it and Mark Ready again.")
            if linked_slug:
                self.withdraw(page, linked_slug, linked_meta, "content changed after approval")
            return SyncResult(page.id, page.title, "approval_withdrawn", linked_slug or "", "Content changed after approval")
        if self.synced.get(compact) == digest and linked_slug and approval_status(_parse_article(self.root / linked_slug, self.root / linked_slug / "index.md"))[0]:
            return None  # Already synced; nothing changed.
        slug = linked_slug or page.slug or normalize_slug(page.title)
        folder = self.root / slug
        if folder.exists() and not linked_slug:
            raise SyncConflict(f"The folder {slug}/ already holds a different article; set a unique Repository Slug")
        if folder.exists():
            if self.repo.dirty(slug):
                raise SyncConflict(f"{slug}/ has uncommitted local changes; commit or discard them first")
            existing = _parse_article(folder, folder / "index.md")
            recorded = str(linked_meta.get(APPROVAL_KEY, "") or "")
            if existing and recorded and repository_fingerprint(existing) != recorded:
                raise SyncConflict(f"{slug}/index.md was edited outside Notion after it was synced; reconcile it before syncing")
        text, images = self.render(page, markdown, slug, linked_meta or {})
        if self.dry_run:
            return SyncResult(page.id, page.title, "would_write", slug, f"{len(images)} image(s)")
        folder.mkdir(exist_ok=True)
        previous = (folder / "index.md").read_text(encoding="utf-8") if (folder / "index.md").exists() else None
        for name, data in images:
            target = folder / "images" / name
            target.parent.mkdir(exist_ok=True)
            if not target.exists() or target.read_bytes() != data:
                target.write_bytes(data)
        tmp = folder / "index.md.tmp"
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(folder / "index.md")
        if self.config.get("sync_commit", True):
            try:
                self.repo.commit(slug, f"Sync approved article: {page.title}")
            except SyncConflict:
                if previous is None:
                    shutil.rmtree(folder)
                else:
                    (folder / "index.md").write_text(previous, encoding="utf-8")
                raise
        # The pre-commit hook may rewrite files; the committed copy must still be approved.
        approved, reason = approval_status(_parse_article(folder, folder / "index.md"))
        if not approved:
            raise SyncConflict(f"The repository tooling changed {slug}/index.md after sync ({reason}); it will not publish")
        self.synced[compact] = digest
        self._status(page, slug=slug, sync="Synced", sync_error="", status=STATUS["scheduled"] if page.post_on and page.status != STATUS["published"] else page.status)
        return SyncResult(page.id, page.title, "written", slug, "committed" if self.config.get("sync_commit", True) else "written")

    def render(self, page: ArticlePage, markdown: str, slug: str, existing: dict) -> tuple[str, list[tuple[str, bytes]]]:
        used: set[str] = set()
        folder_images = self.root / slug / "images"
        if folder_images.is_dir():
            used.update(p.name for p in folder_images.iterdir())
        images: list[tuple[str, bytes]] = []
        by_stable: dict[str, str] = {}

        def fetch(url: str, alt: str) -> str:
            key = stable_url(url)
            if key in by_stable:
                return by_stable[key]
            data = self.download(url)
            digest = hashlib.sha256(data).hexdigest()
            for existing_file in (folder_images.iterdir() if folder_images.is_dir() else []):
                if existing_file.is_file() and hashlib.sha256(existing_file.read_bytes()).hexdigest() == digest:
                    by_stable[key] = f"images/{existing_file.name}"
                    return by_stable[key]
            name = _safe_name(alt, url, used)
            images.append((name, data))
            by_stable[key] = f"images/{name}"
            return by_stable[key]

        def replace(match: re.Match) -> str:
            url = match["url"]
            if "amazonaws.com" not in url and "notion" not in url:
                return match.group(0)
            return f"![{match['alt']}]({fetch(url, match['alt'])})"

        body = notion_to_repository(NOTION_IMAGE.sub(replace, markdown))
        cover = existing.get("cover_image") or ""
        if page.cover:
            cover = fetch(page.cover, page.cover_name or "cover")
        metadata: dict[str, Any] = {k: v for k, v in existing.items() if k not in (APPROVAL_KEY,)}
        metadata.update({
            "title": page.title, "summary": page.summary, "tags": page.tags, "series": page.series or None,
            "platform": page.platforms or existing.get("platform") or None, "one liner": page.one_liner or existing.get("one liner") or None,
            "projects": self.project_labels(page) or existing.get("projects") or None, "cover_image": cover or None,
            "updatedAt": date.today().isoformat(), "status": "ready to post", "publishAfter": (page.post_on or "")[:10] or None,
            "approvedAt": page.approved_at[:10] if page.approved_at else date.today().isoformat(), "notionPageId": page.id.replace("-", ""),
        })
        # publishedAt and canonical_url are owned by the publisher / existing article and are never rewritten here.
        for key in ("publishedAt", "canonical_url"):
            if key in existing:
                metadata[key] = existing[key]
        metadata = {k: v for k, v in metadata.items() if v not in (None, "", [])}
        return with_approval(slug, metadata, body), images

    def withdraw(self, page: ArticlePage, slug: str, meta: dict, why: str) -> SyncResult:
        if meta.get("publishedAt"):
            return SyncResult(page.id, page.title, "kept_published", slug, f"{why}; the published version stays as approved")
        if not meta.get(APPROVAL_KEY) and str(meta.get("status", "")).lower() != "ready to post":
            return SyncResult(page.id, page.title, "unchanged", slug, "already unapproved")
        if self.dry_run:
            return SyncResult(page.id, page.title, "would_withdraw", slug, why)
        index = self.root / slug / "index.md"
        post = frontmatter.load(str(index))
        metadata = {k: v for k, v in post.metadata.items() if k not in (APPROVAL_KEY, "approvedAt")}
        metadata["status"] = "draft"
        index.write_text(serialize(metadata, post.content), encoding="utf-8")
        self.synced.pop(page.id.replace("-", ""), None)
        if self.config.get("sync_commit", True):
            self.repo.commit(slug, f"Withdraw approval: {page.title}")
        return SyncResult(page.id, page.title, "withdrawn", slug, why)
