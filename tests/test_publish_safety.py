"""Duplicate, broken-image, retired-domain and accidental-publish protections. No network."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import frontmatter
import pytest
import yaml

import publish.__main__ as cli
from publish import config, preflight
from publish.discover import discover_articles, ensure_published_at
from publish.platforms import PublishResult
from publish.platforms.devto import DevToClient
from publish.state import PublishState
from publish.transform import transform_for_platform
from test_publish_approval import write_article

REPO = Path(__file__).resolve().parents[1]


class Client:
    supports_update = True
    calls: list = []
    existing = None
    fail = False

    def find_existing(self, article):
        return Client.existing

    def publish(self, article, body, tags, cover):
        if Client.fail:
            raise RuntimeError("boom")
        Client.calls.append(("create", article.slug))
        return PublishResult("1", "https://dev.to/x", "devto")

    def update(self, article, body, tags, cover, existing_id):
        if Client.fail:
            raise RuntimeError("boom")
        Client.calls.append(("update", article.slug))
        return PublishResult(existing_id, "https://dev.to/x", "devto")


class Broken(Client):
    def publish(self, *args):
        raise RuntimeError("down")

    update = publish


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    Client.calls, Client.existing, Client.fail = [], None, False
    monkeypatch.setattr(cli, "get_platform_registry", lambda: {"devto": Client, "hashnode": Broken})
    monkeypatch.setattr(preflight, "status_of", lambda url: 200)


def load(root, slug):
    return discover_articles(root, [slug])[0]


def test_default_canonical_domain_is_owned():
    assert "https://zacharysturman.com/articles" in (REPO / "publish/config.py").read_text()
    assert not any(domain in config.CANONICAL_BASE_URL for domain in config.RETIRED_DOMAINS)


def test_paused_by_default(tmp_path, monkeypatch):
    write_article(tmp_path, "a", approve=True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".publish-state.json").write_text("{}")
    monkeypatch.setattr(config, "DEVTO_API_KEY", "key")
    monkeypatch.delenv("PUBLISH_ENABLED", raising=False)
    monkeypatch.setattr(sys, "argv", ["publish", "a", "--platform", "devto"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 2 and Client.calls == []


@pytest.mark.parametrize("body,problem", [
    ("See https://zachary-sturman.com/articles/x", "retired domain"),
    ("See https://zacharysturman.com/articles/not-there", "not published"),
    ("![x](images/none.png)", "missing local asset"),
    ("<empty-block/>", "placeholder"),
])
def test_preflight_blocks_bad_content(tmp_path, body, problem):
    write_article(tmp_path, "bad", approve=True, body=body)
    errors = cli.publish_article(load(tmp_path, "bad"), ["devto"], PublishState(tmp_path))
    assert Client.calls == [] and problem in errors[0]


def test_unreachable_hosted_image_blocks(tmp_path, monkeypatch):
    folder = write_article(tmp_path, "img", approve=False, body="![x](images/a.png)")
    (folder / "images").mkdir()
    (folder / "images/a.png").write_bytes(b"x")
    from test_publish_approval import approve_file
    approve_file(tmp_path, "img")
    monkeypatch.setattr(preflight, "status_of", lambda url: 404)
    errors = cli.publish_article(load(tmp_path, "img"), ["devto"], PublishState(tmp_path))
    assert Client.calls == [] and "unreachable asset" in errors[0]


def test_existing_remote_post_blocks_create(tmp_path):
    write_article(tmp_path, "dup", approve=True)
    Client.existing = "https://dev.to/x (id 7)"
    errors = cli.publish_article(load(tmp_path, "dup"), ["devto"], PublishState(tmp_path))
    assert Client.calls == [] and "duplicate" in errors[0]


def test_corrupt_state_stops_instead_of_looking_unpublished(tmp_path):
    (tmp_path / ".publish-state.json").write_text("{broken")
    with pytest.raises(RuntimeError, match="refusing to continue"):
        PublishState(tmp_path)


def test_success_is_saved_even_when_another_platform_fails(tmp_path):
    write_article(tmp_path, "partial", approve=True)
    errors = cli.publish_article(load(tmp_path, "partial"), ["devto", "hashnode"], PublishState(tmp_path))
    assert errors
    saved = json.loads((tmp_path / ".publish-state.json").read_text())
    assert "devto" in saved["partial"] and "hashnode" not in saved["partial"]


def test_failed_platform_update_stays_pending(tmp_path):
    state = PublishState(tmp_path)
    state._data = {"s": {"content_hash": "old", "devto": {"id": "1", "url": "u", "published_at": "2026-05-01"},
                         "hashnode": {"id": "2", "url": "u", "published_at": "2026-05-01"}}}
    state.record_publish("s", "devto", "1", "u", "new")
    assert not state.needs_update("s", "new", "devto")
    assert state.needs_update("s", "new", "hashnode")
    assert state._data["s"]["devto"]["published_at"] == "2026-05-01"


def test_undeclared_destination_is_never_created(tmp_path):
    write_article(tmp_path, "only-dev", approve=True, platform=["DEV"])
    errors = cli.publish_article(load(tmp_path, "only-dev"), ["hashnode"], PublishState(tmp_path))
    assert errors == []


def test_devto_create_is_not_retried_and_duplicates_are_found(monkeypatch, tmp_path):
    write_article(tmp_path, "mine", approve=False)
    article = load(tmp_path, "mine")
    seen = []

    class Response:
        status_code, headers, text = 503, {}, ""

        def raise_for_status(self):
            raise RuntimeError("503")

    client = DevToClient()
    monkeypatch.setattr(client.session, "request", lambda *a, **k: seen.append(a) or Response())
    with pytest.raises(RuntimeError):
        client._request("POST", "https://dev.to/api/articles")
    assert len(seen) == 1

    class Page:
        def json(self):
            return [{"id": 9, "url": "u", "title": "Other", "canonical_url": "https://zachary-sturman.com/articles/mine"}]

    monkeypatch.setattr(client, "_request", lambda *a, **k: Page())
    assert "id 9" in client.find_existing(article)


def test_videos_become_links(tmp_path):
    write_article(tmp_path, "vid", approve=False, body="![1 Create new.mov](images/1 Create new.mp4)")
    out = transform_for_platform(load(tmp_path, "vid"), "devto")
    assert out.startswith("[Watch the video: 1 Create new](https://raw.") and "%20" in out


def test_published_at_keeps_quotes_and_nested_metadata(tmp_path):
    write_article(tmp_path, "meta", approve=False, summary='He said: "yes"', approvedAssetHashes={"a.png": "1"})
    assert ensure_published_at(load(tmp_path, "meta"), "2026-01-01")
    post = frontmatter.load(tmp_path / "meta/index.md")
    assert post["summary"] == 'He said: "yes"' and post["approvedAssetHashes"] == {"a.png": "1"}


def test_live_post_images_stay_at_their_original_paths():
    assert preflight.missing_legacy_assets(REPO) == []


def test_every_public_bundle_passes_preflight():
    articles = discover_articles(REPO)
    known = {a.slug for a in articles}
    assert {a.slug: e for a in articles if (e := preflight.check_article(a, known)[0])} == {}


def test_workflow_is_paused_and_records_partial_results():
    text = (REPO / ".github/workflows/publish.yml").read_text()
    flow = yaml.safe_load(text)
    assert "vars.PUBLISH_ENABLED == 'true'" in flow["jobs"]["publish"]["if"]
    assert flow[True]["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True
    commit = flow["jobs"]["publish"]["steps"][-1]
    assert commit["if"].startswith("always()") and "git add .publish-state.json published" in commit["run"]
    run = next(s for s in flow["jobs"]["publish"]["steps"] if s.get("name") == "Run publish")["run"]
    assert "${{" not in run


def test_revision_updates_the_existing_post_and_unrelated_draft_is_refused(tmp_path):
    from article_drafts.local import LocalStore
    write_article(tmp_path / "published", "piece", approve=False)
    store = LocalStore({"repo_root": str(tmp_path)})
    state = PublishState(tmp_path)
    state.record_publish("piece", "devto", "42", "https://dev.to/x/piece", "old")
    draft = store.revise(store.get("legacy:piece"))
    draft = store.save(draft, body="Revised text.", metadata={"platform": ["DEV"]})

    def release(article):
        store.approve(article, article["review_digest"])
        ready = store.save(store.read(Path(article["directory"])), metadata={"publishAfter": "2026-01-01"}, revoke=False)
        return store.release(ready)

    stranger = store.save(draft, metadata={"articleId": "local-other"})
    with pytest.raises(ValueError, match="owns this published slug"):
        release(stranger)
    release(store.save(store.read(Path(draft["directory"])), metadata={"articleId": "legacy:piece"}))
    assert cli.publish_article(load(tmp_path, "piece"), ["devto", "hashnode"], state) == []
    assert Client.calls == [("update", "piece")]


def test_ideas_are_never_discovered(tmp_path):
    write_article(tmp_path / "ideas", "someday", approve=True)
    write_article(tmp_path, "ideas", approve=True)
    assert discover_articles(tmp_path) == []


def test_preparing_an_article_never_contacts_a_site(tmp_path, monkeypatch):
    """Save, approve, release, preflight, preview and dry run with every credential and switch on."""
    import socket
    from article_drafts.local import LocalStore

    def refuse(*args, **kwargs):
        raise AssertionError("preparation tried to use the network")

    class NeverUsed(Client):
        def __init__(self):
            self.publish = self.update = self.find_existing = refuse

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(cli, "get_platform_registry", lambda: {"devto": NeverUsed})
    monkeypatch.setattr(config, "DEVTO_API_KEY", "key")
    monkeypatch.setenv("PUBLISH_ENABLED", "true")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".publish-state.json").write_text("{}")

    write_article(tmp_path / "published", "piece", approve=False)
    store = LocalStore({"repo_root": str(tmp_path)})
    draft = store.revise(store.get("legacy:piece"))
    draft = store.save(draft, body="New text.", metadata={"platform": ["DEV"]})
    store.approve(draft, draft["review_digest"])
    ready = store.save(store.read(Path(draft["directory"])), metadata={"publishAfter": "2026-01-01"}, revoke=False)
    assert store.release(ready)["prepared_only"] is True
    for flag in ("--dry-run", "--preview"):
        monkeypatch.setattr(sys, "argv", ["publish", "--all", "--platform", "devto", flag])
        cli.main()
    assert (tmp_path / ".publish-state.json").read_text() == "{}"


def test_lost_create_response_cannot_become_a_second_post(tmp_path, monkeypatch):
    """The site accepted the post but the answer never arrived; the next run must stop."""
    write_article(tmp_path, "lost", approve=True)

    class Lost(Client):
        def publish(self, article, body, tags, cover):
            Client.calls.append(("create", article.slug))
            Client.existing = "https://dev.to/x (id 7)"
            raise TimeoutError("no response")

    monkeypatch.setattr(cli, "get_platform_registry", lambda: {"devto": Lost})
    assert cli.publish_article(load(tmp_path, "lost"), ["devto"], PublishState(tmp_path))
    errors = cli.publish_article(load(tmp_path, "lost"), ["devto"], PublishState(tmp_path))
    assert Client.calls == [("create", "lost")] and "duplicate" in errors[0]


def test_second_run_sends_nothing_and_failed_revision_recovers(tmp_path):
    from test_publish_approval import approve_file
    write_article(tmp_path, "twice", approve=True, publishedAt="2026-01-01")
    for _ in range(2):
        assert cli.publish_article(load(tmp_path, "twice"), ["devto"], PublishState(tmp_path)) == []
    assert Client.calls == [("create", "twice")]
    write_article(tmp_path, "twice", approve=False, publishedAt="2026-01-01", body="Revised.")
    cli.publish_article(load(tmp_path, "twice"), ["devto"], PublishState(tmp_path))
    assert len(Client.calls) == 1  # the revision is not approved yet
    approve_file(tmp_path, "twice")
    Client.fail = True
    assert cli.publish_article(load(tmp_path, "twice"), ["devto"], PublishState(tmp_path))
    Client.fail = False
    assert cli.publish_article(load(tmp_path, "twice"), ["devto"], PublishState(tmp_path)) == []
    assert Client.calls == [("create", "twice"), ("update", "twice")]


def test_payload_uses_the_owned_canonical_and_released_image_paths(tmp_path):
    folder = write_article(tmp_path / "published", "pics", approve=False, body="![a](images/my pic.png)",
                           cover_image="images/cover.png")
    (folder / "images").mkdir()
    for name in ("my pic.png", "cover.png"):
        (folder / "images" / name).write_bytes(b"x")
    article = load(tmp_path, "pics")
    payload = DevToClient()._build_payload(article, transform_for_platform(article, "devto"), [], cli.cover_image_url(article))["article"]
    base = config.github_raw_base() + "/published/pics/images/"
    assert payload["canonical_url"] == "https://zacharysturman.com/articles/pics"
    assert payload["body_markdown"].strip() == f"![a]({base}my%20pic.png)" and payload["main_image"] == base + "cover.png"


def test_approving_a_revision_keeps_its_original_date(tmp_path):
    from article_drafts.local import LocalStore
    write_article(tmp_path / "published", "old", approve=False, publishedAt="2026-05-12", publishAfter="2026-05-12")
    store = LocalStore({"repo_root": str(tmp_path)})
    draft = store.revise(store.get("legacy:old"))
    store.approve(draft, draft["review_digest"])
    assert store.read(Path(draft["directory"]))["metadata"]["publishAfter"] == "2026-05-12"


def test_release_carries_no_private_ids_and_can_be_repeated(tmp_path):
    from article_drafts.local import LocalStore
    page, other = "324aec944d3c" + "0" * 20, "306aec94-4d3c-0000-0000-000000000001"
    manifest = tmp_path / "projects.json"
    manifest.write_text(json.dumps([{"id": other, "slug": "top-note"}]))
    write_article(tmp_path / "drafts", "local-" + page, approve=False, title="Piece", canonical_url="https://zacharysturman.com/articles/piece")
    store = LocalStore({"repo_root": str(tmp_path), "portfolio_projects_manifest": str(manifest)})
    folder = tmp_path / "drafts" / ("local-" + page)
    meta = {"articleId": "local-" + page, "slug": "piece", "notionPageId": page, "notionSourceURL": "https://app.notion.com/p/x-" + page,
            "projects": [other, "306aec94-4d3c-0000-0000-000000000002", "Better Workspace"]}
    store.save(store.read(folder), metadata=meta)
    for _ in range(2):
        article = store.read(folder)
        store.approve(article, article["review_digest"])
        store.release(store.save(store.read(folder), metadata={"publishAfter": "2026-01-01"}, revoke=False))
    text = (tmp_path / "published/piece/index.md").read_text()
    assert "aec94" not in text and frontmatter.loads(text)["projects"] == ["top-note", "Better Workspace"]
    assert "published" not in [a["category"] for a in store.list()["articles"]]  # shown once, as the working copy
    assert preflight.check_article(load(tmp_path, "piece"), {"piece"})[0] == []


@pytest.mark.parametrize("private", ["Mail person@gmail.com", "Saved in /Users/person/Work", "https://www.notion.so/X-324aec944d3c" + "0" * 20])
def test_private_details_block_publishing(tmp_path, private):
    write_article(tmp_path / "published", "leak", approve=False, body=private)
    errors, _ = preflight.check_article(load(tmp_path, "leak"), {"leak"})
    assert any(e.startswith("contains a ") for e in errors)
