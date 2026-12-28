# Local editorial workflow supersedes this design

Use [LOCAL_ARTICLES.md](LOCAL_ARTICLES.md) for the current five-phase Markdown workflow and [LOCAL_ARTICLE_VALIDATION.md](LOCAL_ARTICLE_VALIDATION.md) for validation. The Notion article generation/sync design below is retained for migration and compatibility history; it is not the active editorial or release path.

# Article Drafts

`article_drafts/` is this repository's backend for Content Manager. It
generates evidence-grounded article drafts in Notion, records explicit
approval, syncs approved articles into this repository, and mirrors publishing
results back to Notion. It never publishes: publication stays with
`python -m publish` in GitHub Actions, which verifies the approval recorded here.

Run every command from the repository root with the project virtualenv. Each
prints one JSON object.

```sh
.venv/bin/python -m article_drafts generate --request request.json [--dry-run]
.venv/bin/python -m article_drafts availability --request request.json
.venv/bin/python -m article_drafts ideas [--lookback-days N] [--limit N] [--no-model] [--cached]
.venv/bin/python -m article_drafts digest  --page-id <id>
.venv/bin/python -m article_drafts approve --page-id <id> --review-digest <sha256>
.venv/bin/python -m article_drafts revoke  --page-id <id>
.venv/bin/python -m article_drafts sync [--dry-run]
.venv/bin/python -m article_drafts publish-status [--dry-run] [--no-fetch]
.venv/bin/python -m article_drafts ensure-schema [--dry-run]
```

Hammerspoon's `content_jobs` module runs `generate` for Content Manager
requests, and runs `sync` then `publish-status` hourly.

## Configuration

Defaults are in `article_drafts/config.py`. Private IDs and paths are blank there and come
from the config file (`DEFAULT_CONFIG_PATH`), which can override any key. `--config` selects another file.

| Key | Default | Meaning |
| --- | --- | --- |
| `notion_env_path` | blank | Existing secure source of `NOTION_TOKEN` (nothing is copied) |
| `articles_database_id` | blank | Existing `posts` database |
| `social_drafts_src` | blank | Shared evidence collectors, LM Studio client, and JSON validation |
| `lm_studio_endpoint`, `lm_studio_model` | `http://localhost:1234/v1`, `google/gemma-4-12b-qat` | Local model only (loopback enforced) |
| `sync_commit` / `sync_push` | `true` / `false` | Commit synced articles locally; push only when enabled |
| `idea_lookback_days`, `idea_min_days`, `idea_min_span_days` | `60`, `3`, `7` | Idea window, and how recurring a project's activity must be to qualify |
| `idea_min_content_records`, `idea_medium_min_records` | `4`, `10` | Substantive records an idea needs, and how many before it suggests medium rather than short |
| `idea_max_projects` | `12` | Upper bound on projects the model is asked about per refresh (every qualifying project, normally) |
| `telemetry_command` | blank | Telemetry's read-only `export-social-evidence`, used only to count active days |
| `state_directory` | `article-drafts` beside the config file | Journal, locks, last reports, sync state |

Install the extra local dependencies once:
`.venv/bin/python -m pip install python-dotenv pytest`.

## Generation pipeline

1. **Evidence**: only the selected sources (Work Logs, git commits, Claude and
   Codex conversations, project Notion fields and README, project images),
   restricted to the chosen project. These use Social Drafts' collectors, with
   their redaction of secrets, emails, and home paths. Author notes are passed
   as `author-supplied` records. Every record carries a strength (`recorded`,
   `logged`, `documented`, `assistant-reported`, `author-supplied`), and
   Claude/Codex summaries are never treated as verified.
2. **Sufficiency**: too little technical evidence returns
   `insufficient_evidence` before any model call.
3. **Voice**: with "published content" selected, a style profile and two
   excerpts come from this repository's published articles. One is the most
   relevant; the other is "How I Use Notion…" or "The Wolf Project…".
   Long-form prompts are separate from Social Drafts' short-form prompts.
4. **Outline, then sections**: the loaded model has an 8k context, so the
   article is written one section per call. With outline-first, the outline is
   returned for editing before any writing.
5. **Validation per section**:
   - citations must quote evidence verbatim, after normalising whitespace and
     punctuation; a minority of unverifiable citations are dropped and reported;
   - numbers must come from non-assistant evidence;
   - URLs must appear in evidence;
   - code must be copied from changed files (and only when Include Code is on);
   - no commit hashes, style-example sentences, or repeated sentences;
   - no level-1 headings or unclosed code blocks.
   An independent audit call must then mark the section supported and specific.
   Each section gets up to three attempts; otherwise the run returns
   `unsupported_claims` and nothing is created.
   **Perspective.** Every sentence is one of three kinds:
   - **Fact:** supported by records. First person for the author's actions is
     fine ("I moved the data to local files").
   - **Interpretation:** the generator's reading of why the work went a certain
     way. It must contain a visible qualifier such as "seems", "suggests", or
     "reading back through the commits". It is allowed only with
     `article_options.perspective = "qualified_inference"` (the default),
     limited to two per section, passed to the audit as such, and reported in
     `interpretations`.
   - **Author perspective:** "I wanted", "my goal", feelings and opinions.
     These are allowed only with author notes, only when the section cites
     them, and only when the sentence uses the notes' wording rather than
     extending them.

   Without notes, the introduction is given the project's own records and
   opens from what they show. If a section's last attempt fails only because
   some sentences speak for the author, those sentences are removed and the
   rest is validated and audited again. Removing a sentence can't add a claim.
   Each run returns `context_questions`: where the author's own words would
   help. They are shown in Content Manager and never written into the article.
6. **Article checks**: length, unique headings, and duplicate or near-duplicate
   comparison against Notion articles and this repository. Identical requests
   within 24 hours return `duplicate_request`.
7. **Draft**: a Notion page with `status = draft`, no approval, `posted` false,
   the project relation, tags, and destinations. The body goes in as Markdown,
   images are uploaded with the file-upload API, and the page is read back to
   verify it is unapproved. An uncertain create is never retried automatically.

## Sandbox runs (testing with simulated input)

A request with `"sandbox": true` runs the whole pipeline: real (read-only)
evidence, LM Studio, every validator, and the audit. The difference is
`SandboxServices`:
- every Notion write is refused;
- the draft is written to `<state_directory>/sandbox/drafts/<id>.json`, with
  the properties a real draft would get, and verified to be unapproved;
- a separate sandbox journal is used, and images are not uploaded.

The result's `page_id` is `null`; the draft's location is in `sandbox_draft`.
Use this to test with simulated author notes: nothing from a sandbox run can
become evidence, a Notion page, or publishable content.

The worker also writes its result line to `<request>.result.json` beside the
running request. Hammerspoon's `content_jobs` reads that file when stdout
can't be parsed.

## Idea suggestions

`ideas` suggests articles from work that recurs over days or weeks. It is
read-only: it never writes to Notion, and the result is cached in
`<state_directory>/ideas.json`, which `--cached` prints.

1. **Activity**: every project's Work Logs, git commits, and Claude/Codex
   conversations in the window (60 days by default), plus active days from
   Telemetry's file activity. Dependency and build folders are ignored.
2. **Grouping**: records are matched to Notion projects by relation, by the
   project's **Local Directory** or **repo roots**, or by folder name.
3. **Qualifying**: a project must be active on at least 3 days spread over at
   least 7. It also needs 4 records that say what was done, from 2 different
   days. Work-log lines that only list apps or changed-file counts don't count,
   and neither do trivial commits or assistant error replies.
4. **Existing articles**: if an article is already linked to the project, or
   names it in its title, only work after that article counts.
5. **Ideas**: the model sees records spread across the whole period and
   proposes up to two angles per project. Each idea must:
   - cite at least 3 records from at least 2 dates;
   - avoid generic language;
   - not repeat an existing article.

   A "why" is kept only when it quotes your own words verbatim: the project's
   one-liner or summary, or what you asked an assistant. Otherwise the idea says
   that the reason is missing.
6. **Using an idea**: Content Manager pre-fills the Generate form with the
   project, the lookback, the sources, and the article type. When there is a
   "why", it goes into Notes. The request carries `idea` (`title`, `angle`,
   `evidence_ids`): the outline follows the angle, and the idea's records lead
   the evidence. The draft is an ordinary unapproved draft.

## Approval and synchronization

- `approve` re-reads the page and refuses unless the review digest of the
  current title, summary, tags, cover, and Markdown body equals the digest
  Content Manager displayed. It also refuses when the body is incomplete or has
  unresolved image placeholders. It writes `Approval Fingerprint`,
  `Approved At`, and `status = ready to publish`.
- `sync` writes only rows whose current digest still equals `Approval
  Fingerprint`. A mismatch withdraws the approval (`status = reviewing`) and
  never re-approves. It then:
  - creates `<slug>/index.md` (plus `images/`) only for a new folder, or one
    whose `notionPageId` is this page. Another article's folder, hand edits,
    and uncommitted changes are reported as `Conflict`.
  - keeps `publishedAt`, `canonical_url`, existing images, and
    `.publish-state.json` untouched, and never writes `publishedAt`, so the
    portfolio site does not show unpublished drafts.
  - writes `status: ready to post`, `approvedFingerprint` (the publisher's
    repository fingerprint of exactly the written file), `approvedAt`,
    `notionPageId`, and `publishAfter` from `post on`.
  - commits only that folder. It pushes only when `sync_push` is enabled.
  - re-verifies approval after the pre-commit hook runs.
  - withdraws approval from an unpublished repository copy (`status: draft`)
    when its Notion approval is revoked or stale.
- `publish-status` reads `.publish-state.json` and frontmatter from
  `origin/main` (written by GitHub Actions). It fills the URL, `Published At`,
  and `Publishing Status` properties. A status is Partially Published when the
  `platform` list names a platform that hasn't been posted to.

## Publisher guarantee (`publish/approval.py`)

`status: ready to post` alone no longer publishes. Before first publication,
scheduled publication, `--force`, or updating an already-published article,
the publisher recomputes the repository fingerprint (title, summary, tags,
cover, canonical URL, series, body) and requires it to equal `approvedFingerprint`.
Scheduling and bookkeeping fields (`publishAfter`, `publishedAt`, `updatedAt`, …)
are excluded. Blocked articles are logged, and annotated in GitHub Actions; they
don't count as errors, so confirmed results are still committed, and they never
use the `--limit 1` slot. Existing published articles have no fingerprint, so
they are left alone. Updating one requires approving it in Content Manager.

`strip-metadata.py` (pre-commit) keeps `approvedFingerprint`, `approvedAt`, and
`notionPageId`.

## Tests

```sh
.venv/bin/python -m pytest -q tests
```

These cover publisher approval, repository tooling, sync, approval,
publish-state mirroring, and the generation pipeline. They use fakes and
temporary repositories, never the network, and never modify the real
`.publish-state.json`.
