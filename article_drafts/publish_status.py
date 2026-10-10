"""Mirror publishing results back to Notion.

Reads `.publish-state.json` and article frontmatter from `origin/<branch>`
(the GitHub Actions publisher commits results there), falling back to the
working tree. Writes only the Content Manager properties (platform URLs,
Published At, Publishing Status, Repository Slug); for rows created by this
pipeline it also sets `posted` and `status = published`. It never changes
article files or publish state.
"""
from __future__ import annotations

import json
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

import frontmatter

from .markdown import normalize_slug
from .notion import STATUS, ArticlePage, ArticlesDatabase

PLATFORMS = {"devto": ("devto_url", "DEV"), "hashnode": ("hashnode_url", "Hashnode"), "medium": ("medium_url", "Medium")}
REQUESTED = {"dev": "devto", "devto": "devto", "hashnode": "hashnode", "medium": "medium"}


class RepoSnapshot:
    def __init__(self, root: Path, branch: str = "main", runner: Callable = subprocess.run, fetch: bool = True) -> None:
        self.root, self.run = root, runner
        self.ref = None
        if fetch:
            self._git("fetch", "--quiet", "origin", branch)
        if self._git("rev-parse", "--verify", "--quiet", f"origin/{branch}") is not None:
            self.ref = f"origin/{branch}"

    def _git(self, *args: str) -> str | None:
        try:
            result = self.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        return result.stdout if result.returncode == 0 else None

    def read(self, path: str) -> str | None:
        if self.ref:
            text = self._git("show", f"{self.ref}:{path}")
            if text is not None:
                return text
        target = self.root / path
        return target.read_text(encoding="utf-8") if target.is_file() else None

    def slugs(self) -> list[str]:
        if self.ref:
            listing = self._git("ls-tree", "-d", "--name-only", self.ref)
            if listing is not None:
                return [s for s in listing.split() if self.read(f"{s}/index.md") is not None]
        return sorted(p.name for p in self.root.iterdir() if (p / "index.md").is_file())


def classify(state: dict, meta: dict, today: date | None = None) -> dict[str, Any]:
    published = {p: state[p] for p in PLATFORMS if isinstance(state.get(p), dict) and state[p].get("url")}
    requested = {REQUESTED[str(n).strip().lower()] for n in (meta.get("platform") or []) if str(n).strip().lower() in REQUESTED}
    if published:
        status = "Published" if not requested or requested <= set(published) else "Partially Published"
    else:
        status = "Not Published"
        due = str(meta.get("publishAfter") or "")[:10]
        if str(meta.get("status", "")).lower() == "ready to post" and meta.get("approvedFingerprint") and due:
            try:
                if date.fromisoformat(due) <= (today or date.today()) - timedelta(days=2):
                    status = "Failed"
            except ValueError:
                pass
    first = min((v.get("published_at", "") for v in published.values() if v.get("published_at")), default="")
    return {"status": status, "urls": {p: v["url"] for p, v in published.items()},
            "published_at": str(meta.get("publishedAt") or first[:10] or "")}


def refresh(db: ArticlesDatabase, root: Path, *, dry_run: bool, snapshot: RepoSnapshot | None = None) -> list[dict]:
    db.schema.require("slug", "publishing", "devto_url", "hashnode_url", "medium_url", "published_at")
    snapshot = snapshot or RepoSnapshot(root)
    state = json.loads(snapshot.read(".publish-state.json") or "{}")
    rows = db.all_rows()
    by_slug = {r.slug: r for r in rows if r.slug}
    by_id = {r.id.replace("-", ""): r for r in rows}
    by_title = {}
    for r in rows:
        by_title.setdefault(normalize_slug(r.title), []).append(r)
    results = []
    for slug in snapshot.slugs():
        text = snapshot.read(f"{slug}/index.md") or ""
        try:
            meta = frontmatter.loads(text).metadata
        except Exception:
            continue
        row = by_slug.get(slug) or by_id.get(str(meta.get("notionPageId", "")).replace("-", ""))
        if row is None:
            candidates = by_title.get(normalize_slug(str(meta.get("title", "")))) or []
            row = candidates[0] if len(candidates) == 1 else None
        if row is None:
            results.append({"slug": slug, "action": "unmatched"})
            continue
        info = classify(state.get(slug, {}), meta)
        updates: dict[str, Any] = {"publishing": info["status"]}
        for platform, (role, _) in PLATFORMS.items():
            updates[role] = info["urls"].get(platform, "")
        if info["published_at"]:
            updates["published_at"] = info["published_at"]
        if not row.slug:
            updates["slug"] = slug
        managed = bool(row.approval) or bool(meta.get("notionPageId"))
        if managed and info["urls"]:
            updates["posted"] = True
            if row.status in (STATUS["approved"], STATUS["scheduled"]):
                updates["status"] = STATUS["published"]
        changes = changed(db, row, updates)
        if changes and not dry_run:
            db.client.update(row.id, changes)
        results.append({"slug": slug, "page_id": row.id, "title": row.title, "publishing_status": info["status"],
                        "action": ("would_update" if dry_run else "updated") if changes else "unchanged",
                        "changed": sorted(changes)})
    return results


def changed(db: ArticlesDatabase, row: ArticlePage, updates: dict[str, Any]) -> dict:
    props = db.props(**updates)
    current = row.raw.get("properties", {})
    out = {}
    for name, value in props.items():
        existing = current.get(name, {})
        kind = existing.get("type")
        if kind == "url" and (existing.get("url") or None) == value.get("url"):
            continue
        if kind == "select" and ((existing.get("select") or {}).get("name") == (value.get("select") or {}).get("name")):
            continue
        if kind == "status" and ((existing.get("status") or {}).get("name") == value["status"]["name"]):
            continue
        if kind == "checkbox" and existing.get("checkbox") == value.get("checkbox"):
            continue
        if kind == "date" and ((existing.get("date") or {}).get("start") or "")[:10] == ((value.get("date") or {}).get("start") or "")[:10]:
            continue
        if kind == "rich_text" and "".join(p.get("plain_text", "") for p in existing.get("rich_text", [])) == "".join(p["text"]["content"] for p in value["rich_text"]):
            continue
        out[name] = value
    return out
