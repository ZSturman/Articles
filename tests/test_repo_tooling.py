"""The pre-commit tooling must keep the approval record and ignore non-article folders."""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), REPO / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_strip_metadata_keeps_the_approval_record(tmp_path):
    strip = load("strip-metadata.py")
    folder = tmp_path / "an-article"
    folder.mkdir()
    (folder / "index.md").write_text(
        "---\ntitle: T\nsummary: S\nstatus: ready to post\napprovedFingerprint: abc123\napprovedAt: 2026-10-10\n"
        "notionPageId: 1234\nprivate workflow note: drop me\n---\n\nBody.\n", encoding="utf-8")
    strip.process_article(folder)
    text = (folder / "index.md").read_text(encoding="utf-8")
    assert "approvedFingerprint: abc123" in text and "approvedAt: 2026-10-10" in text and "notionPageId: 1234" in text
    assert "private workflow note" not in text


def test_tooling_ignores_non_article_folders():
    for name in ("strip-metadata.py", "fix-articles.py", "validate-articles.py"):
        ignored = {n.lower() for n in load(name).IGNORED_NAMES}
        assert {"article_drafts", "tests", "docs", "publish"} <= ignored, name
