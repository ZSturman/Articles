"""Checks that run before any platform write, and on demand.

    python -m publish.preflight            # public bundles
    python -m publish.preflight --drafts   # also private drafts
    python -m publish.preflight --links    # also request every link and image

Read-only. Exit status 1 means at least one error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

import requests

from . import config
from .discover import Article, _parse_article, discover_articles

LEGACY_ASSETS = Path(__file__).with_name("legacy-assets.json")
IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\n]+)\)|<(?:img|video|source)\b[^>]*src=[\"']([^\"']+)", re.I)
URL_RE = re.compile(r"https?://[^\s)\]>\"'`]+")
PLACEHOLDERS = ("<empty-block", "<callout", "GOES HERE", "/Users/")
PRIVATE = {
    "personal email address": re.compile(r"(?i)[\w.+-]+@(?:gmail|icloud|me|mac|outlook|hotmail|yahoo)\.com"),
    "local file path": re.compile(r"/Users/(?!someone\b)\w+|(?<![\w/])~/(?:Workspace|Library)/"),
    "Notion page ID": re.compile(r"(?i)[0-9a-f]{3}aec94-?4d3c-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}|notion\.(?:so|com)/\S*[0-9a-f]{32}"),
}
# Raw GitHub serves these in a way DEV.to and Hashnode do not render inline.
UNRENDERED = (".svg", ".heic", ".tif", ".tiff", ".avif")
MAX_IMAGE_BYTES = 25 * 1024 * 1024


def image_refs(text: str) -> list[str]:
    return [a or b for a, b in IMAGE_RE.findall(text)]


def links(text: str) -> list[str]:
    return sorted({u.rstrip(".,;:*") for u in URL_RE.findall(text)})


def check_article(article: Article, known_slugs: set[str]) -> tuple[list[str], list[str]]:
    """Offline (errors, warnings) for one bundle."""
    errors, warnings = [], []
    visible = "\n".join([article.title, article.summary, article.canonical_url, article.body])
    for domain in config.RETIRED_DOMAINS:
        if domain in visible:
            errors.append(f"links to retired domain {domain}")
    # A released bundle is public in full, metadata included; a draft's metadata stays on this Mac.
    index = article.source_path / "index.md"
    text = index.read_text(encoding="utf-8") if article.source_path.parent.name == "published" and index.is_file() else visible
    for label, pattern in PRIVATE.items():
        if any(match not in config.PUBLIC_EMAILS for match in pattern.findall(text)):
            errors.append(f"contains a {label}")
    base = urlsplit(config.CANONICAL_BASE_URL)
    canonical = urlsplit(article.canonical_url)
    if canonical.netloc != base.netloc:
        errors.append(f"canonical URL is not on {base.netloc}: {article.canonical_url}")
    for url in links(article.body):
        parsed = urlsplit(url)
        match = re.fullmatch(re.escape(base.path) + r"/([^/]+)/?", parsed.path)
        if parsed.netloc == base.netloc and match and match.group(1) not in known_slugs:
            errors.append(f"internal link to an article that is not published: {url}")
    for marker in PLACEHOLDERS:
        if marker in article.body:
            errors.append(f"unfinished placeholder in body: {marker}")
    for ref in filter(None, [article.cover_image, *image_refs(article.body)]):
        if ref.startswith(("http://", "https://")):
            continue
        path = article.source_path / unquote(ref)
        if not path.is_file():
            errors.append(f"missing local asset: {ref}")
        elif path.suffix.lower() in UNRENDERED:
            errors.append(f"format does not render on DEV.to/Hashnode: {ref}")
        elif path.suffix.lower() in (".mp4", ".mov", ".webm"):
            warnings.append(f"video is sent to platforms as a link: {ref}")
        elif path.stat().st_size > MAX_IMAGE_BYTES:
            errors.append(f"image is larger than 25 MB: {ref}")
    return errors, warnings


def missing_legacy_assets(repo_root: Path, manifest: Path = LEGACY_ASSETS) -> list[str]:
    """Files that live DEV.to posts load from their original path in this repo."""
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return [path for paths in data.values() for path in paths if not (repo_root / path).is_file()]


def status_of(url: str) -> int | str:
    """Final HTTP status for a URL, without downloading the body."""
    try:
        with requests.get(url, timeout=20, stream=True, headers={"User-Agent": "Mozilla/5.0"}) as response:
            return response.status_code
    except requests.RequestException as exc:
        return type(exc).__name__


def unreachable_assets(body: str, cover: str) -> list[str]:
    """Hosted images and videos that would be broken for a reader right now."""
    base = config.github_raw_base()
    urls = [u for u in [cover, *image_refs(body)] if u.startswith(("http://", "https://"))]
    urls += [u for u in links(body) if u.startswith(base)]
    return [f"{url} ({status})" for url in dict.fromkeys(urls) if (status := status_of(url)) != 200]


def main() -> int:
    parser = argparse.ArgumentParser(prog="publish.preflight", description="Read-only publication checks.")
    parser.add_argument("--drafts", action="store_true", help="also check private drafts")
    parser.add_argument("--links", action="store_true", help="request every link")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    public = discover_articles(root)
    known = {a.slug for a in public}
    articles = list(public)
    if args.drafts:
        for index in sorted((root / "drafts").glob("*/index.md")):
            article = _parse_article(index.parent, index)
            if article:
                articles.append(article)
    failed = False
    for path in missing_legacy_assets(root):
        failed = True
        print(f"ERROR  live post image missing from repo: {path}")
    for article in articles:
        errors, warnings = check_article(article, known)
        if args.links:
            for url in links(article.body):
                status = status_of(url)
                # 401/403/429/999 usually mean the site refuses automated checks.
                if status in (401, 403, 429, 999):
                    warnings.append(f"could not verify ({status}): {url}")
                elif status != 200:
                    errors.append(f"broken link ({status}): {url}")
        failed |= bool(errors)
        label = str(article.source_path.relative_to(root))
        print(f"{'FAIL ' if errors else 'ok   '} {label}")
        for message in errors:
            print(f"       ERROR {message}")
        for message in warnings:
            print(f"       warn  {message}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
