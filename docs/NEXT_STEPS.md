# Live article audit — December 29, 2026

- DEV.to: all ten posts load. The nine syndicated posts match `published/` exactly and use `zacharysturman.com`
  canonical URLs. "How's my eating" exists only on DEV.to and keeps its own URL as canonical.
- Hashnode: `zacharysturman.hashnode.dev` serves directly and no longer redirects to the old domain.
- Hashnode, done December 29, 2026: the Location-First and Wolf Project copies were corrected in the browser (canonical
  URLs, portfolio links, contact page, demo link), and the Hashnode profile website link now uses the current domain.
  Bodies match the prepared text exactly. No Hashnode page or the RSS feed mentions the old domain.
- Portfolio website, done December 29, 2026: all nine articles were synced by hand and checked live (text, canonical
  URLs, images, contact page, Wolf Project demo card). The portfolio's article sync could not read this repository's
  wrapped frontmatter and was repaired first. All 115 pages load and none mentions the old domain.
- Every link in `published/` works except the three ChewSense repositories.
- **Open:** those three repositories are private, so their links return 404 on DEV.to, and so does the
  Hows-My-Eating link (now Chew-Sense) in three Hashnode posts. They were reviewed; publishing them is the owner's decision.
- **Open:** the daily portfolio job, which includes the article sync, is still paused. A full rehearsal passed.

# Publishing cleanup — December 28, 2026

Publication is still paused. This work was merged to `main` and pushed on December 29, 2026; the notes below record the plan at the time.

Done locally:

- The canonical domain is `zacharysturman.com`. The old hyphenated domain now belongs to someone else, so
  the publisher rejects any article that mentions it (`RETIRED_DOMAINS` in `publish/config.py`).
- Publisher safeguards: explicit `PUBLISH_ENABLED` switch, preflight checks, duplicate lookup on DEV.to, no
  automatic retry of a create, unreadable state stops the run, state saved after every success, and
  per-platform change tracking.
- Root image folders restored, because live DEV.to posts load from them (`publish/legacy-assets.json`).
- All nine live posts have an unapproved update prepared. A rehearsal with the network blocked resolved each to UPDATE.

Decisions, in order:

1. Done December 29, 2026: reviewed and pushed, including the root image folders.
2. Done December 29, 2026: the portfolio site builds from `published/` and is live.
3. Done December 29, 2026: all nine DEV.to posts corrected.
4. Done by the owner: the Hashnode custom domain no longer redirects readers. The two posts there are corrected too (above).
5. Done December 28, 2026: the portfolio Worker is deployed and its API refuses the old domain.
6. Publish new articles one at a time.

Unapproved, DEV.to-only working revisions exist for all nine live posts. Follow [PUBLISHING.md](PUBLISHING.md).

Private data was removed from every unpushed commit on December 28, 2026. IDs and paths now live only in the private
config file. Commit with the GitHub noreply address, or a push publishes a personal one again.

On December 29, 2026 the nine published articles were approved for minimal corrections: current domain, contact page
instead of email, the n8n replacement note, and the working Wolf Project address. Titles, tags, summaries and dates
did not change. Older image files stay in place because other copies may still link to them.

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
