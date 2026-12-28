# Articles

Local Markdown editorial workspace and manually approved article publication.

- Editorial backend: `article_drafts/`; cross-poster: `publish/`; tests: `tests/`.
- Test: `.venv/bin/python -m pytest -q tests`.
- CLI: `.venv/bin/python -m article_drafts --help`.
- Private working material lives in ignored `drafts/` and `archive/`; public releases live in `published/<slug>/`.
- Preserve existing article URLs, platform IDs, `.publish-state.json`, voice corpus, custom paths, and unrelated work.
- Generation and phase approvals never authorize publication. Publication requires a separate explicit approval of the current text and asset bytes.
- Keep publication paused until the user explicitly asks to resume; never publish as a test.
- Notion is a migration/evidence adapter only. Local editorial operations must work without Notion credentials or connectivity.
- Document configuration, lifecycle changes, verification, and continuation work in README and docs.
