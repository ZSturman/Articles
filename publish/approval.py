"""Explicit manual approval, verified at the publishing boundary.

`status: ready to post` alone no longer authorizes a platform request. The
article must also carry `approvedFingerprint`, written only by the approved
Notion-to-repository sync (`article_drafts sync`) after a person confirmed
"Mark Ready" for exactly this content. Any later change to the publishable
content (title, summary, tags, cover image, canonical URL, series, or body)
changes the fingerprint and blocks first publication, scheduled publication,
forced republishing, and updates to already-published posts until it is
approved again.

This is unrelated to `.publish-state.json`'s `content_hash`, which hashes the
whole file to detect changes and is left exactly as before. Fields that do not
change what readers see (`status`, `publishAfter`, `publishedAt`, `updatedAt`,
`approvedFingerprint`, `approvedAt`, `notionPageId`, ...) are excluded, so
writing `publishedAt` after a successful publish never invalidates approval.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .discover import Article

APPROVAL_KEY = "approvedFingerprint"
FINGERPRINT_VERSION = 1


def normalize_body(body: str) -> str:
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def _tags(value: Any) -> list[str]:
    if isinstance(value, str):
        return [t.strip() for t in value.split(",") if t.strip()]
    if isinstance(value, list):
        return [str(t).strip() for t in value if str(t).strip()]
    return []


def fingerprint_payload(*, title: str, summary: str, tags: Any, cover_image: str, canonical_url: str, series: str, body: str) -> dict:
    return {
        "v": FINGERPRINT_VERSION,
        "title": str(title or "").strip(),
        "summary": str(summary or "").strip(),
        "tags": _tags(tags),
        "cover_image": str(cover_image or "").strip(),
        "canonical_url": str(canonical_url or "").strip(),
        "series": str(series or "").strip(),
        "body": normalize_body(body),
    }


def fingerprint_of(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def repository_fingerprint(article: "Article") -> str:
    """Fingerprint of what the publisher would actually send for this article."""
    payload = fingerprint_payload(
        title=article.title,
        summary=article.summary,
        tags=article.tags,
        cover_image=article.cover_image,
        canonical_url=article.canonical_url,
        series=article.series,
        body=article.body,
    )
    if "approvedAssetHashes" in article.raw_frontmatter:
        from article_drafts.local import assets
        payload["v"] = 2
        payload["platforms"] = _tags(article.raw_frontmatter.get("platform", []))
        payload["assets"] = assets(article.source_path, article.body, article.cover_image)
    return fingerprint_of(payload)


def approval_status(article: "Article") -> tuple[bool, str]:
    """Return (approved, reason). Approved only for this exact content version."""
    if not article.is_ready_to_post:
        return False, f"status is '{article.status}', not 'ready to post'"
    recorded = str(article.raw_frontmatter.get(APPROVAL_KEY, "") or "").strip()
    if not recorded:
        return False, "no explicit approval recorded (approvedFingerprint is missing); approve it in Content Manager"
    try:
        current = repository_fingerprint(article)
    except ValueError as exc:
        return False, str(exc)
    if recorded != current:
        return False, "content changed after approval (approvedFingerprint no longer matches); approve the current version"
    return True, "approved"
