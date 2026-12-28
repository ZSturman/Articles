"""Approval, Notion-to-repository sync, and publish-state mirroring with fakes and a temporary repository."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import frontmatter
import pytest

from article_drafts import approve as approval
from article_drafts.digest import article_review_fields, review_digest, stable_url
from article_drafts.markdown import notion_to_repository
from article_drafts.publish_status import classify, refresh
from article_drafts.sync import Syncer
from publish.approval import approval_status
from publish.discover import _parse_article, discover_articles

from conftest import REPO, article_page

BODY = ("I built this because the old flow kept losing track of drafts.\n## Why it works this way\nThe sync reads Notion first.\n"
        "- one\n- two\n![](https://prod-files-secure.s3.us-west-2.amazonaws.com/ws/abc/shot.png?X-Amz-Algorithm=AWS4&X-Amz-Signature=1#notion_record=block.x)\n"
        "```python\nprint('hi')\n```\nMore text after the code block that explains the remaining work in detail for review.")


class FakeRepo:
    def __init__(self):
        self.commits = []
        self.dirty_slugs = set()

    def dirty(self, slug):
        return slug in self.dirty_slugs

    def commit(self, slug, message):
        self.commits.append((slug, message))

    def git(self, *args, check=True):
        return ""


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "Articles"
    root.mkdir()
    for slug in ("the-wolf-project-reworking-a-real-world-project",):
        shutil.copytree(REPO / "published" / slug, root / slug)
    (root / ".publish-state.json").write_text((REPO / ".publish-state.json").read_text())
    return root


def syncer(db, repo, tmp_path, **kw):
    config = {**db.config, "repo_root": str(repo), "state_directory": str(tmp_path / "state"), "sync_commit": True, "sync_push": False}
    return Syncer(db, config, download=lambda url: b"PNGDATA" + url.split("?")[0].encode()[-8:], repository=kw.pop("repository", FakeRepo()), **kw)


def approved(db, page_id="page-1", markdown=BODY, **values):
    db.client.add(article_page(page_id, **values), markdown)
    page, md, _ = db.load(page_id)
    return approval.approve(db, page_id, page.digest(md))


# ── Digest ───────────────────────────────────────────────────────────────────

def test_review_digest_ignores_url_signatures_only():
    a = article_review_fields(title="T", summary="S", tags=["A"], cover="", markdown="![](https://x.s3.amazonaws.com/f.png?X-Amz-Date=1&X-Amz-Signature=a#b)")
    b = article_review_fields(title="T", summary="S", tags=["A"], cover="", markdown="![](https://x.s3.amazonaws.com/f.png?X-Amz-Date=2&X-Amz-Signature=z#b)")
    assert review_digest(a) == review_digest(b)
    c = article_review_fields(title="T", summary="S", tags=["A"], cover="", markdown="![](https://x.s3.amazonaws.com/g.png?X-Amz-Date=2#b)")
    assert review_digest(a) != review_digest(c)
    assert stable_url("https://h/f.png?X-Amz-A=1&X-Amz-B=2#frag") == "https://h/f.png#frag"


def test_shared_digest_vector():
    # The same vector is asserted by Content Manager's ReviewDigestTests.swift.
    fields = article_review_fields(title="Title ✓", summary="Sum", tags=["A", "B"], cover="https://h/c.png?X-Amz-S=1",
                                   markdown="Line\r\n![](https://h/i.png?X-Amz-D=1#n)  \n")
    assert review_digest(fields) == "eee61333a2ca498722052daa195b9deb2b930b33fa048c5cdd9ef2ee42990cc9"


# ── Approval ─────────────────────────────────────────────────────────────────

def test_approve_records_fingerprint_for_reviewed_version(fake_db):
    result = approved(fake_db)
    page, md, _ = fake_db.load("page-1")
    assert page.approval == page.digest(md) == result["approval_fingerprint"]
    assert page.status == "ready to publish" and page.sync_status == "Pending Sync"


def test_approval_refused_if_changed_since_review(fake_db):
    fake_db.client.add(article_page(), BODY)
    page, md, _ = fake_db.load("page-1")
    reviewed = page.digest(md)
    fake_db.client.markdowns["page-1"] = BODY + "\nAn edit after review."
    with pytest.raises(approval.ApprovalRefused):
        approval.approve(fake_db, "page-1", reviewed)
    assert fake_db.client.updates == []


def test_saving_and_dates_never_approve(fake_db):
    fake_db.client.add(article_page(**{"post on": "2026-11-01"}), BODY)
    page, _, _ = fake_db.load("page-1")
    assert page.approval == "" and page.status == "draft"


def test_unpublishable_article_cannot_be_approved(fake_db):
    fake_db.client.add(article_page(summary=""), "Too short.")
    page, md, _ = fake_db.load("page-1")
    with pytest.raises(approval.ApprovalRefused) as exc:
        approval.approve(fake_db, "page-1", page.digest(md))
    assert exc.value.code == "not_publishable"


# ── Markdown conversion ─────────────────────────────────────────────────────

def test_notion_markdown_gets_block_spacing_and_keeps_code():
    out = notion_to_repository("Intro\n## Heading\nPara\n- a\n- b\n```py\nx = 1\n\ny = 2\n```\n<video src=\"https://youtu.be/x\"></video>")
    assert "Intro\n\n## Heading\n\nPara\n\n- a\n- b\n\n```py\nx = 1\n\ny = 2\n```\n\n[https://youtu.be/x](https://youtu.be/x)\n" == out


# ── Sync ─────────────────────────────────────────────────────────────────────

def test_unapproved_content_never_reaches_the_repository(fake_db, repo, tmp_path):
    fake_db.client.add(article_page(status="ready to publish"), BODY)  # status alone is not approval
    results = syncer(fake_db, repo, tmp_path).run()
    assert results == [] and not (repo / "a-real-article-title").exists()


def test_approved_article_is_written_and_publishable(fake_db, repo, tmp_path):
    approved(fake_db, **{"post on": "2026-11-01"})
    fake_repo = FakeRepo()
    results = syncer(fake_db, repo, tmp_path, repository=fake_repo).run()
    assert results[0]["action"] == "written"
    article = discover_articles(repo, ["a-real-article-title"])[0]
    assert approval_status(article) == (True, "approved")
    assert article.raw_frontmatter["status"] == "ready to post" and str(article.raw_frontmatter["publishAfter"]) == "2026-11-01"
    assert "publishedAt" not in article.raw_frontmatter  # never published by sync; the portfolio site excludes it
    assert (repo / "a-real-article-title" / "images").is_dir() and "images/shot.png" in article.body
    assert "\n\n## Why it works this way\n\n" in article.body
    page, _, _ = fake_db.load("page-1")
    assert page.sync_status == "Synced" and page.slug == "a-real-article-title" and page.status == "scheduled"
    assert fake_repo.commits == [("a-real-article-title", "Sync approved article: A Real Article Title")]


def test_existing_article_folder_is_never_overwritten(fake_db, repo, tmp_path):
    before = (repo / "the-wolf-project-reworking-a-real-world-project" / "index.md").read_bytes()
    approved(fake_db, Name="The Wolf Project - Reworking a Real-World Project")
    results = syncer(fake_db, repo, tmp_path).run()
    assert results[0]["action"] == "conflict" and "different article" in results[0]["detail"]
    assert (repo / "the-wolf-project-reworking-a-real-world-project" / "index.md").read_bytes() == before
    assert fake_db.load("page-1")[0].sync_status == "Conflict"


def test_edit_after_approval_withdraws_approval_and_never_restores(fake_db, repo, tmp_path):
    approved(fake_db)
    sync = syncer(fake_db, repo, tmp_path)
    sync.run()
    fake_db.client.markdowns["page-1"] = BODY + "\nNew unreviewed paragraph."
    results = syncer(fake_db, repo, tmp_path).run()
    assert results[0]["action"] == "approval_withdrawn"
    page, _, _ = fake_db.load("page-1")
    assert page.approval == "" and page.status == "reviewing"
    article = discover_articles(repo, ["a-real-article-title"])[0]
    assert approval_status(article)[0] is False and article.raw_frontmatter["status"] == "draft"
    # A later sync does not re-approve anything.
    assert syncer(fake_db, repo, tmp_path).run()[0]["action"] in ("unchanged",)
    assert approval_status(discover_articles(repo, ["a-real-article-title"])[0])[0] is False


def test_revoked_approval_is_withdrawn_from_unpublished_repo_copy(fake_db, repo, tmp_path):
    approved(fake_db)
    syncer(fake_db, repo, tmp_path).run()
    approval.revoke(fake_db, "page-1")
    results = syncer(fake_db, repo, tmp_path).run()
    assert results[0]["action"] == "withdrawn"
    assert approval_status(discover_articles(repo, ["a-real-article-title"])[0])[0] is False


def test_published_article_update_keeps_publishedAt_and_needs_new_approval(fake_db, repo, tmp_path):
    approved(fake_db)
    syncer(fake_db, repo, tmp_path).run()
    index = repo / "a-real-article-title" / "index.md"
    post = frontmatter.load(str(index))
    post.metadata["publishedAt"] = "2026-10-01"  # as the publisher writes it
    index.write_text(frontmatter.dumps(post) + "\n")
    assert approval_status(discover_articles(repo, ["a-real-article-title"])[0])[0] is True
    # Edit in Notion -> approval withdrawn in Notion, but the published repo copy is kept as the live version.
    fake_db.client.markdowns["page-1"] = BODY + "\nRevision."
    assert syncer(fake_db, repo, tmp_path).run()[0]["action"] == "approval_withdrawn"
    # Re-approve the revision explicitly -> update is written with publishedAt preserved.
    page, md, _ = fake_db.load("page-1")
    approval.approve(fake_db, "page-1", page.digest(md))
    assert syncer(fake_db, repo, tmp_path).run()[0]["action"] == "written"
    article = discover_articles(repo, ["a-real-article-title"])[0]
    assert str(article.raw_frontmatter["publishedAt"]) == "2026-10-01" and "Revision." in article.body
    assert approval_status(article)[0] is True


def test_hand_edited_repository_copy_is_a_conflict(fake_db, repo, tmp_path):
    approved(fake_db)
    syncer(fake_db, repo, tmp_path).run()
    index = repo / "a-real-article-title" / "index.md"
    index.write_text(index.read_text().replace("remaining work", "remaining work (edited by hand)"))
    page, md, _ = fake_db.load("page-1")
    fake_db.client.markdowns["page-1"] = BODY + "\nNewer approved text."
    page, md, _ = fake_db.load("page-1")
    approval.approve(fake_db, "page-1", page.digest(md))
    results = syncer(fake_db, repo, tmp_path).run()
    assert results[0]["action"] == "conflict" and "edited outside Notion" in results[0]["detail"]
    assert "edited by hand" in index.read_text()


def test_dirty_working_tree_is_a_conflict(fake_db, repo, tmp_path):
    approved(fake_db)
    syncer(fake_db, repo, tmp_path).run()
    fake_db.client.markdowns["page-1"] = BODY + "\nMore."
    page, md, _ = fake_db.load("page-1")
    approval.approve(fake_db, "page-1", page.digest(md))
    dirty = FakeRepo()
    dirty.dirty_slugs.add("a-real-article-title")
    assert syncer(fake_db, repo, tmp_path, repository=dirty).run()[0]["action"] == "conflict"


def test_sync_is_idempotent_and_preserves_publish_state(fake_db, repo, tmp_path):
    state_before = (repo / ".publish-state.json").read_bytes()
    approved(fake_db)
    syncer(fake_db, repo, tmp_path).run()
    text = (repo / "a-real-article-title" / "index.md").read_text()
    assert syncer(fake_db, repo, tmp_path).run() == []
    assert (repo / "a-real-article-title" / "index.md").read_text() == text
    assert (repo / ".publish-state.json").read_bytes() == state_before


def test_dry_run_writes_nothing(fake_db, repo, tmp_path):
    approved(fake_db)
    results = syncer(fake_db, repo, tmp_path, dry_run=True).run()
    assert results[0]["action"] == "would_write" and not (repo / "a-real-article-title").exists()


# ── Publish state mirroring ──────────────────────────────────────────────────

def test_classify_partial_and_full_publication():
    state = {"devto": {"url": "https://dev.to/x", "published_at": "2026-06-01T00:00:00+00:00"}}
    assert classify(state, {"platform": ["DEV", "Hashnode"]})["status"] == "Partially Published"
    assert classify(state, {"platform": ["DEV"]})["status"] == "Published"
    assert classify({}, {"platform": ["DEV"]})["status"] == "Not Published"
    assert classify({}, {"status": "ready to post", "approvedFingerprint": "x", "publishAfter": "2020-01-01"})["status"] == "Failed"


class Snapshot:
    def __init__(self, root):
        self.root = root

    def read(self, path):
        target = self.root / path
        return target.read_text() if target.is_file() else None

    def slugs(self):
        return sorted(p.name for p in self.root.iterdir() if (p / "index.md").is_file())


def test_publish_status_updates_only_content_manager_fields_for_legacy_rows(fake_db, repo):
    fake_db.client.add(article_page("legacy", Name="The Wolf Project - Reworking a Real-World Project", status="ready to publish"), "body")
    results = refresh(fake_db, repo, dry_run=False, snapshot=Snapshot(repo))
    assert results[0]["publishing_status"] == "Published"
    changed = {name for _, props in fake_db.client.updates for name in props}
    assert changed <= {"DEV URL", "Hashnode URL", "Medium URL", "Published At", "Publishing Status", "Repository Slug"}
    page, _, _ = fake_db.load("legacy")
    assert page.status == "ready to publish" and page.slug == "the-wolf-project-reworking-a-real-world-project"
    # Second run is a no-op.
    fake_db.client.updates.clear()
    refresh(fake_db, repo, dry_run=False, snapshot=Snapshot(repo))
    assert fake_db.client.updates == []
