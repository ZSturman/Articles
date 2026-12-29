"""Local article storage. Markdown is canonical; editorial checkpoints stay private."""
from __future__ import annotations
import copy
import fcntl
import hashlib
import json
import re
import shutil
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import unquote, urlsplit
import frontmatter


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def file_times(folder):
    """Created/modified times for recency sorting; not part of the revision or review digest."""
    paths = [p for p in (folder / "index.md", folder / ".editor.json") if p.exists()]
    stats = [p.stat() for p in paths]
    iso = lambda value: datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
    created = min(getattr(s, "st_birthtime", s.st_mtime) for s in stats)
    return iso(created), iso(max(s.st_mtime for s in stats))


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8", "replace")
    return hashlib.sha256(value).hexdigest()


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(text, encoding="utf-8", errors="replace")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def slugify(title):
    return re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")[:110] or "untitled"


NOTION_ID = re.compile(r"(?i)[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}")


def public_id(article_id):
    """The ID a public release carries. IDs imported from Notion contain the page ID, so they are hashed."""
    match = re.fullmatch(r"local-([0-9a-f]{32})", str(article_id))
    if not match or "aec94" not in match[1][:9]:
        return article_id
    return "local-" + hashlib.sha256(article_id.encode()).hexdigest()[:32]


def public_projects(value, manifest=""):
    """Project references without Notion IDs: website slugs where the project is public, else dropped."""
    slugs = {}
    if manifest and Path(manifest).expanduser().is_file():
        data = json.loads(Path(manifest).expanduser().read_text(encoding="utf-8"))
        slugs = {p["id"].replace("-", ""): p["slug"] for p in data if p.get("id") and p.get("slug")}
    result = []
    for entry in value if isinstance(value, list) else [value] if value else []:
        ids = NOTION_ID.findall(str(entry))
        result += [slugs[i.replace("-", "").lower()] for i in ids if i.replace("-", "").lower() in slugs] if ids else [entry]
    return list(dict.fromkeys(result))


def assets(folder, body, cover=""):
    """Hash referenced local assets; refuse traversal, symlinks out, and missing images."""
    refs = [cover] + re.findall(r'!\[[^\]]*\]\(([^)\n]+)\)', body)
    refs += re.findall(r'<(?:img|video|source)\b[^>]*src=[\"\']([^\"\']+)', body, re.I)
    result = {}
    for raw in refs:
        if not raw:
            continue
        raw = raw.strip().strip("<>")
        parsed = urlsplit(raw)
        if parsed.scheme in ("https", "http"):
            # External URLs remain explicit and visible; migration localizes Notion files.
            if "notion" in parsed.netloc or "amazonaws" in parsed.netloc:
                raise ValueError("Download the temporary Notion image before approving")
            continue
        if parsed.scheme or raw.startswith("/"):
            raise ValueError("Article media must use a relative local path")
        relative = unquote(parsed.path)
        if any(part.startswith(".") for part in Path(relative).parts) or Path(relative).suffix.lower() not in (
                ".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".svg", ".heic", ".tiff", ".tif", ".mp4", ".webm", ".mov"):
            raise ValueError(f"Unsafe article media asset: {relative}")
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder.resolve()) or not path.is_file():
            raise ValueError(f"Missing or unsafe article asset: {relative}")
        result[relative] = digest(path.read_bytes())
    return dict(sorted(result.items()))


class LocalStore:
    def __init__(self, config):
        self.config = config
        self.root = Path(config["repo_root"]).expanduser().resolve()

    @contextmanager
    def lock(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / ".article-editor.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def folders(self):
        for category in ("drafts", "archive", "published"):
            base = self.root / category
            if base.is_dir():
                yield from sorted(p.parent for p in base.glob("*/index.md") if p.resolve().is_relative_to(self.root) and not p.parent.name.startswith("."))
        # Legacy public articles remain readable during migration.
        yield from sorted(p.parent for p in self.root.glob("*/index.md")
                          if p.parent.name not in ("drafts", "archive", "published") and not p.parent.name.startswith("."))

    def folder(self, article_id):
        for folder in self.folders():
            meta = frontmatter.load(folder / "index.md").metadata
            base_id = str(meta.get("articleId", "legacy:" + folder.name))
            visible_id = "archived:" + base_id if folder.parent.name == "archive" else base_id
            if visible_id == article_id:
                return folder
        raise ValueError("Local article was not found; refresh the workspace")

    def read(self, folder):
        index_bytes = (folder / "index.md").read_bytes()
        post = frontmatter.loads(index_bytes.decode("utf-8"))
        state_path = folder / ".editor.json"
        state_bytes = state_path.read_bytes() if state_path.exists() else b""
        state = json.loads(state_bytes) if state_bytes else {
            "phase": 5, "complete": True, "imported": True, "outline": [], "sections": {}, "media": []}
        raw = index_bytes + state_bytes
        try:
            asset_hashes = assets(folder, post.content, str(post.get("cover_image", "")))
            asset_error = ""
        except ValueError as exc:
            asset_hashes, asset_error = {}, str(exc)
        revision = digest(raw + json.dumps(asset_hashes, sort_keys=True).encode())
        meta = copy.deepcopy(post.metadata)
        meta.setdefault("canonical_url", "https://zacharysturman.com/articles/" + str(meta.get("slug", folder.name)))
        review = digest({"metadata": {k: v for k, v in meta.items() if k not in
                        ("approvedFingerprint", "approvedAssetHashes", "approvalDigest", "approvedAt", "status", "publishAfter", "publishedAt", "updatedAt")},
                        "body": post.content, "assets": asset_hashes})
        external = bool(state.get("body_hash") and state["body_hash"] != digest(post.content))
        state["external_edit"] = external
        published = folder.parent.name == "published" or (folder.parent == self.root and bool(meta.get("publishedAt")))
        approved = meta.get("approvalDigest", "") == review and not asset_error
        from publish.state import PublishState
        public_state = PublishState(self.root)
        slug = str(meta.get("slug", folder.name))
        platform_urls = {p: public_state.get_platform_url(slug, p) or "" for p in ("devto", "hashnode", "medium")}
        base_id = str(meta.get("articleId", "legacy:" + folder.name))
        visible_id = "archived:" + base_id if folder.parent.name == "archive" else base_id
        created_at, modified_at = file_times(folder)
        return {"platform_urls": platform_urls, "id": visible_id, "created_at": created_at, "modified_at": modified_at, "path": str(folder / "index.md"),
                "directory": str(folder), "category": folder.parent.name if folder.parent != self.root else "published",
                "slug": str(meta.get("slug", folder.name)), "title": str(meta.get("title", folder.name)),
                "summary": str(meta.get("summary", "")), "tags": meta.get("tags", []), "projects": meta.get("projects", []),
                "cover": str((folder / str(meta["cover_image"])).resolve()) if meta.get("cover_image") and not urlsplit(str(meta["cover_image"])).scheme else str(meta.get("cover_image", "")),
                "markdown": post.content, "metadata": meta, "workspace": state, "revision": revision, "review_digest": review,
                "approval": review if approved else "", "status": "published" if published else ("ready to publish" if approved else "draft"),
                "asset_error": asset_error, "post_on": str(meta.get("publishAfter", "")), "published_at": str(meta.get("publishedAt", "")),
                "platforms": meta.get("platform", ["DEV", "Hashnode"]), "declined": folder.parent.name == "archive"}

    def get(self, article_id):
        return self.read(self.folder(article_id))

    def list(self):
        items, errors = [], []
        for folder in self.folders():
            try:
                items.append(self.read(folder))
            except Exception as exc:
                errors.append(f"{folder.name}: {exc}")
        # Prefer editorial working copies when a released snapshot has the same ID.
        items.sort(key=lambda a: a["category"] != "drafts")
        unique = {public_id(a["id"]): a for a in reversed(items)}
        return {"status": "ok", "articles": list(unique.values()), "warnings": errors}

    def create(self, request, records, report, voice):
        article_id = "local-" + uuid.uuid4().hex
        folder = self.root / "drafts" / article_id
        state = {"version": 1, "phase": 1, "complete": False, "request": request, "context": records,
                 "selected_context": [r["id"] for r in records[:24]] + [r["id"] for r in records[24:] if r["kind"] == "author_note"], "context_report": report, "voice": voice,
                 "selected_voice": [v["slug"] for v in voice if v.get("preferred")], "outline": [], "sections": {},
                 "transitions": {}, "media": [], "warnings": [], "overall_approved": False}
        meta = {"articleId": article_id, "slug": slugify((request.get("idea") or {}).get("title", "untitled")),
                "title": (request.get("idea") or {}).get("title", "Untitled article"), "summary": "", "tags": [],
                "projects": [(request["project"].get("title", "") if str(request["project"].get("id", "")).startswith("project:") else request["project"]["id"])] if request.get("project") else [], "platform": ["DEV", "Hashnode"], "status": "draft"}
        folder.mkdir(parents=True)
        self.write(folder, meta, "", state)
        return self.read(folder)

    def write(self, folder, meta, body, state, expected=None):
        if expected and self.read(folder)["revision"] != expected:
            raise ValueError("Article changed after loading; refresh before saving")
        if (folder / "index.md").exists():
            history = folder / ".history" / (stamp().replace(":", "-") + ".json")
            atomic(history, json.dumps({"markdown": (folder / "index.md").read_text(),
                                      "state": (folder / ".editor.json").read_text() if (folder / ".editor.json").exists() else None}, ensure_ascii=False))
        meta = {**meta, "updatedAt": stamp()}
        state = copy.deepcopy(state)
        state.pop("external_edit", None)
        state["body_hash"] = digest(body.strip())
        atomic(folder / "index.md", frontmatter.dumps(frontmatter.Post(body.strip(), **meta)) + "\n")
        atomic(folder / ".editor.json", json.dumps(state, ensure_ascii=False, indent=2, default=str))

    def save(self, article, *, body=None, state=None, metadata=None, revoke=True):
        folder = Path(article["directory"])
        if article["category"] not in ("drafts", "archive"):
            raise ValueError("Create a working revision before editing a published snapshot")
        meta = {**article["metadata"], **(metadata or {})}
        if revoke:
            for key in ("approvedFingerprint", "approvedAssetHashes", "approvalDigest", "approvedAt"):
                meta.pop(key, None)
            meta["status"] = "draft"
        self.write(folder, meta, article["markdown"] if body is None else body, state or article["workspace"], article["revision"])
        return self.read(folder)

    def next_publication_date(self, article_id, now=None):
        tz = ZoneInfo(self.config.get("timezone", "America/Los_Angeles"))
        now = now or datetime.now(tz)
        dates = []
        for folder in self.folders():
            other = self.read(folder)
            if other["id"] == article_id or other["declined"] or not (other["approval"] or other["status"] == "published"):
                continue
            raw = other.get("published_at") or other.get("post_on")
            if not raw:
                continue
            try:
                value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                dates.append(value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz))
            except ValueError:
                continue
        candidate = max(dates) + timedelta(days=2) if dates else None
        return candidate if candidate and candidate > now else (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)

    def approve(self, article, review_digest):
        if review_digest != article["review_digest"]:
            raise ValueError("Article changed since review; review the current version")
        if not article["workspace"].get("complete") or not article["markdown"].strip():
            raise ValueError("Finish all five editorial phases before marking ready")
        if article["declined"] or article["asset_error"]:
            raise ValueError(article["asset_error"] or "Restore the archived article before approval")
        from publish.discover import _parse_article
        from publish.approval import repository_fingerprint
        meta = {**article["metadata"], "status": "ready to post", "approvalDigest": review_digest,
                "approvedAt": stamp(), "approvedAssetHashes": assets(Path(article["directory"]), article["markdown"], article["metadata"].get("cover_image", ""))}
        if not article["approval"] and not article["metadata"].get("publishedAt"):  # revisions keep their date
            meta["publishAfter"] = self.next_publication_date(article["id"]).isoformat()
        parsed = _parse_article(Path(article["directory"]), Path(article["path"]))
        meta.setdefault("canonical_url", "https://zacharysturman.com/articles/" + article["slug"])
        parsed.canonical_url = meta["canonical_url"]
        parsed.raw_frontmatter = meta
        meta["approvedFingerprint"] = repository_fingerprint(parsed)
        result = self.save(article, metadata=meta, revoke=False)
        return {"status": "ok", "approval_fingerprint": result["approval"], "article": result}

    def archive(self, article, restore=False):
        if article["category"] not in ("drafts", "archive"):
            raise ValueError("Published snapshots cannot be archived; create a working revision first")
        folder = Path(article["directory"])
        destination = self.root / ("drafts" if restore else "archive") / folder.name
        if destination == folder:
            return article
        if destination.exists():
            raise ValueError("Destination already exists")
        self.save(article)
        destination.parent.mkdir(parents=True, exist_ok=True)
        folder.rename(destination)
        return self.read(destination)

    def revise(self, article):
        if article["category"] == "drafts":
            return article
        source = Path(article["directory"])
        destination = self.root / "drafts" / article["slug"]
        if destination.exists():
            current = self.read(destination)
            if current["id"] != article["id"]:
                raise ValueError("A different working article already owns this slug")
            return current
        destination.mkdir(parents=True)
        for relative in assets(source, article["markdown"], article["metadata"].get("cover_image", "")):
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / relative, target)
        meta = {**article["metadata"], "articleId": article["id"], "status": "draft"}
        for key in ("approvedFingerprint", "approvedAssetHashes", "approvalDigest", "approvedAt"):
            meta.pop(key, None)
        state = {**article["workspace"], "imported": True, "complete": True, "overall_approved": True}
        self.write(destination, meta, article["markdown"], state)
        return self.read(destination)

    def release(self, article):
        """Prepare a public snapshot only. Never commit, push, deploy or cross-post."""
        if not article["approval"]:
            raise ValueError("Mark the current article ready before preparing a release")
        if article["post_on"]:
            tz = ZoneInfo(self.config.get("timezone", "America/Los_Angeles"))
            scheduled = datetime.fromisoformat(article["post_on"].replace("Z", "+00:00"))
            if scheduled.tzinfo is None:
                scheduled = scheduled.replace(tzinfo=tz)
            if scheduled > datetime.now(tz):
                raise ValueError("Scheduled article stays private until its release date and time")
        slug = slugify(article["slug"])
        destination = self.root / "published" / slug
        if destination.exists():
            existing = frontmatter.load(destination / "index.md")
            existing_id = str(existing.get("articleId", "legacy:" + destination.name))
            same_notion = bool(existing.get("notionPageId") and existing.get("notionPageId") == article["metadata"].get("notionPageId"))
            if existing_id not in (article["id"], public_id(article["id"])) and not same_notion:
                raise ValueError("Another article owns this published slug")
        staging = self.root / "drafts" / (".release-" + uuid.uuid4().hex)
        staging.mkdir(parents=True)
        try:
            for relative in assets(Path(article["directory"]), article["markdown"], article["metadata"].get("cover_image", "")):
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(Path(article["directory"]) / relative, target)
            public_keys = {"articleId", "slug", "title", "summary", "tags", "projects", "platform", "series", "cover_image",
                           "canonical_url", "publishAfter", "status", "approvedAt", "approvedFingerprint", "approvedAssetHashes",
                           "approvalDigest", "publishedAt", "updatedAt", "one liner", "link to repo"}
            meta = {**{k: v for k, v in article["metadata"].items() if k in public_keys},
                    "articleId": public_id(article["id"]),
                    "projects": public_projects(article["metadata"].get("projects"), self.config.get("portfolio_projects_manifest", "")),
                    "siteReleaseAt": stamp(), "publishedAt": article["metadata"].get("publishedAt") or stamp()[:10],
                    "publishAfter": article["metadata"].get("publishAfter") or datetime.now().astimezone().date().isoformat()}
            atomic(staging / "index.md", frontmatter.dumps(frontmatter.Post(article["markdown"], **meta)) + "\n")
            if self.get(article["id"])["revision"] != article["revision"]:
                raise ValueError("Article changed during release preparation")
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                backup = self.root / "archive" / ("release-" + slug + "-" + uuid.uuid4().hex[:8])
                backup.parent.mkdir(parents=True, exist_ok=True)
                destination.rename(backup)
            staging.rename(destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return {"path": str(destination), "slug": slug, "git_paths": [str(destination.relative_to(self.root))], "prepared_only": True}
