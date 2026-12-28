# Local article workflow

Articles are local Markdown bundles. Social posts retain their independent Notion workflow.

## Storage and privacy

- `drafts/<id>/index.md` and `images/`: private working content, ignored by Git.
- `.editor.json` beside the draft: selected context, voice references, outline, section approvals, transition proposals and media placements.
- `.history/`: previous saved Markdown and editorial state; `.media-runs/`: resumable ComfyUI records.
- `archive/`: declined drafts and superseded release snapshots, ignored by Git.
- `published/<slug>/index.md` and referenced assets: public release content tracked by Git. Existing slugs and publication state are preserved.
- `migration-backups/notion/`: original Notion page/Markdown responses and import report, ignored by Git. Migration reads Notion and never changes or deletes its pages.

Back up drafts, archive and migration backups with Time Machine or another private backup. GitHub does not back up ignored content. Failed/truncated imports require attention in the migration report; temporary Notion media URLs block approval.

## Five phases in Content Manager

1. Select project, evidence sources, lookback, additional local context files, article type, target words, direction and author notes. Collect and inspect individual records, deselect irrelevant records and choose published article voice references. The selected evidence is frozen with the draft. Voice examples are used for style, never as evidence of this article's facts.
2. Propose an outline. Drag sections into order; edit headings, narrative roles, purposes and target words; add/remove sections or select proposals and regenerate them with tips. Approve the outline before section generation. Roles fit the subject and article type; hooks, problems, explanations, digressions, resolutions, rethinking or calls to action are examples rather than a required template.
3. Generate one section at a time. Long sections are divided into bounded model calls. Each segment is checked for voice, copied style sentences, unsupported numbers, personal statements and evidence support, then audited independently. Save or edit and explicitly approve the section before the next section can be generated. Later text stays available for revision but loses its approval when earlier content changes.
4. Review ordering, pacing, length and voice from a bounded synopsis of every section. Generate transitions from adjacent section boundaries, edit them or leave direct cuts. Approved section bodies are preserved. Reopen the outline to change order or revisit section length; this invalidates downstream approvals. Approve the assembled article before media.
5. Suggest hero and inline media. Edit prompts, alt text and placement; generate illustrations through local ComfyUI or attach real screenshots/diagrams. Review images before placing them. Skip unnecessary media. Finish this phase and open final Review.

Phase approvals authorize only the next editorial phase. **Mark Ready** is a separate publication approval. It binds public metadata, Markdown and referenced local asset bytes. An external edit, changed image, stale revision or missing asset blocks approval/release. Dates alone never approve anything.

Save edits before changing sections or quitting. Saved drafts/checkpoints survive app restarts; submitted generation jobs continue through the existing Hammerspoon runner. A failed operation leaves the previous saved checkpoint intact; completed section segments are cached for retry and reports the reason. Maximum generation attempts are three; transport retries are bounded by the existing LM Studio client. It is safe to retry a failed section; an interrupted ComfyUI render is resumed rather than submitted twice. Explicit regeneration creates a new render; if ComfyUI is offline, the existing startup command is tried once.

## Offline operation and configuration

Default evidence comes from local Git, project README files, Claude/Codex histories, selected files and author notes. Published Markdown supplies voice examples. No Notion token or connection is required to load, edit, approve or generate articles. Work Logs require optional `enable_notion_evidence: true` and a connection; this is off by default.

The private JSON configuration is `DEFAULT_CONFIG_PATH` in `article_drafts/config.py`. Missing configuration uses defaults. Relevant overrides:

```json
{
  "repo_root": "/absolute/path/to/Articles",
  "lm_studio_endpoint": "http://localhost:1234/v1",
  "lm_studio_model": "google/gemma-4-12b-qat",
  "lm_context_tokens": 8192,
  "editor_chunk_words": 350,
  "enable_notion_evidence": false,
  "media_pipeline_root": "/absolute/path/to/Notion to ComfyUI",
  "article_media_workflow": "flux2-klein-quality"
}
```

Models and ComfyUI workflows must already be installed locally. Article requests reject remote LM endpoints and oversized model inputs. A larger target length creates more sections/segments rather than passing the whole article into one small context window. The assembly pass examines every section through excerpts and each boundary independently; it does not send the entire long article in one request. If selected context exceeds the input budget, deselect records or shorten notes; increase the configured context only when the loaded model actually supports it.

## Publication handoff (currently paused)

No content was published or pushed during this migration. The existing social publisher, article sync timer and GitHub publishing workflow remain paused. Legacy `sync`/`publish-status` CLI calls are safe no-ops after cutover; article lifecycle no longer writes back to Notion.

After explicit final approval, preparing a public release copies **only** Markdown and referenced assets into `published/<slug>/`; it excludes evidence, prompts, history and worker records. Future-dated articles remain private. Prepare using a JSON request with `action: release`, `article_id` and the current `revision`:

```sh
.venv/bin/python -m article_drafts workspace --request /absolute/path/to/release-request.json
```

This only prepares files; it does not commit, push, deploy or cross-post. Review those files, commit the specific `published/<slug>/` paths and push when publication has been explicitly resumed. The portfolio imports published bundles independently of DEV/Hashnode success. The release's `publishedAt` identifies the intended site release; actual deployment remains a separate operation. External platform results stay in `.publish-state.json`, keyed by the unchanged article slug. The site release date does not make a new article count as already syndicated; due runs retry missing selected/configured destinations without repeating successful ones.

Existing released bundles are read-only in the studio. **Create working revision** makes a private copy; editing and new approval happen there. Releasing an update replaces the same public slug and preserves existing platform IDs. Removing a working draft never removes its published snapshot.

## Tests

```sh
.venv/bin/python -m pytest -q tests
```

Tests use temporary workspaces and fake effects. For live disposable checks, use a separate `repo_root` and point `voice_repo_root` to the real corpus; `generate --dry-run` refuses checkpoint-writing operations without making changes. Live voice checks use a disposable local draft and never approve publication. Subjective voice quality still requires reading the sample; passing structural tests cannot prove that prose feels like the author.


## Ready scheduling (October 31, 2026)

First publication approval now replaces arbitrary draft dates with a proposed publication time two calendar days after the last approved/published article, ignoring unapproved/archived dates. If that slot is no longer future, use tomorrow at 10 a.m. in configured `timezone` (default America/Los_Angeles). Reapproving an already approved version preserves its schedule. Editing only `publishAfter` retains approval; content/assets still require fresh review. A timestamp later today blocks local release until that time, rather than comparing only its date.

Ready is still editorial approval. Nothing here automatically releases, commits, pushes, deploys, cross-posts or sends mail. Content Manager's status explains the missing release step for overdue local articles. Its Mac date/time editor and calendar drops can adjust the proposal. The article workspace computes its cadence independently of Notion/social-post availability.

Focused check: `.venv/bin/python -m pytest -q tests/test_local_editor.py` (22 passed with isolated workspaces; no publication/email).

## Ideas, archive and revisions (December 28, 2026)

- `ideas/<id>/index.md` (ignored by Git) holds title-only ideas. They are not listed in Content Manager
  and never publish. To start one, move its folder to `drafts/`. The Notion migration does not re-import it.
- `archive/` keeps merged and declined drafts, with an `archivedReason`. Nothing was deleted.
- To revise a published article, the draft must keep its identity: folder `drafts/<slug>/` and
  `articleId: legacy:<slug>` (what `revise` creates). The release then replaces the public bundle and the
  publisher updates the existing post. A draft with any other ID is refused.
- Video files are sent to DEV.to, Hashnode and Medium as links, because they do not play inline there.
