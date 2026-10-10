"""Notion access for the existing articles database (`posts`).

Schema handling is additive and name-based with stable-ID fallbacks: existing
properties keep their meaning, new properties are added only when missing,
and a name collision with a different type stops the run instead of guessing.
"""
from __future__ import annotations

import mimetypes
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import dotenv_values

from .digest import article_review_fields, review_digest

NOTION_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2026-03-11"

# Existing properties (user-owned meanings preserved).
EXISTING = {
    "title": ("Name", "title"),
    "summary": ("summary", "rich_text"),
    "tags": ("tags", "multi_select"),
    "projects": ("projects", "relation"),
    "cover": ("cover image", "files"),
    "date": ("post on", "date"),
    "status": ("status", "status"),
    "posted": ("posted", "checkbox"),
    "platform": ("platform", "multi_select"),
    "series": ("series", "select"),
    "one_liner": ("one liner", "rich_text"),
}
# Properties added for Content Manager (created idempotently by ensure_schema).
ADDED = {
    "approval": ("Approval Fingerprint", "rich_text", {"rich_text": {}}),
    "approved_at": ("Approved At", "date", {"date": {}}),
    "review": ("Review Decision", "select", {"select": {"options": [{"name": "Declined", "color": "gray"}]}}),
    "slug": ("Repository Slug", "rich_text", {"rich_text": {}}),
    "publishing": ("Publishing Status", "select", {"select": {"options": [
        {"name": "Not Published", "color": "default"}, {"name": "Partially Published", "color": "yellow"},
        {"name": "Published", "color": "green"}, {"name": "Failed", "color": "red"}]}}),
    "sync": ("Sync Status", "select", {"select": {"options": [
        {"name": "Not Synced", "color": "default"}, {"name": "Pending Sync", "color": "blue"}, {"name": "Synced", "color": "green"},
        {"name": "Conflict", "color": "orange"}, {"name": "Error", "color": "red"}]}}),
    "sync_error": ("Sync Error", "rich_text", {"rich_text": {}}),
    "devto_url": ("DEV URL", "url", {"url": {}}),
    "hashnode_url": ("Hashnode URL", "url", {"url": {}}),
    "medium_url": ("Medium URL", "url", {"url": {}}),
    "published_at": ("Published At", "date", {"date": {}}),
}
STATUS = {"draft": "draft", "reviewing": "reviewing", "approved": "ready to publish", "scheduled": "scheduled", "published": "published"}


class NotionError(RuntimeError):
    pass


class NotionClient:
    def __init__(self, token: str, timeout: int = 30, session: requests.Session | None = None) -> None:
        if not token:
            raise NotionError("NOTION_TOKEN is not configured")
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION})
        self.timeout = timeout

    @classmethod
    def from_config(cls, config: dict) -> "NotionClient":
        token = dotenv_values(config["notion_env_path"]).get("NOTION_TOKEN") or ""
        return cls(token, int(config.get("notion_timeout_seconds", 30)))

    def request(self, method: str, path: str, payload: dict | None = None, *, safe_retry: bool | None = None) -> dict:
        # Reads and idempotent PATCHes may retry; page/file creation never retries blindly.
        retry = safe_retry if safe_retry is not None else (method in ("GET", "PATCH") or path.endswith("/query"))
        for attempt in range(4):
            try:
                response = self.session.request(method, NOTION_BASE + path, json=payload, timeout=self.timeout)
            except requests.RequestException as exc:
                if retry and attempt < 3:
                    time.sleep(2 ** attempt)
                    continue
                raise NotionError(f"Notion {method} {path} failed: {type(exc).__name__}") from exc
            if response.status_code == 429 or response.status_code >= 500:
                if retry and attempt < 3:
                    time.sleep(float(response.headers.get("Retry-After", 2 ** attempt)))
                    continue
            if not response.ok:
                raise NotionError(f"Notion {method} {path} returned HTTP {response.status_code}: {' '.join(response.text.split())[:400]}")
            return response.json() if response.content else {}
        raise NotionError("Notion retry loop exhausted")

    # Convenience wrappers
    def page(self, page_id: str) -> dict:
        return self.request("GET", f"/pages/{page_id}")

    def update(self, page_id: str, properties: dict) -> dict:
        return self.request("PATCH", f"/pages/{page_id}", {"properties": properties})

    def markdown(self, page_id: str) -> dict:
        return self.request("GET", f"/pages/{page_id}/markdown")

    def replace_markdown(self, page_id: str, markdown: str) -> dict:
        return self.request("PATCH", f"/pages/{page_id}/markdown", {"type": "replace_content", "replace_content": {"new_str": markdown}})

    def data_source(self, database_id: str) -> str:
        sources = self.request("GET", f"/databases/{database_id}").get("data_sources") or []
        if len(sources) != 1:
            raise NotionError(f"Database {database_id} must expose exactly one data source")
        return sources[0]["id"]

    def query(self, data_source: str, payload: dict | None = None, max_pages: int = 20) -> list[dict]:
        rows, cursor = [], None
        for _ in range(max_pages):
            body = dict(payload or {}, page_size=100)
            if cursor:
                body["start_cursor"] = cursor
            data = self.request("POST", f"/data_sources/{data_source}/query", body)
            rows.extend(data.get("results", []))
            if not data.get("has_more"):
                return rows
            cursor = data.get("next_cursor")
            if not cursor:
                raise NotionError("Incomplete Notion pagination")
        raise NotionError("Notion query exceeded the page limit")

    def upload_file(self, path: Path) -> str:
        """Upload a local image with Notion's file upload API; returns the file_upload id."""
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        created = self.request("POST", "/file_uploads", {"mode": "single_part", "filename": path.name, "content_type": content_type}, safe_retry=False)
        upload_id = created["id"]
        headers = {k: v for k, v in self.session.headers.items() if k.lower() != "content-type"}
        with path.open("rb") as handle:
            response = requests.post(f"{NOTION_BASE}/file_uploads/{upload_id}/send", headers=headers,
                                     files={"file": (path.name, handle, content_type)}, timeout=max(self.timeout, 120))
        if not response.ok:
            raise NotionError(f"Notion file upload returned HTTP {response.status_code}")
        return upload_id


# ── Property helpers ─────────────────────────────────────────────────────────

def plain(prop: dict | None) -> str:
    if not prop:
        return ""
    kind = prop.get("type")
    value = prop.get(kind)
    if kind in ("title", "rich_text"):
        return "".join(part.get("plain_text", "") for part in value or [])
    if kind in ("select", "status"):
        return (value or {}).get("name", "")
    if kind == "date":
        return (value or {}).get("start") or ""
    if kind == "url":
        return value or ""
    if kind == "checkbox":
        return "true" if value else "false"
    return ""


def rich_text(value: str) -> dict:
    text = value or ""
    chunks = [text[i:i + 1900] for i in range(0, len(text), 1900)] or []
    return {"rich_text": [{"type": "text", "text": {"content": chunk}} for chunk in chunks]}


def files_value(prop: dict | None) -> list[dict]:
    return list((prop or {}).get("files") or [])


def file_url(item: dict) -> str:
    kind = item.get("type")
    return ((item.get(kind) or {}).get("url") or "") if kind in ("file", "external") else ""


class Schema:
    """Resolves logical roles to the live property names (renames via property_map or property IDs)."""

    def __init__(self, properties: dict[str, dict], overrides: dict[str, str] | None = None) -> None:
        self.properties = properties
        self.names: dict[str, str] = {}
        overrides = overrides or {}
        for role, spec in {**{k: v[:2] for k, v in EXISTING.items()}, **{k: v[:2] for k, v in ADDED.items()}}.items():
            wanted, kind = overrides.get(role, spec[0]), spec[1]
            matches = [n for n, p in properties.items() if n.casefold() == wanted.casefold() or p.get("id") == wanted]
            if len(matches) == 1 and properties[matches[0]]["type"] == kind:
                self.names[role] = matches[0]
            elif matches:
                raise NotionError(f"Articles property {matches[0]!r} has type {properties[matches[0]]['type']}, expected {kind}; set property_map")

    def missing_added(self) -> dict[str, dict]:
        return {ADDED[role][0]: ADDED[role][2] for role in ADDED if role not in self.names}

    def require(self, *roles: str) -> None:
        missing = [r for r in roles if r not in self.names]
        if missing:
            raise NotionError("Articles database is missing properties for: " + ", ".join(missing) + ". Run `python -m article_drafts ensure-schema`.")

    def __getitem__(self, role: str) -> str:
        return self.names[role]

    def has(self, role: str) -> bool:
        return role in self.names


@dataclass
class ArticlePage:
    id: str
    url: str
    last_edited_time: str
    title: str
    summary: str
    tags: list[str]
    cover: str
    cover_name: str
    project_ids: list[str]
    post_on: str
    status: str
    posted: bool
    platforms: list[str]
    series: str
    one_liner: str
    approval: str
    approved_at: str
    review_decision: str
    slug: str
    publishing_status: str
    sync_status: str
    raw: dict = field(repr=False, default_factory=dict)

    @classmethod
    def parse(cls, page: dict, schema: Schema) -> "ArticlePage":
        p = page.get("properties", {})

        def get(role: str) -> dict:
            return p.get(schema.names.get(role, ""), {})
        cover_items = files_value(get("cover"))
        return cls(
            id=page["id"], url=page.get("url", ""), last_edited_time=page.get("last_edited_time", ""),
            title=plain(get("title")).strip(), summary=plain(get("summary")).strip(),
            tags=[o.get("name", "") for o in (get("tags").get("multi_select") or [])],
            cover=file_url(cover_items[0]) if cover_items else "", cover_name=cover_items[0].get("name", "") if cover_items else "",
            project_ids=[r["id"] for r in (get("projects").get("relation") or [])],
            post_on=plain(get("date")), status=plain(get("status")), posted=bool(get("posted").get("checkbox")),
            platforms=[o.get("name", "") for o in (get("platform").get("multi_select") or [])],
            series=plain(get("series")), one_liner=plain(get("one_liner")), approval=plain(get("approval")).strip(),
            approved_at=plain(get("approved_at")), review_decision=plain(get("review")), slug=plain(get("slug")).strip(),
            publishing_status=plain(get("publishing")), sync_status=plain(get("sync")), raw=page)

    def digest(self, markdown: str) -> str:
        return review_digest(article_review_fields(title=self.title, summary=self.summary, tags=self.tags, cover=self.cover, markdown=markdown))


class ArticlesDatabase:
    def __init__(self, client: NotionClient, config: dict) -> None:
        self.client = client
        self.config = config
        self.database_id = config["articles_database_id"].replace("-", "")
        self.source = client.data_source(self.database_id)
        self.schema = Schema(client.request("GET", f"/data_sources/{self.source}")["properties"], config.get("property_map"))

    def ensure_schema(self, *, dry_run: bool) -> dict[str, Any]:
        missing = self.schema.missing_added()
        if missing and not dry_run:
            self.client.request("PATCH", f"/data_sources/{self.source}", {"properties": missing})
            self.schema = Schema(self.client.request("GET", f"/data_sources/{self.source}")["properties"], self.config.get("property_map"))
        return {"database_id": self.database_id, "added": sorted(missing), "dry_run": dry_run}

    def owns(self, page: dict) -> bool:
        parent = page.get("parent", {})
        ids = {str(parent.get(k, "")).replace("-", "") for k in ("data_source_id", "database_id")}
        return self.database_id in ids or self.source.replace("-", "") in ids

    def load(self, page_id: str) -> tuple[ArticlePage, str, dict]:
        page = self.client.page(page_id)
        if not self.owns(page):
            raise NotionError("This page is not in the configured Articles database")
        if page.get("in_trash") or page.get("archived"):
            raise NotionError("This page is in the Notion trash")
        md = self.client.markdown(page_id)
        return ArticlePage.parse(page, self.schema), md.get("markdown", ""), md

    def all_rows(self) -> list[ArticlePage]:
        return [ArticlePage.parse(p, self.schema) for p in self.client.query(self.source)]

    def props(self, **values: Any) -> dict:
        """Build a property update from role=value pairs, ignoring roles absent from the schema."""
        out: dict[str, Any] = {}
        for role, value in values.items():
            if not self.schema.has(role):
                continue
            name, kind = self.schema[role], self.schema.properties[self.schema[role]]["type"]
            if kind == "rich_text":
                out[name] = rich_text(value or "")
            elif kind == "title":
                out[name] = {"title": [{"type": "text", "text": {"content": (value or "")[:1900]}}]}
            elif kind == "select":
                out[name] = {"select": {"name": value} if value else None}
            elif kind == "status":
                out[name] = {"status": {"name": value}}
            elif kind == "multi_select":
                out[name] = {"multi_select": [{"name": str(v).replace(",", " ")[:100]} for v in value or []]}
            elif kind == "date":
                out[name] = {"date": {"start": value} if value else None}
            elif kind == "url":
                out[name] = {"url": value or None}
            elif kind == "checkbox":
                out[name] = {"checkbox": bool(value)}
            elif kind == "relation":
                out[name] = {"relation": [{"id": v} for v in value or []]}
        return out


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
