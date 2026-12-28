"""Idempotent read-only Notion export. Never changes Notion, approves, commits or publishes."""
from pathlib import Path
import json
import shutil
from urllib.parse import urlsplit
import frontmatter
from .local import LocalStore, atomic, stamp
from .markdown import notion_to_repository
from .digest import stable_url
from .sync import NOTION_IMAGE, _safe_name
from .services import Services


def migrate(config):
    store = LocalStore(config)
    services = Services(config, with_model=False)
    backup = store.root / "migration-backups" / "notion"
    backup.mkdir(parents=True, exist_ok=True)
    results = []
    with store.lock():
        # Preserve public slugs and platform state while moving the existing public corpus.
        for index in list(store.root.glob("*/index.md")):
            if index.parent.name in ("drafts", "archive", "published"):
                continue
            post = frontmatter.load(index)
            slug = index.parent.name
            public = bool(post.get("publishedAt"))
            target = store.root / ("published" if public else "drafts") / slug
            if target.exists():
                raise ValueError(f"Migration destination already exists: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            index.parent.rename(target)
            results.append({"slug": slug, "action": "moved", "category": target.parent.name})
        # Renamed, archived or idea-only records were already imported under another path.
        imported = {str(frontmatter.load(p).get("notionPageId", "")) for name in ("drafts", "archive", "ideas")
                    for p in (store.root / name).glob("*/index.md")}
        for page in services.db.all_rows():
            article_id = "local-" + page.id.replace("-", "")
            destination = store.root / ("archive" if page.review_decision == "Declined" else "drafts") / article_id
            if (destination / "index.md").exists() or page.id.replace("-", "") in imported:
                results.append({"id": article_id, "action": "already_imported"})
                continue
            body = services.client.markdown(page.id)
            atomic(backup / (page.id + ".json"), json.dumps({"page": page.raw, "markdown": body}, ensure_ascii=False, indent=2))
            if body.get("truncated"):
                results.append({"id": article_id, "action": "error", "reason": "Notion returned a truncated body; the backup is preserved"})
                continue
            staging = store.root / "drafts" / (".import-" + article_id)
            staging.mkdir(parents=True, exist_ok=True)
            used, localized = set(), {}
            errors = []
            def fetch(url, name):
                if stable_url(url) in localized:
                    return localized[stable_url(url)]
                try:
                    import requests
                    response = requests.get(url, timeout=45)
                    response.raise_for_status()
                    if not response.headers.get("content-type", "").startswith("image/"):
                        raise ValueError("Image reference returned non-image content")
                    filename = _safe_name(name, url, used)
                    path = staging / "images" / filename
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(response.content)
                    localized[stable_url(url)] = "images/" + filename
                    return "images/" + filename
                except Exception as exc:
                    errors.append(f"Image {name or 'attachment'}: {type(exc).__name__}")
                    return url
            markdown = NOTION_IMAGE.sub(lambda m: f"![{m['alt']}]({fetch(m['url'], m['alt'])})", body.get("markdown", ""))
            cover = fetch(page.cover, page.cover_name or "cover") if page.cover else ""
            meta = {"articleId": article_id, "notionPageId": page.id.replace("-", ""), "notionSourceURL": page.url,
                    "slug": page.slug or __import__('article_drafts.local', fromlist=['slugify']).slugify(page.title),
                    "title": page.title, "summary": page.summary, "tags": page.tags, "projects": page.project_ids,
                    "platform": page.platforms, "series": page.series, "publishAfter": (page.post_on or "")[:10], "status": "draft"}
            if cover:
                meta["cover_image"] = cover
            state = {"version": 1, "phase": 5, "complete": True, "imported": True, "outline": [], "sections": {}, "transitions": {},
                     "media": [], "warnings": errors, "overall_approved": True, "migration_source": page.url}
            store.write(staging, meta, notion_to_repository(markdown), state)
            destination.parent.mkdir(parents=True, exist_ok=True)
            staging.rename(destination)
            results.append({"id": article_id, "action": "imported", "warnings": errors})
        atomic(backup / "migration-report.json", json.dumps({"created_at": stamp(), "results": results}, indent=2))
    return {"status": "ok", "results": results, "backup": str(backup), "notion_writes": 0}
