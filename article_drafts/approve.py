"""Explicit, version-bound article approval. Recording a decision only; never publishes."""
from __future__ import annotations

import re
from typing import Any

from .notion import STATUS, ArticlesDatabase, NotionError, now_iso


class ApprovalRefused(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def markdown_problems(markdown: str) -> list[str]:
    problems = []
    if markdown.count("```") % 2:
        problems.append("an unclosed code block")
    if re.search(r"(?m)^#\s", markdown):
        problems.append("a level-1 heading in the body (the title is the H1)")
    if re.search(r"\[\[image:\d+\]\]", markdown):
        problems.append("an unresolved image placeholder")
    if re.search(r"/Users/[^/\s]+/", markdown):
        problems.append("a private local path")
    return problems


def describe(db: ArticlesDatabase, page_id: str) -> dict[str, Any]:
    page, markdown, meta = db.load(page_id)
    digest = page.digest(markdown)
    return {"page_id": page.id, "review_digest": digest, "approval_fingerprint": page.approval,
            "approval_valid": bool(page.approval) and page.approval == digest and page.status in (STATUS["approved"], STATUS["scheduled"], STATUS["published"]),
            "article_status": page.status, "truncated": bool(meta.get("truncated")), "blockers": blockers(page, markdown, meta),
            "last_edited_time": page.last_edited_time}


def blockers(page, markdown: str, meta: dict) -> list[str]:
    found = []
    if meta.get("truncated") or meta.get("unknown_block_ids"):
        found.append("Notion could not return the complete article as Markdown")
    if not page.title:
        found.append("the article has no title")
    if not page.summary:
        found.append("the article has no summary")
    if len(markdown.strip()) < 200:
        found.append("the article body is empty or too short")
    found.extend(f"the body contains {p}" for p in markdown_problems(markdown))
    return found


def approve(db: ArticlesDatabase, page_id: str, expected_digest: str) -> dict[str, Any]:
    db.schema.require("approval", "approved_at", "sync", "sync_error", "review", "status")
    page, markdown, meta = db.load(page_id)
    digest = page.digest(markdown)
    if not expected_digest or digest != expected_digest:
        raise ApprovalRefused("changed", "The article changed in Notion after you reviewed it. Reload it and review the current version.")
    problems = blockers(page, markdown, meta)
    if problems:
        raise ApprovalRefused("not_publishable", "Not approved: " + "; ".join(problems) + ".")
    approved_at = now_iso()
    db.client.update(page.id, db.props(approval=digest, approved_at=approved_at, status=STATUS["approved"], review="",
                                      sync="Pending Sync", sync_error=""))
    after, after_md, _ = db.load(page_id)
    if after.digest(after_md) != expected_digest or after.approval != digest:
        db.client.update(page.id, db.props(approval="", approved_at="", status=STATUS["reviewing"], sync="Not Synced"))
        raise ApprovalRefused("changed", "The article changed while it was being approved. Approval was withdrawn; review it again.")
    return {"page_id": page.id, "approval_fingerprint": digest, "approved_at": approved_at, "status": STATUS["approved"],
            "post_on": after.post_on or None}


def revoke(db: ArticlesDatabase, page_id: str) -> dict[str, Any]:
    page, _, _ = db.load(page_id)
    db.client.update(page.id, db.props(approval="", approved_at="", status=STATUS["reviewing"]))
    # The next sync withdraws approval from an unpublished repository copy.
    return {"page_id": page.id, "status": STATUS["reviewing"]}


__all__ = ["ApprovalRefused", "approve", "revoke", "describe", "NotionError"]
