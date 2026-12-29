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
