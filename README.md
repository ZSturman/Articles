# Articles

Source of truth for articles published to [zacharysturman.com](https://zacharysturman.com), [DEV.to](https://dev.to), [Hashnode](https://hashnode.com), and [Medium](https://medium.com).

## Repository Structure

```
drafts/<id>/       # Private Markdown, images, editorial state and history (Git-ignored)
archive/           # Declined drafts and old working versions (Git-ignored)
published/<slug>/  # Public index.md and selected assets (tracked)
article_drafts/    # Local five-phase editorial backend
publish/           # Manually approved cross-poster (GitHub Actions)
tests/             # Offline regression tests
docs/              # Setup, workflow and validation
```

Each article is a Markdown bundle. Public folder names are stable slugs. Private working drafts and generated media never enter GitHub automatically.

---

## Generate and review locally

Use **Content Manager → Generate → Article**. Select and inspect context and published voice references; propose, reorder and approve an outline; generate and approve each section; review transitions and overall pacing; propose, generate and place media. Every phase is saved locally. Final **Mark Ready** separately approves the current public payload and asset bytes.

LM Studio generates bounded sections/segments. The ComfyUI adapter reuses the existing local media pipeline without its Notion queue. Article storage and generation work offline with installed models and local evidence. Social posts retain Notion.

See [the local workflow guide](docs/LOCAL_ARTICLES.md) for configuration, backups, checkpoints, release preparation and limitations. Publication is currently paused; the migration never approves, pushes, deploys or publishes anything.

## Publishing Workflow

A lightweight Python tool that discovers articles from this repo and cross-posts them to DEV.to, Hashnode, and Medium. Your personal site is the canonical source — all syndicated copies point back to `https://zacharysturman.com/articles/<slug>`.

### How It Works

1. **Discovery** — Scans `published/` for public bundles containing `index.md`; legacy root articles remain readable during migration. Private drafts and archives are excluded.
2. **Frontmatter parsing** — Reads YAML frontmatter for metadata (title, tags, summary, etc.). Unknown keys are ignored. All fields are optional.
3. **Content transform** — Rewrites relative image paths to GitHub raw URLs, strips the leading H1 (platforms render their own), and adjusts tags per platform constraints.
4. **Canonical URL** — If `canonical_url` is in frontmatter, it's used as-is. Otherwise, it's auto-derived as `https://zacharysturman.com/articles/<slug>`.
5. **State tracking** — `.publish-state.json` records content hashes and platform IDs/URLs. This prevents duplicate posts and enables updates.
6. **Publish** — Creates or updates posts on each configured platform. If content hasn't changed since last publish, the article is skipped (use `--force` to override).

### Frontmatter (all optional)

```yaml
---
title: My Article Title        # Fallback: first H1 in body, then slug
summary: A short description   # Used as subtitle/description on platforms
tags:
  - python
  - systems
status: ready to post          # Required, but not sufficient (see Explicit approval)
publishAfter: 2026-06-21       # Optional scheduled publish date for automation
canonical_url: https://...     # Usually omit; must be on zacharysturman.com
cover_image: images/cover.jpg  # Relative path to cover image
series: My Series Name         # DEV.to series (ignored elsewhere)
---
```

`publishedAt` is written automatically after a successful publish when it is missing.

### Explicit approval

The publisher only creates, schedules, force-republishes, or updates a post when
`approvedFingerprint` matches the current publishable content (title, summary,
tags, cover, canonical URL, series, and body). That value is written by the local approval backend after you confirm **Mark Ready** in Content Manager; it also verifies referenced asset bytes for new approvals. Any
later edit blocks publication until the new version is approved. Scheduling
fields (`publishAfter`, `publishedAt`, `updatedAt`) do not affect approval. See
[docs/ARTICLE_DRAFTS.md](docs/ARTICLE_DRAFTS.md).
Any other frontmatter keys (e.g., `updatedAt`, project IDs) are silently ignored.

---

### Publishing is paused by default

The full process is in [docs/PUBLISHING.md](docs/PUBLISHING.md). Pushing `main` also updates the website.

Having API keys configured is not permission to publish. A real run also needs `PUBLISH_ENABLED=true`:
locally for that one command, and in GitHub as a repository variable. Without it the command exits
before contacting any platform. `--dry-run` and `--preview` always work.

Before any write, the publisher also refuses an article that links to a retired domain, links to an
unpublished article, contains a placeholder, or has a missing or unreachable image. Before creating a
DEV.to post it searches the account for one with the same canonical path or title.

Run the same checks yourself (read-only):

```bash
.venv/bin/python -m publish.preflight            # public bundles
.venv/bin/python -m publish.preflight --drafts   # also private drafts
.venv/bin/python -m publish.preflight --links    # also request every link
```

### Root image folders must stay

`<slug>/images/` folders at the repository root look like leftovers of the `published/<slug>/` move.
They are not: live DEV.to posts load images from those exact GitHub paths. Deleting one and pushing
breaks the images in that post. `publish/legacy-assets.json` lists every file in use and a test fails if
one goes missing. A folder can go only after its DEV.to post was updated to the `published/` paths and checked.

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Set API keys

Export the tokens for the platforms you want to publish to, or put them in a `.env` file at the repo root. You only need the ones you use.

```bash
# DEV.to — get your key at https://dev.to/settings/extensions
export DEVTO_API_KEY="your-devto-api-key"

# Hashnode — get your token at https://hashnode.com/settings/developer
export HASHNODE_TOKEN="your-hashnode-token"
# Supports a publication ObjectId, blog host/URL, or @username for the authenticated account
export HASHNODE_PUBLICATION_ID="@your-hashnode-publication"

# Medium (deprecated API — creates drafts only)
# Get a token at https://medium.com/me/settings/security
export MEDIUM_TOKEN="your-medium-token"
```

Example `.env`:

```dotenv
DEVTO_API_KEY=your-devto-api-key
HASHNODE_TOKEN=your-hashnode-token
HASHNODE_PUBLICATION_ID=@your-hashnode-publication
MEDIUM_TOKEN=your-medium-token
```

A platform is active only if its key is set. Missing keys simply skip that platform.

### 3. For GitHub Actions

Add these as [repository secrets](https://docs.github.com/en/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions) in your repo settings:

- `DEVTO_API_KEY`
- `HASHNODE_TOKEN`
- `HASHNODE_PUBLICATION_ID`
- `MEDIUM_TOKEN`

---

## Usage

### Publish one article

```bash
python -m publish designing-a-notion-linear-sync-engine-that-could-actually-be-trusted
```

### Publish all eligible articles

```bash
python -m publish --all
```

### Publish only scheduled due articles

```bash
python -m publish --all --due-only --limit 1
```

This only selects explicitly approved articles with `status: ready to post`, a `publishAfter` date of today or earlier, and no existing `.publish-state.json` platform entry or `publishedAt` value.

### Dry run (see what would happen)

```bash
python -m publish --all --dry-run
```

### Preview transformed markdown

```bash
python -m publish my-article --preview
```

### Target specific platforms

```bash
python -m publish my-article --platform devto,hashnode
```

### Force re-publish (even if unchanged)

```bash
python -m publish my-article --force
```

After the first successful publish to any platform, the tool writes `publishedAt: YYYY-MM-DD` back to the article frontmatter if that key was missing.

### Verbose logging

```bash
python -m publish --all -v
```

### Via GitHub Actions

The workflow is disabled in GitHub, and its job is skipped unless the repository variable `PUBLISH_ENABLED` is `true` (manual dry runs excepted). When enabled, it runs every day at 17:00 UTC and publishes at most one due article. You can also go to **Actions → Publish Articles → Run workflow** and fill in:
- **slug**: article folder name, or `all`
- **dry_run**: on by default; untick only to publish
- **platforms**: `devto`, `hashnode`, `medium`, or `all`
- **force**: check to re-publish unchanged articles
- **due_only**: check to publish only articles due by `publishAfter`
- **limit**: maximum number of articles to publish

Scheduled runs require at least one publishing platform secret to be configured:
- DEV.to: `DEVTO_API_KEY`
- Hashnode: `HASHNODE_TOKEN` and `HASHNODE_PUBLICATION_ID`
- Medium: `MEDIUM_TOKEN`

---

## Publish State

Publishing state is tracked in `.publish-state.json` at the repo root. This file is committed to git.

```json
{
  "my-article-slug": {
    "content_hash": "sha256-of-index-md",
    "devto": {
      "id": "123456",
      "url": "https://dev.to/zsturman/my-article-slug",
      "published_at": "2026-03-16T12:00:00+00:00"
    },
    "hashnode": {
      "id": "abc123",
      "url": "https://hashnode.com/post/my-article-slug",
      "published_at": "2026-03-16T12:00:00+00:00"
    }
  }
}
```

- **Content hash** is a SHA-256 of the full `index.md` file (including frontmatter). Any change to the file triggers an update on the next publish run.
- The state file is auto-committed by the GitHub Actions workflow after each publish.
- To re-publish an article from scratch, delete its entry from the state file.

---

## Image Handling

Relative image paths in `index.md` (like `![alt](images/photo.jpg)` or Notion-export-style paths) are rewritten to GitHub raw URLs:

```
https://raw.githubusercontent.com/ZSturman/Articles/main/<slug>/images/photo.jpg
```

**Requirement**: The repo must be **public** for images to resolve on publishing platforms. If the repo is private, host images externally and use absolute URLs in your markdown, or use a service like [imgur](https://imgur.com) / [Cloudinary](https://cloudinary.com).

---

## Platform Notes

| Feature | DEV.to | Hashnode | Medium |
|---|---|---|---|
| **API status** | Active | Paid plan only (edit in the browser) | ⚠️ Deprecated |
| **Create posts** | ✅ | ✅ | ✅ (draft only) |
| **Update posts** | ✅ | ✅ | ❌ |
| **Canonical URL field** | `canonical_url` | `originalArticleURL` | `canonicalUrl` |
| **Tag limits** | 4 tags, lowercase, alphanumeric | Resolved via API search | 5 tags, 25 chars |
| **Cover image** | `main_image` (URL) | `coverImageOptions` (URL) | Not supported via API |
| **Series** | ✅ | Ignored | Ignored |

### Medium limitations

- The Medium API is **officially deprecated** (archived March 2023). Existing tokens may still work.
- Posts are created as **drafts** by default. You'll need to manually publish them from your Medium dashboard.
- **No update support** — if you change an article after the initial publish, the tool will warn you but cannot push the update. Edit manually on medium.com.
- If Medium publishing fails, the other platforms are not affected.

### Hashnode tag resolution

Hashnode accepts tags as name/slug pairs. The tool slugifies your frontmatter tags locally and sends them directly, so publishing does not depend on a separate tag lookup request.

Hashnode also caps subtitles at 250 characters. If an article summary is longer than that, the Hashnode publisher truncates it before sending the post.

As of May 13, 2026, Hashnode GraphQL API access requires Hashnode Pro on the publication. If the API redirects to the Hashnode API access changelog or returns HTML instead of JSON, the publisher skips Hashnode and continues with the other configured platforms.

---

## Error Handling

- **Retries**: All platform clients retry on HTTP 429 (rate limited) and 5xx (server errors) with exponential backoff, up to 3 attempts.
- **Partial failure**: If one platform fails, the others still proceed. The exit code is non-zero if any errors occurred.
- **Rate limiting**: A 2-second delay is added between articles when publishing with `--all`.
- **Safe re-runs**: Thanks to content hashing in the state file, re-running the publish command is always safe — unchanged articles are skipped.
