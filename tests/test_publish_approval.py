"""The publisher refuses every platform request without explicit approval of the exact content.

Platform clients are fakes; no network request is made and the real
.publish-state.json is never touched.
"""
from __future__ import annotations

import json
import shutil
from datetime import date, timedelta
from pathlib import Path

import frontmatter
import pytest

import publish.__main__ as cli
from publish.approval import APPROVAL_KEY, approval_status, repository_fingerprint
from publish.discover import discover_articles
from publish.platforms import PublishResult
from publish.state import PublishState

REPO = Path(__file__).resolve().parents[1]
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


class FakeClient:
    calls: list[tuple[str, str]] = []
    supports_update = True

    def publish(self, article, body, tags, cover):
        FakeClient.calls.append(("create", article.slug))
        return PublishResult(post_id="1", url=f"https://dev.to/x/{article.slug}", platform="devto")

    def update(self, article, body, tags, cover, existing_id):
        FakeClient.calls.append(("update", article.slug))
        return PublishResult(post_id=existing_id, url=f"https://dev.to/x/{article.slug}", platform="devto")


@pytest.fixture(autouse=True)
def fake_platforms(monkeypatch):
    FakeClient.calls = []
    monkeypatch.setattr(cli, "get_platform_registry", lambda: {"devto": FakeClient})


def write_article(root: Path, slug: str, *, approve: bool, body: str = "Intro paragraph.\n\n## Heading\n\nBody text.", **meta) -> Path:
    folder = root / slug
    folder.mkdir(parents=True, exist_ok=True)
    metadata = {"title": slug.replace("-", " ").title(), "summary": "A summary.", "tags": ["Python"], "status": "ready to post",
                "publishAfter": YESTERDAY, **meta}
    post = frontmatter.Post(body, **metadata)
    (folder / "index.md").write_text(frontmatter.dumps(post) + "\n", encoding="utf-8")
    if approve:
        approve_file(root, slug)
    return folder


def approve_file(root: Path, slug: str) -> None:
    article = discover_articles(root, [slug])[0]
    post = frontmatter.load(str(root / slug / "index.md"))
    post.metadata[APPROVAL_KEY] = repository_fingerprint(article)
    (root / slug / "index.md").write_text(frontmatter.dumps(post) + "\n", encoding="utf-8")


def load(root: Path, slug: str):
    return discover_articles(root, [slug])[0]


def test_ready_status_alone_is_not_approval(tmp_path):
    write_article(tmp_path, "plain-ready", approve=False)
    article = load(tmp_path, "plain-ready")
    assert article.is_ready_to_post
    assert approval_status(article)[0] is False
    errors = cli.publish_article(article, ["devto"], PublishState(tmp_path))
    assert errors == [] and FakeClient.calls == []


def test_approved_article_publishes(tmp_path):
    write_article(tmp_path, "approved", approve=True)
    cli.publish_article(load(tmp_path, "approved"), ["devto"], PublishState(tmp_path))
    assert FakeClient.calls == [("create", "approved")]


def test_edit_after_approval_blocks_publication(tmp_path):
    write_article(tmp_path, "edited", approve=True)
    path = tmp_path / "edited" / "index.md"
    path.write_text(path.read_text().replace("Body text.", "Body text with an unreviewed claim."))
    article = load(tmp_path, "edited")
    assert approval_status(article) == (False, "content changed after approval (approvedFingerprint no longer matches); approve the current version")
    cli.publish_article(article, ["devto"], PublishState(tmp_path))
    assert FakeClient.calls == []


@pytest.mark.parametrize("field,value", [("title", "New title"), ("summary", "Changed"), ("tags", ["Swift"]), ("cover_image", "images/x.png"), ("series", "S")])
def test_metadata_changes_invalidate_approval(tmp_path, field, value):
    write_article(tmp_path, "meta", approve=True)
    post = frontmatter.load(str(tmp_path / "meta" / "index.md"))
    post.metadata[field] = value
    (tmp_path / "meta" / "index.md").write_text(frontmatter.dumps(post))
    assert approval_status(load(tmp_path, "meta"))[0] is False


@pytest.mark.parametrize("field,value", [("publishAfter", "2030-01-01"), ("publishedAt", "2026-01-01"), ("updatedAt", "2026-02-02")])
def test_scheduling_and_bookkeeping_fields_do_not_change_approval(tmp_path, field, value):
    write_article(tmp_path, "sched", approve=True)
    post = frontmatter.load(str(tmp_path / "sched" / "index.md"))
    post.metadata[field] = value
    (tmp_path / "sched" / "index.md").write_text(frontmatter.dumps(post))
    assert approval_status(load(tmp_path, "sched"))[0] is True


def test_update_of_published_article_requires_renewed_approval(tmp_path):
    write_article(tmp_path, "published", approve=True)
    state = PublishState(tmp_path)
    cli.publish_article(load(tmp_path, "published"), ["devto"], state)
    assert FakeClient.calls == [("create", "published")]
    # publishedAt was written by the publisher and must not have broken approval.
    assert approval_status(load(tmp_path, "published"))[0] is True
    path = tmp_path / "published" / "index.md"
    path.write_text(path.read_text().replace("Body text.", "Revised body."))
    cli.publish_article(load(tmp_path, "published"), ["devto"], state)
    assert FakeClient.calls == [("create", "published")]  # no update without approval
    approve_file(tmp_path, "published")
    cli.publish_article(load(tmp_path, "published"), ["devto"], state)
    assert FakeClient.calls[-1] == ("update", "published")


def test_force_republish_requires_approval(tmp_path):
    write_article(tmp_path, "forced", approve=False)
    state = PublishState(tmp_path)
    state.record_publish("forced", "devto", "9", "https://dev.to/x/forced", state.content_hash(tmp_path / "forced" / "index.md"))
    cli.publish_article(load(tmp_path, "forced"), ["devto"], state, force=True)
    assert FakeClient.calls == []


def test_unapproved_due_article_does_not_consume_limit(tmp_path):
    write_article(tmp_path, "a-unapproved", approve=False)
    write_article(tmp_path, "b-approved", approve=True)
    articles = discover_articles(tmp_path)
    due = cli.filter_due_articles(articles, PublishState(tmp_path), limit=1)
    assert [a.slug for a in due] == ["b-approved"]


def test_scheduled_date_never_implies_approval(tmp_path):
    write_article(tmp_path, "dated", approve=False, publishAfter=YESTERDAY)
    assert cli.filter_due_articles(discover_articles(tmp_path), PublishState(tmp_path)) == []


def test_existing_repository_articles_parse_and_stay_published(tmp_path):
    """Every real article still parses; none is due, and the real state file is untouched by these checks."""
    state_before = (REPO / ".publish-state.json").read_bytes()
    articles = discover_articles(REPO)
    assert len(articles) >= 9
    state = PublishState(REPO)
    for article in articles:
        assert article.title and article.body.strip()
        assert cli.is_already_posted(article, state)
        repository_fingerprint(article)  # computable for every existing article
    assert cli.filter_due_articles(articles, state) == []
    assert (REPO / ".publish-state.json").read_bytes() == state_before


def test_existing_article_images_resolve():
    """Relative cover and inline image paths in existing articles point at files in the repo."""
    import re
    missing = []
    for article in discover_articles(REPO):
        refs = [article.cover_image] if article.cover_image else []
        refs += re.findall(r"!\[[^\]]*\]\(([^)]+)\)", article.body)
        for ref in refs:
            if ref.startswith(("http://", "https://")):
                continue
            target = article.source_path / ref.split("#")[0].strip()
            if not target.exists():
                missing.append(f"{article.slug}: {ref}")
    assert missing == [], missing


def test_dry_run_reports_approval_without_side_effects(tmp_path, capsys):
    write_article(tmp_path, "dry", approve=False)
    cli.handle_dry_run(discover_articles(tmp_path), ["devto"], PublishState(tmp_path))
    out = capsys.readouterr().out
    assert "no explicit approval recorded" in out and "Blocked" in out
    assert not (tmp_path / ".publish-state.json").exists()
