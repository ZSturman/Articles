"""Shared fakes. Nothing here reaches Notion, LM Studio, git remotes, or publishing platforms."""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

from article_drafts.config import DEFAULTS, load_config

REPO = Path(__file__).resolve().parents[1]
DEFAULTS["social_drafts_src"] = load_config()["social_drafts_src"]
sys.path.insert(0, DEFAULTS["social_drafts_src"])  # shared Social Drafts components

from article_drafts.notion import ADDED, EXISTING, ArticlesDatabase, Schema  # noqa: E402

SCHEMA_PROPS = {name: {"id": f"id-{name}", "type": kind} for name, kind in [v[:2] for v in EXISTING.values()] + [v[:2] for v in ADDED.values()]}


def prop(kind: str, value):
    if kind in ("title", "rich_text"):
        return {"type": kind, kind: [{"plain_text": value, "text": {"content": value}}] if value else []}
    if kind in ("select", "status"):
        return {"type": kind, kind: {"name": value} if value else None}
    if kind == "multi_select":
        return {"type": kind, kind: [{"name": v} for v in value or []]}
    if kind == "date":
        return {"type": kind, kind: {"start": value} if value else None}
    if kind == "checkbox":
        return {"type": kind, kind: bool(value)}
    if kind == "url":
        return {"type": kind, kind: value or None}
    if kind == "relation":
        return {"type": kind, kind: [{"id": v} for v in value or []]}
    if kind == "files":
        return {"type": kind, kind: value or []}
    return {"type": kind}


def article_page(page_id="page-1", **values):
    defaults = {"Name": "A Real Article Title", "summary": "A summary of the article that is long enough to be useful here.",
                "tags": ["Python"], "status": "draft", "post on": "", "posted": False, "platform": ["DEV"]}
    defaults.update(values)
    props = {}
    for name, spec in SCHEMA_PROPS.items():
        props[name] = prop(spec["type"], defaults.get(name))
    return {"id": page_id, "url": f"https://notion.so/{page_id}", "last_edited_time": "2026-10-10T10:00:00.000Z",
            "parent": {"type": "data_source_id", "data_source_id": "ds", "database_id": "00000000000000000000000000000000"},
            "properties": props}


class FakeNotionClient:
    def __init__(self):
        self.pages: dict[str, dict] = {}
        self.markdowns: dict[str, str] = {}
        self.updates: list[tuple[str, dict]] = []

    def add(self, page: dict, markdown: str):
        self.pages[page["id"]] = page
        self.markdowns[page["id"]] = markdown

    def page(self, page_id):
        return copy.deepcopy(self.pages[page_id])

    def markdown(self, page_id):
        return {"markdown": self.markdowns[page_id], "truncated": False, "unknown_block_ids": []}

    def query(self, source, payload=None, max_pages=20):
        return [copy.deepcopy(p) for p in self.pages.values()]

    def update(self, page_id, properties):
        self.updates.append((page_id, properties))
        page = self.pages[page_id]
        for name, value in properties.items():
            kind = SCHEMA_PROPS.get(name, {}).get("type") or next(iter(value))
            if kind in ("rich_text", "title"):
                text = "".join(p["text"]["content"] for p in value[kind])
                page["properties"][name] = prop(kind, text)
            elif kind in ("select", "status"):
                page["properties"][name] = prop(kind, (value[kind] or {}).get("name"))
            elif kind == "date":
                page["properties"][name] = prop(kind, (value[kind] or {}).get("start"))
            else:
                page["properties"][name] = {"type": kind, kind: value[kind]}
        return {}


@pytest.fixture
def fake_db():
    client = FakeNotionClient()
    db = object.__new__(ArticlesDatabase)
    db.client, db.config, db.database_id, db.source = client, dict(DEFAULTS), "00000000000000000000000000000000", "ds"
    db.schema = Schema(SCHEMA_PROPS)
    return db
