# Manual approval and publishing

Saving, marking ready, releasing, `--preview` and `--dry-run` never contact a platform.
`test_preparing_an_article_never_contacts_a_site` checks this.

**Pushing `main` queues articles for the website.** The portfolio's daily job reads `published/` from this
repository's `main` on GitHub. That job is paused in the Publishing Coordinator, separately from `PUBLISH_ENABLED`.
Once it resumes, or if the article sync is run and pushed by hand, everything on `main` goes live and a new article
emails subscribers.

1. Edit the draft. To change a published article, use **Create working revision** first.
2. Read the exact text and images, then **Mark Ready**. Any later change cancels the approval.
3. **Release** copies the approved version into `published/<slug>/`. It stays on this Mac.
4. Run `python -m publish.preflight --links`. It also blocks personal email addresses (`PUBLIC_EMAILS` in
   `publish/config.py` lists approved ones), local paths and Notion page IDs. Release removes Notion IDs itself.
5. Commit and push `main`. The website picks it up on its next sync (paused for now). Images must be on GitHub before step 7.
6. Run `python -m publish <slug> --platform devto --dry-run`. An existing post must say **UPDATE**, never CREATE.
7. Run `PUBLISH_ENABLED=true python -m publish <slug> --platform devto`, one article at a time.
8. Check the live post, then commit `.publish-state.json`.

If a run fails, read the error and run the same command again: confirmed results are already saved, and a DEV.to post
that already exists is never created twice. Hashnode and Medium have no duplicate lookup, so check them by hand.
The GitHub workflow stays disabled until the owner enables it and sets the `PUBLISH_ENABLED` variable.

## Domain rules

The only site domain is `https://zacharysturman.com` (no hyphen). The hyphenated `zachary-sturman.com` lapsed, and
someone else registered it on October 27, 2026. It now serves unrelated spam. Never link to it, use it as a canonical
URL, or enter it as a custom domain or email address anywhere.

- A canonical URL is always `https://zacharysturman.com/articles/<slug>`, where `<slug>` is the folder name in `published/`.
- Leave `canonical_url` out of new articles; the publisher derives it. Do not override `CANONICAL_BASE_URL`.
- `RETIRED_DOMAINS` in `publish/config.py` blocks the old domain at preflight and in every publisher run. Never remove
  an entry. If a domain is ever given up, add it there first, then correct every live copy.
- The check cannot see text typed straight into a platform's editor, or platform settings (profile links, custom domain).
  After any manual edit, check the live page:

```sh
curl -sL <post-url> | grep -oE 'rel="canonical" href="[^"]+"|[^" ]*zachary-sturman[^" ]*' | sort -u
```

  Only a canonical URL on `zacharysturman.com` should appear.

## Correcting a Hashnode post

Hashnode's API needs a paid plan, so the publisher skips Hashnode. Edit in the browser:

1. Save a copy of the live post first, in the ignored `migration-backups/` folder.
2. Change only the lines that differ from `published/<slug>/index.md`. Keep the title, slug, tags and date.
3. Set the original article (canonical) URL in the post's settings, then update the post.
4. Run the live-page check above. Hashnode may serve a cached page for a few minutes.
