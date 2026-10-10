"""Convert Notion-flavored Markdown into this repository's article Markdown."""
from __future__ import annotations

import re
import unicodedata

LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
NOTION_IMAGE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<url>https?://[^)\s]+)\)")
MEDIA_TAG = re.compile(r'^<(?P<tag>video|embed|audio|file|pdf)\s+src="(?P<src>[^"]+)"[^>]*>(?:</(?P=tag)>)?\s*$')


def normalize_slug(value: str) -> str:
    """Same rule as fix-articles.py / validate-articles.py."""
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_only.strip().lower().replace("_", "-").replace("/", "-")
    lowered = re.sub(r"[^a-z0-9\s-]", "", lowered)
    return re.sub(r"[\s-]+", "-", lowered).strip("-") or "article"


def _block_kind(line: str) -> str:
    stripped = line.strip()
    if LIST_ITEM.match(line) or (line[:1] in (" ", "\t") and stripped):
        return "list"
    if stripped.startswith("|"):
        return "table"
    if stripped.startswith(">"):
        return "quote"
    return "block"


def notion_to_repository(markdown: str) -> str:
    """Notion separates blocks with single newlines; standard Markdown needs blank lines.

    Consecutive list items, table rows, and quote lines stay together; fenced
    code is copied verbatim. Notion media tags become plain links, matching the
    existing articles.
    """
    out: list[str] = []
    in_code = False
    previous_kind = None
    for raw in (markdown or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if line.strip().startswith("```"):
            if not in_code:
                if out and out[-1] != "":
                    out.append("")
                in_code = True
                out.append(line)
            else:
                in_code = False
                out.append(line)
                previous_kind = "code"
            continue
        if in_code:
            out.append(raw)
            continue
        if not line.strip():
            previous_kind = None
            if out and out[-1] != "":
                out.append("")
            continue
        media = MEDIA_TAG.match(line.strip())
        if media:
            line = f"[{media['src']}]({media['src']})"
        kind = _block_kind(line)
        if out and out[-1] != "" and not (kind == previous_kind and kind in ("list", "table", "quote")):
            out.append("")
        out.append(line)
        previous_kind = kind
    return "\n".join(out).strip() + "\n"


def image_references(markdown: str) -> list[tuple[str, str]]:
    return [(m["alt"], m["url"]) for m in NOTION_IMAGE.finditer(markdown or "")]
