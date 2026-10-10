"""review-digest-v1 for Notion article content (shared with Content Manager's ReviewDigest.swift)."""
from __future__ import annotations

import hashlib
import re

SIGNED_QUERY = re.compile(r"\?X-Amz-[^\s)\"'<>#]*")


def review_digest(fields: list[tuple[str, str]]) -> str:
    lines = []
    for key, value in fields:
        text = (value or "").replace("\r\n", "\n")
        lines.append(f"{key}={len(text.encode('utf-8'))}:{text}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def stable_url(url: str) -> str:
    """Notion file URLs are re-signed on every read; the path identifies the file."""
    return SIGNED_QUERY.sub("", url or "")


def normalize_markdown(markdown: str) -> str:
    text = stable_url((markdown or "").replace("\r\n", "\n"))
    return "\n".join(line.rstrip() for line in text.split("\n")).strip()


def article_review_fields(*, title: str, summary: str, tags: list[str], cover: str, markdown: str) -> list[tuple[str, str]]:
    return [
        ("title", (title or "").strip()),
        ("summary", (summary or "").strip()),
        ("tags", ",".join(tags)),
        ("cover", stable_url(cover)),
        ("body", normalize_markdown(markdown)),
    ]
