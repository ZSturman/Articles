"""Local lifecycle, checkpoint approvals, voice isolation, assets and publication boundaries."""
import copy
from pathlib import Path
import pytest
from article_drafts.config import DEFAULTS
from article_drafts.editor import Editor
from article_drafts.local import LocalStore, assets
from publish.approval import approval_status
from publish.discover import discover_articles, _parse_article
from tests.test_article_generation import FakeServices, FakeModel, REQUEST


class Model(FakeModel):
    def call(self, system, context, schema, name, tokens, temperature):
        self.calls.append((name, context))
        if name == "article_assembly":
            return {"observations": ["The problem leads to the implementation and remaining work."],
                    "suggested_order": [s["id"] for s in context["sections"]], "length_advice": "Keep the current length.", "voice_advice": "Keep the plain technical voice."}
        if name == "article_transition":
            return {"markdown": ""}
        if name == "article_media":
            return {"proposals": [{"position": "hero", "kind": "hero", "purpose": "Show a physical dial", "prompt": "A physical dial", "alt": "Illustration of a physical dial"}]}
        raise AssertionError(name)


class Services(FakeServices):
    def voice_catalog(self):
        return [{"slug": "voice", "title": "The author's article", "excerpt": "Notion is where almost every project I work on starts.", "preferred": True}]


@pytest.fixture
def workspace(tmp_path):
    cfg = {**DEFAULTS, "repo_root": str(tmp_path), "editor_chunk_words": 350}
    service = Services(model=Model())
    return cfg, service, Editor(cfg, service)


def prepare(workspace):
    cfg, service, editor = workspace
    return editor.run({**REQUEST, "action": "prepare"})["article"]


def run(workspace, article, action, **extra):
    result = workspace[2].run({"action": action, "article_id": article["id"], "revision": article["revision"], **extra})
    return result.get("article", result)


def outline(workspace):
    article = prepare(workspace)
    article = run(workspace, article, "outline")
    return run(workspace, article, "approve_outline")


def complete(workspace):
    article = outline(workspace)
    for row in article["workspace"]["outline"]:
        article = run(workspace, article, "section", section_id=row["id"])
        article = run(workspace, article, "approve_section", section_id=row["id"])
    article = run(workspace, article, "assembly")
    article = run(workspace, article, "approve_assembly")
    return run(workspace, article, "finish_media")


def test_phase_gates_resume_and_no_generation_on_approval(workspace):
    article = prepare(workspace)
    assert article["workspace"]["phase"] == 1 and not article["approval"]
    assert not workspace[1].created
    with pytest.raises(ValueError, match="Approve the outline"):
        run(workspace, article, "section", section_id="missing")
    with pytest.raises(ValueError, match="five"):
        run(workspace, article, "approve", review_digest=article["review_digest"])
    article = run(workspace, article, "outline")
    assert article["workspace"]["phase"] == 2 and workspace[1].model.calls[0][0] == "outline"
    assert all(kind != "section" for kind, _ in workspace[1].model.calls)
    loaded = LocalStore(workspace[0]).get(article["id"])
    assert loaded["workspace"] == article["workspace"]
    assert (Path(article["directory"]) / ".history").is_dir()


def test_exact_context_and_voice_selection(workspace):
    article = prepare(workspace)
    selected = [r["id"] for r in article["workspace"]["context"][:3]]
    article = run(workspace, article, "context", selected_context=selected, selected_voice=[], notes="")
    article = run(workspace, article, "outline")
    context = workspace[1].model.calls[0][1]
    assert context["style_examples"] == []
    assert len(context["evidence"]) == 3 and not context["author_notes_available"]


def test_sections_are_individual_and_only_approved_sections_advance(workspace):
    article = outline(workspace)
    rows = article["workspace"]["outline"]
    with pytest.raises(ValueError, match="earlier"):
        run(workspace, article, "section", section_id=rows[1]["id"])
    article = run(workspace, article, "section", section_id=rows[0]["id"])
    assert len(article["workspace"]["sections"]) == 1 and article["workspace"]["phase"] == 3
    assert not article["workspace"]["sections"][rows[0]["id"]]["approved"]
    with pytest.raises(ValueError, match="every section"):
        run(workspace, article, "assembly")
    assert next(c for k, c in workspace[1].model.calls if k == "section")["style_example"]["title"] == "The author's article"


def test_complete_workflow_and_asset_approval_release(workspace):
    article = complete(workspace)
    assert article["workspace"]["complete"] and not article["approval"]
    image = Path(article["directory"]) / "images/cover.png"
    image.parent.mkdir(); image.write_bytes(b"image A")
    article = LocalStore(workspace[0]).get(article["id"])
    article = run(workspace, article, "save_article", cover_image="images/cover.png")
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    assert article["approval"]
    article = run(workspace, article, "save_article", publishAfter="2020-01-01T10:00:00-08:00")
    release = run(workspace, article, "release")
    public = Path(release["release"]["path"])
    assert not (public / ".editor.json").exists() and not (public / ".history").exists()
    assert (public / "images/cover.png").read_bytes() == b"image A"
    published = discover_articles(Path(workspace[0]["repo_root"]))
    assert len(published) == 1 and approval_status(published[0])[0]
    image.write_bytes(b"image B")
    changed = LocalStore(workspace[0]).get(article["id"])
    assert not changed["approval"]
    with pytest.raises(ValueError, match="ready"):
        run(workspace, changed, "release")


def test_reorder_and_edit_invalidate_downstream_approvals(workspace):
    article = complete(workspace)
    article = run(workspace, article, "reopen_outline")
    reversed_rows = list(reversed(article["workspace"]["outline"]))
    article = run(workspace, article, "approve_outline", outline=reversed_rows)
    assert not article["workspace"]["complete"]
    assert not any(s["approved"] for s in article["workspace"]["sections"].values())
    assert article["workspace"]["transitions"] == {}


def test_stale_edits_external_edits_and_archive(workspace):
    article = prepare(workspace)
    fresh = run(workspace, article, "context", selected_context=article["workspace"]["selected_context"], selected_voice=[])
    with pytest.raises(ValueError, match="changed"):
        run(workspace, article, "outline")
    archived = run(workspace, fresh, "archive")
    assert archived["declined"]
    restored = run(workspace, archived, "restore")
    assert restored["category"] == "drafts" and not restored["approval"]


def test_private_folders_never_discovered_by_publisher(workspace):
    prepare(workspace)
    root = Path(workspace[0]["repo_root"])
    assert discover_articles(root) == []
    with pytest.raises(ValueError, match="[Uu]nsafe"):
        assets(root, "![x](../secret.png)")


def test_missing_media_and_byte_change_block_publisher(workspace):
    article = complete(workspace)
    article = run(workspace, article, "save_article", markdown=article["markdown"] + "\n\n![x](images/missing.png)")
    with pytest.raises(ValueError, match="Missing"):
        run(workspace, article, "approve", review_digest=article["review_digest"])


def test_generation_failures_preserve_checkpoint(workspace):
    article = outline(workspace)
    workspace[1].model.audit_supported = False
    with pytest.raises(ValueError, match="three attempts"):
        run(workspace, article, "section", section_id=article["workspace"]["outline"][0]["id"])
    assert LocalStore(workspace[0]).get(article["id"])["revision"] == article["revision"]


def test_local_list_needs_no_notion(workspace, monkeypatch):
    prepare(workspace)
    monkeypatch.setattr("article_drafts.notion.NotionClient.from_config", lambda *_: (_ for _ in ()).throw(AssertionError("Notion must not be used")))
    assert Editor(workspace[0]).run({"action": "list"})["articles"]


def test_readers_work_during_writer_lease(workspace):
    article = prepare(workspace)
    with LocalStore(workspace[0]).lock():
        assert Editor(workspace[0]).run({"action": "list"})["articles"]
        assert Editor(workspace[0]).run({"action": "get", "article_id": article["id"]})["article"]["id"] == article["id"]


def test_failed_transition_keeps_assembly_and_requests_manual_input(workspace):
    article = complete(workspace)
    original = workspace[1].model.call
    def call(system, context, schema, name, tokens, temperature):
        if name == "article_transition":
            return {"markdown": "## This is not a transition"}
        return original(system, context, schema, name, tokens, temperature)
    workspace[1].model.call = call
    article = run(workspace, article, "assembly")
    assert article["workspace"]["phase"] == 4
    assert all(t["markdown"] == "" and t.get("error") for t in article["workspace"]["transitions"].values())
    assert any("manual input" in w for w in article["workspace"]["warnings"])


def test_date_changes_keep_approval_and_future_releases_stay_private(workspace):
    article = complete(workspace)
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    article = run(workspace, article, "save_article", publishAfter="2099-01-01")
    assert article["approval"]
    with pytest.raises(ValueError, match="Scheduled"):
        run(workspace, article, "release")


def test_secrets_cannot_be_used_as_media(workspace):
    article = prepare(workspace)
    folder = Path(article["directory"])
    (folder / ".env").write_text("private")
    with pytest.raises(ValueError, match="Unsafe"):
        assets(folder, "![image](.env)")


def test_long_context_files_are_inspectable_passages(workspace):
    from article_drafts.local_services import LocalServices
    root = Path(workspace[0]["repo_root"])
    source = root / "context.md"
    source.write_text("# Opening\n" + "opening facts " * 180 + "\n## Later topic\n" + "distinct later facts " * 100)
    service = LocalServices(workspace[0], with_model=False)
    rows, report = service.collect({"sources": [], "context_files": [str(source)]}, __import__('datetime').datetime.now())
    assert len(rows) > 2 and len({r["id"] for r in rows}) == len(rows)
    assert any("Later topic" in r["facts"] for r in rows)
    assert all(len(r["facts"]) <= 1000 for r in rows)


def test_failed_render_resumes_and_completed_image_can_regenerate(workspace, monkeypatch):
    from article_drafts.media import render
    from types import SimpleNamespace
    cfg = workspace[0]
    root = Path(cfg["repo_root"])
    worker_root = root / "worker"
    (worker_root / ".venv/bin").mkdir(parents=True)
    (worker_root / ".venv/bin/python").touch()
    cfg["media_pipeline_root"] = str(worker_root)
    folder = root / "drafts/image-test"; folder.mkdir(parents=True)
    source = root / "output.png"; source.write_bytes(b"generated")
    requests = []
    def command(args, **kwargs):
        request = __import__('json').loads(Path(args[-1]).read_text()); requests.append(request)
        if len(requests) == 1:
            return SimpleNamespace(returncode=2, stdout='{"status":"error","reason":"render interrupted"}', stderr="")
        return SimpleNamespace(returncode=0, stdout=__import__('json').dumps({"status": "ok", "output": str(source)}), stderr="")
    monkeypatch.setattr("article_drafts.media.subprocess.run", command)
    proposal = {"id": "hero", "prompt": "An illustration"}
    with pytest.raises(ValueError, match="interrupted"):
        render(cfg, folder, proposal, lambda _: None)
    proposal["asset"] = render(cfg, folder, proposal, lambda _: None)
    render(cfg, folder, proposal, lambda _: None)
    assert requests[0]["render_id"] == requests[1]["render_id"]
    assert requests[2]["render_id"] != requests[1]["render_id"]


def test_site_release_date_does_not_block_cross_posting(workspace):
    from publish.__main__ import filter_due_articles
    from publish.state import PublishState
    article = complete(workspace)
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    article = run(workspace, article, "save_article", publishAfter="2020-01-01T10:00:00-08:00")
    run(workspace, article, "release")
    root = Path(workspace[0]["repo_root"])
    public = discover_articles(root)
    assert len(filter_due_articles(public, PublishState(root), platforms=["devto", "hashnode"])) == 1


def test_partial_cross_post_remains_due_without_repeating_success(workspace):
    from publish.__main__ import filter_due_articles
    from publish.state import PublishState
    article = complete(workspace)
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    article = run(workspace, article, "save_article", publishAfter="2020-01-01T10:00:00-08:00")
    run(workspace, article, "release")
    root = Path(workspace[0]["repo_root"])
    public = discover_articles(root)
    state = PublishState(root)
    state.record_publish(public[0].slug, "devto", "1", "https://dev.to/example", "hash")
    assert filter_due_articles(public, state, platforms=["devto", "hashnode"])
    assert not filter_due_articles(public, state, platforms=["devto"])
    state.record_publish(public[0].slug, "hashnode", "2", "https://example.hashnode.dev", "hash")
    assert not filter_due_articles(public, state, platforms=["devto", "hashnode"])


def test_archiving_working_copy_keeps_public_snapshot_visible(workspace):
    article = complete(workspace)
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    article = run(workspace, article, "save_article", publishAfter="2020-01-01T10:00:00-08:00")
    run(workspace, article, "release")
    archive = run(workspace, article, "archive")
    assert archive["id"].startswith("archived:")
    items = LocalStore(workspace[0]).list()["articles"]
    assert {a["category"] for a in items} == {"archive", "published"}
    assert LocalStore(workspace[0]).get(archive["id"])["declined"]
    restored = run(workspace, archive, "restore")
    assert restored["id"] == article["id"] and not restored["approval"]


def test_ready_assigns_article_date_and_preserves_approval_after_time_change(workspace):
    from datetime import datetime
    article = complete(workspace)
    article = run(workspace, article, "save_article", publishAfter="2099-01-01")
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    assert datetime.fromisoformat(article["post_on"]) < datetime.fromisoformat("2099-01-01T00:00:00+00:00")
    assert article["approval"]
    article = run(workspace, article, "save_article", publishAfter="2099-02-03T14:35:00-08:00")
    assert article["approval"] and "14:35" in article["post_on"]


def test_article_cadence_ignores_unready_dates_and_adds_two_days(workspace):
    from datetime import datetime, timedelta
    first = complete(workspace)
    first = run(workspace, first, "approve", review_digest=first["review_digest"])
    workspace[1].model = Model()
    second = complete(workspace)
    second = run(workspace, second, "save_article", publishAfter="2099-01-01")
    second = run(workspace, second, "approve", review_digest=second["review_digest"])
    assert datetime.fromisoformat(second["post_on"]) == datetime.fromisoformat(first["post_on"]) + timedelta(days=2)


def test_release_respects_future_time_today(workspace):
    from datetime import datetime, timedelta, timezone
    article = complete(workspace)
    article = run(workspace, article, "approve", review_digest=article["review_digest"])
    article = run(workspace, article, "save_article", publishAfter=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat())
    with pytest.raises(ValueError, match="Scheduled"):
        run(workspace, article, "release")
