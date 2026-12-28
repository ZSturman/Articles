# Publishing cleanup — December 28, 2026

Publication is still paused. Nothing was published or pushed. The work is on the local branch `review/domain-and-publishing-cleanup`.

Done locally:

- The canonical domain is `zacharysturman.com`. The old hyphenated domain now belongs to someone else, so
  the publisher rejects any article that mentions it (`RETIRED_DOMAINS` in `publish/config.py`).
- Publisher safeguards: explicit `PUBLISH_ENABLED` switch, preflight checks, duplicate lookup on DEV.to, no
  automatic retry of a create, unreadable state stops the run, state saved after every success, and
  per-platform change tracking.
- Root image folders restored, because live DEV.to posts load from them (`publish/legacy-assets.json`).
- Two revisions prepared as updates to existing articles, unapproved: the 90-minute task and portfolio sync.

Needs a decision, in this order:

1. Review and commit this working tree on a branch, then push. The root image folders must be in that push.
2. Confirm the portfolio site still builds from `published/`.
3. Approve and send the DEV.to updates. All nine posts have canonical URLs on the old domain.
4. Fix the custom domain in Hashnode settings. This cannot be done from here.
5. Deploy the portfolio worker from its local branch `security/retire-old-domain`. The live API still trusts the old domain.
6. Publish new articles one at a time.

Still to do: create DEV.to-only working revisions for the seven correction-only posts. Follow [PUBLISHING.md](PUBLISHING.md).

Known limits: Hashnode and Medium have no duplicate lookup, so check those by hand before a first post.
Restoring root folders keeps a second copy of the images in the working tree; Git stores identical files once.

# Local editorial cutover — October 12, 2026

The five-phase local Markdown editor is implemented. Use Content Manager → Generate → Article. See [LOCAL_ARTICLES.md](LOCAL_ARTICLES.md) and [the validation report](LOCAL_ARTICLE_VALIDATION.md).

Nine public bundles now live in `published/`; 26 Notion records were preserved privately with backups. The live calibration draft is `archive/voice-calibration-2026-10-12/index.md`, including a real ComfyUI hero. It is unapproved. Review voice/facts and unresolved transition warnings before treating it as publishable.

Four older drafts still need actual media in place of existing missing placeholders; approval blocks them. Publication remains paused. No GitHub push or portfolio deployment occurred; the existing unpushed commits and unrelated changes are preserved. Explicit public release preparation is documented in LOCAL_ARTICLES.md, followed by review/commit/push and the independent portfolio deployment when publication is resumed.

Run `.venv/bin/python -m pytest -q tests` to repeat the offline backend tests. Keep private drafts/archive/backups covered by a private backup service. Native outline drag/drop should be manually verified in the app; automated gesture controls were unreliable.

## Earlier workspace notes

# Next steps

Workspace reconciliation and task records are kept locally, outside Git.
