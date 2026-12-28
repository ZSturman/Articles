# Local editorial cutover — October 12, 2026

The five-phase local Markdown editor is implemented. Use Content Manager → Generate → Article. See [LOCAL_ARTICLES.md](LOCAL_ARTICLES.md) and [the validation report](LOCAL_ARTICLE_VALIDATION.md).

Nine public bundles now live in `published/`; 26 Notion records were preserved privately with backups. The live calibration draft is `drafts/voice-calibration-2026-10-12/index.md`, including a real ComfyUI hero. It is unapproved. Review voice/facts and unresolved transition warnings before treating it as publishable.

Four older drafts still need actual media in place of existing missing placeholders; approval blocks them. Publication remains paused. No GitHub push or portfolio deployment occurred; the existing unpushed commits and unrelated changes are preserved. Explicit public release preparation is documented in LOCAL_ARTICLES.md, followed by review/commit/push and the independent portfolio deployment when publication is resumed.

Run `.venv/bin/python -m pytest -q tests` to repeat all 140 offline backend tests. Keep private drafts/archive/backups covered by a private backup service. Native outline drag/drop should be manually verified in the app; automated gesture controls were unreliable.

## Earlier workspace notes

# Next steps

Workspace reconciliation and task records are kept locally, outside Git.
