"""CLI entry point: python -m publish"""

import argparse
import logging
import os
import sys
import time
from datetime import date
from pathlib import Path

from . import config, preflight
from .approval import approval_status
from .discover import Article, discover_articles, ensure_published_at
from .platforms import PublishResult, get_platform_registry
from .state import PublishState
from .transform import cover_image_url, tags_for_platform, transform_for_platform

logger = logging.getLogger("publish")


def setup_logging(verbose: bool = False):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(levelname)-8s %(message)s",
        handlers=[logging.StreamHandler()],
    )


def find_repo_root() -> Path:
    """Walk up from CWD to find the repo root (contains .git or .publish-state.json)."""
    candidate = Path.cwd()
    for _ in range(10):
        if (candidate / ".git").exists() or (candidate / ".publish-state.json").exists():
            return candidate
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    # Fallback: assume CWD is root
    return Path.cwd()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="publish",
        description="Publish articles from this repo to DEV.to, Hashnode, and Medium.",
    )
    parser.add_argument(
        "slug",
        nargs="?",
        default=None,
        help="Slug of a specific article to publish (folder name).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="publish_all",
        help="Publish all discovered articles.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would happen without making API calls.",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Print the transformed markdown for each platform to stdout.",
    )
    parser.add_argument(
        "--platform",
        type=str,
        default=None,
        help="Comma-separated list of platforms to target (devto,hashnode,medium).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-publish even if content hash hasn't changed.",
    )
    parser.add_argument(
        "--due-only",
        action="store_true",
        help="Only publish ready, unpublished articles whose publishAfter date is today or earlier.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of articles to process after filtering.",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def resolve_platforms(platform_arg: str | None) -> list[str]:
    """Determine which platforms to target based on CLI arg and configured keys."""
    active = config.active_platforms()
    if not platform_arg or platform_arg == "all":
        return active
    requested = [p.strip().lower() for p in platform_arg.split(",")]
    selected = [p for p in requested if p in active]
    skipped = [p for p in requested if p not in active]
    for p in skipped:
        if p in ("devto", "hashnode", "medium"):
            logger.warning("Platform '%s' requested but no API key configured — skipping", p)
        else:
            logger.warning("Unknown platform '%s' — skipping", p)
    return selected


def has_frontmatter_published_at(article: Article) -> bool:
    return bool(str(article.raw_frontmatter.get("publishedAt", "")).strip())


def selected_destinations(article: Article) -> set[str]:
    selected = article.raw_frontmatter.get("platform", [])
    if isinstance(selected, str):
        selected = [selected]
    aliases = {"dev": "devto", "dev.to": "devto", "devto": "devto", "hashnode": "hashnode", "medium": "medium"}
    return {aliases.get(str(p).lower(), str(p).lower()) for p in selected}


def is_already_posted(article: Article, state: PublishState, platforms: list[str] | None = None) -> bool:
    if article.raw_frontmatter.get("siteReleaseAt"):
        targets = selected_destinations(article)
        if platforms is not None:
            targets &= set(platforms)
        return not targets or all(state.is_published(article.slug, p) for p in targets)
    return has_frontmatter_published_at(article) or state.is_published_anywhere(article.slug)


def report_blocked(slug: str, reason: str) -> None:
    """Make an approval refusal visible locally and as a GitHub Actions annotation."""
    logger.warning("%s — not published: %s", slug, reason)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Article not approved::{slug}: {reason}")


def filter_due_articles(
    articles: list[Article],
    state: PublishState,
    limit: int | None = None,
    platforms: list[str] | None = None,
) -> list[Article]:
    """Select ready, explicitly approved, unpublished articles due by publishAfter, oldest date first.

    Unapproved or stale-approval articles are reported and never consume a
    --limit slot, so they cannot block an approved article.
    """
    due = []
    for article in articles:
        if not (article.is_ready_to_post and article.is_due_to_publish() and not is_already_posted(article, state, platforms)):
            continue
        approved, reason = approval_status(article)
        if not approved:
            report_blocked(article.slug, reason)
            continue
        due.append(article)
    due.sort(key=lambda article: (article.publish_after, article.slug))

    if limit is None:
        return due
    if limit < 1:
        logger.warning("--limit must be at least 1; no articles selected")
        return []
    return due[:limit]


def handle_preview(articles: list[Article], platforms: list[str]):
    """Print transformed markdown for inspection."""
    for article in articles:
        for platform in platforms:
            body = transform_for_platform(article, platform)
            tags = tags_for_platform(article, platform)
            cover = cover_image_url(article)
            ready, approval_reason = approval_status(article)
            print(f"\n{'='*72}")
            print(f"  Article:   {article.slug}")
            print(f"  Status:    {article.status}{'  ✓ approved' if ready else '  ✗ ' + approval_reason}")
            print(f"  Platform:  {platform}")
            print(f"  Title:     {article.title}")
            print(f"  Canonical: {article.canonical_url}")
            print(f"  Tags:      {', '.join(tags) if tags else '(none)'}")
            print(f"  Cover:     {cover or '(none)'}")
            print(f"  Summary:   {article.summary[:80] or '(none)'}")
            print(f"{'='*72}")
            print(body)
            print()


def handle_dry_run(articles: list[Article], platforms: list[str], state: PublishState):
    """Show what would happen without making API calls."""
    for article in articles:
        content_hash = state.content_hash(article.index_path)
        ready = article.is_ready_to_post
        approved, approval_reason = approval_status(article)
        print(f"\n--- {article.slug} ---")
        print(f"  Title:     {article.title}")
        print(f"  Status:    {article.status}{'  ✓ ready' if ready else '  ✗ skipped (not ready)'}")
        print(f"  Approval:  {'✓ approved for this exact content' if approved else '✗ ' + approval_reason}")
        print(f"  Due:       {article.publish_after.isoformat() if article.publish_after else '(none)'}")
        print(f"  Posted:    {'yes' if is_already_posted(article, state) else 'no'}")
        print(f"  Canonical: {article.canonical_url}")
        print(f"  Hash:      {content_hash[:12]}...")

        if not ready:
            print(f"  [all platforms] Skipped — set frontmatter status to 'ready to post' to enable publishing")
            continue

        for platform in platforms:
            published = state.is_published(article.slug, platform)
            changed = state.needs_update(article.slug, content_hash, platform)
            tags = tags_for_platform(article, platform)

            if (not published or changed) and not approved:
                print(f"  [{platform}] Blocked — requires explicit approval of this content")
            elif not published:
                print(f"  [{platform}] Would CREATE new post (tags: {', '.join(tags) or 'none'})")
            elif changed:
                existing_id = state.get_platform_id(article.slug, platform)
                registry = get_platform_registry()
                client_cls = registry.get(platform)
                if client_cls and not client_cls().supports_update:
                    print(f"  [{platform}] Content changed but platform does not support updates (id: {existing_id})")
                else:
                    print(f"  [{platform}] Would UPDATE existing post (id: {existing_id})")
            else:
                print(f"  [{platform}] Already published, no changes")


def publish_article(
    article: Article,
    platforms: list[str],
    state: PublishState,
    force: bool = False,
    dry_run: bool = False,
) -> list[str]:
    """Publish or update one article across platforms. Returns list of errors."""
    if not article.is_ready_to_post:
        logger.info("%s — status is '%s', skipping platform publish", article.slug, article.status)
        return []

    errors = []
    approved, approval_reason = approval_status(article)
    content_hash = state.content_hash(article.index_path)
    publish_date = date.today().isoformat()
    published_at_processed = bool(str(article.raw_frontmatter.get("publishedAt", "")).strip())
    registry = get_platform_registry()
    known_slugs = {article.slug, *state.all_slugs()}

    for platform in platforms:
        if "approvedAssetHashes" in article.raw_frontmatter or "platform" in article.raw_frontmatter:
            allowed = selected_destinations(article)
            if platform not in allowed:
                logger.info("[%s] %s — destination was not selected in this approval", platform, article.slug)
                continue
        published = state.is_published(article.slug, platform)
        changed = state.needs_update(article.slug, content_hash, platform)

        if published and not changed and not force:
            logger.info("[%s] %s — already published, no changes", platform, article.slug)
            continue

        # Every create, scheduled publish, forced republish, and update needs
        # explicit approval of exactly this content. Not counted as an error,
        # so already-confirmed platform results are still saved and committed.
        if not approved:
            report_blocked(f"[{platform}] {article.slug}", approval_reason)
            continue

        body = transform_for_platform(article, platform)
        tags = tags_for_platform(article, platform)
        cover = cover_image_url(article)

        problems, _ = preflight.check_article(article, known_slugs)
        problems = problems or [f"unreachable asset: {a}" for a in preflight.unreachable_assets(body, cover)]
        if problems:
            for problem in problems:
                logger.error("[%s] %s — not sent: %s", platform, article.slug, problem)
                errors.append(f"{platform}: {article.slug}: {problem}")
            continue

        client_cls = registry.get(platform)
        if not client_cls:
            logger.error("Unknown platform: %s", platform)
            errors.append(f"{platform}: unknown platform")
            continue

        client = client_cls()

        try:
            if published and (changed or force):
                existing_id = state.get_platform_id(article.slug, platform)
                if not client.supports_update:
                    logger.warning(
                        "[%s] %s — content changed but platform does not support updates (id: %s)",
                        platform, article.slug, existing_id,
                    )
                    continue
                logger.info("[%s] %s — updating (id: %s)...", platform, article.slug, existing_id)
                result = client.update(article, body, tags, cover, existing_id)
                logger.info("[%s] %s — updated: %s", platform, article.slug, result.url)
            else:
                existing = client.find_existing(article) if hasattr(client, "find_existing") else None
                if existing:
                    raise RuntimeError(f"refusing to create a duplicate; this article already exists at {existing}. "
                                       "Record that ID in .publish-state.json, then update it")
                logger.info("[%s] %s — creating...", platform, article.slug)
                result = client.publish(article, body, tags, cover)
                logger.info("[%s] %s — published: %s", platform, article.slug, result.url)

            final_hash = content_hash
            if not published_at_processed:
                try:
                    if ensure_published_at(article, publish_date):
                        final_hash = state.content_hash(article.index_path)
                        content_hash = final_hash
                        logger.info("%s — added publishedAt: %s", article.slug, publish_date)
                    published_at_processed = True
                except Exception as exc:
                    published_at_processed = True
                    logger.error("%s — published successfully but failed to write publishedAt: %s", article.slug, exc)
                    errors.append(f"frontmatter: failed to write publishedAt for {article.slug}: {exc}")

            state.record_publish(article.slug, platform, result.post_id, result.url, final_hash)
            state.save()  # Persist each confirmed result; a later failure must not lose it.

        except NotImplementedError as e:
            logger.warning("[%s] %s — %s", platform, article.slug, e)
        except Exception as e:
            logger.error("[%s] %s — failed: %s", platform, article.slug, e)
            errors.append(f"{platform}: {e}")

    return errors


def main():
    parser = build_parser()
    args = parser.parse_args()
    setup_logging(args.verbose)

    if not args.slug and not args.publish_all:
        parser.error("Provide a slug or use --all")

    repo_root = find_repo_root()
    logger.debug("Repo root: %s", repo_root)

    # Discover articles
    slugs = [args.slug] if args.slug else None
    articles = discover_articles(repo_root, slugs)

    if not articles:
        if args.slug:
            logger.error("Article not found: %s", args.slug)
        else:
            logger.info("No articles found")
        sys.exit(1)

    logger.info("Discovered %d article(s): %s", len(articles), ", ".join(a.slug for a in articles))

    state = PublishState(repo_root)

    ready = [a for a in articles if a.is_ready_to_post]
    not_ready = [a for a in articles if not a.is_ready_to_post]
    if not_ready:
        logger.info(
            "Skipping %d article(s) not marked 'ready to post': %s",
            len(not_ready), ", ".join(a.slug for a in not_ready),
        )
    if ready:
        logger.info("Ready to publish: %s", ", ".join(a.slug for a in ready))

    if args.due_only:
        articles = filter_due_articles(articles, state, args.limit, resolve_platforms(args.platform))
        if articles:
            logger.info("Due to publish now: %s", ", ".join(a.slug for a in articles))
        else:
            logger.info("No unpublished articles are due to publish today")
    elif args.limit is not None:
        if args.limit < 1:
            logger.warning("--limit must be at least 1; no articles selected")
            articles = []
        else:
            articles = articles[:args.limit]
            logger.info("Limited run to %d article(s): %s", len(articles), ", ".join(a.slug for a in articles))

    if not articles:
        logger.info("Nothing to publish.")
        return

    # Resolve platforms
    platforms = resolve_platforms(args.platform)
    if not platforms:
        logger.error("No platforms configured. Set at least one API key (DEVTO_API_KEY, HASHNODE_TOKEN, MEDIUM_TOKEN).")
        sys.exit(1)

    logger.info("Target platforms: %s", ", ".join(platforms))

    # Preview mode
    if args.preview:
        handle_preview(articles, platforms)
        return

    if args.dry_run:
        handle_dry_run(articles, platforms, state)
        return

    if not config.publishing_enabled():
        logger.error("Publishing is paused. Set PUBLISH_ENABLED=true for this command only after deciding to publish.")
        sys.exit(2)

    # Publish
    all_errors = []
    for i, article in enumerate(articles):
        if i > 0:
            time.sleep(2)  # Small delay between articles to respect rate limits
        errors = publish_article(article, platforms, state, force=args.force)
        all_errors.extend(errors)

    # Save state
    state.save()
    logger.info("State saved to %s", state.path)

    # Summary
    if all_errors:
        logger.error("Completed with %d error(s):", len(all_errors))
        for err in all_errors:
            logger.error("  - %s", err)
        sys.exit(1)
    else:
        logger.info("Done — all operations succeeded.")


if __name__ == "__main__":
    main()
