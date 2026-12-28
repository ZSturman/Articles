# Local article validation — October 12, 2026

## Automated validation

| Component | Result |
| --- | --- |
| Content Manager XCTest | 47 passed |
| Articles Python | 140 passed |
| Social Drafts Python | 22 passed |
| Social Post Automations Python | 112 passed |
| Media worker unit/mocked integration | 46 passed |
| Portfolio Python | 168 passed, 10 subtests passed |
| Portfolio Node | 41 passed |
| Portfolio browser | 37 passed, one existing skip |
| Hammerspoon content jobs | 25 checks passed |
| Portfolio TypeScript/static build | Passed |
| Portfolio lint | No errors; four existing unused-variable warnings |

All publication calls are faked in test suites. No production Notion integration test or publisher was invoked. Existing unrelated checkout changes were preserved; nothing was committed, pushed or deployed.

## Live checks and limits

A disposable local LM Studio run used the author's published Notion/Wolf articles as selected voice references and the author's actual offline-work statement as notes. It generated an outline with four subject-dependent narrative roles and four individually generated/audited sections. The final sample is at `archive/voice-calibration-2026-10-12/index.md` (archived December 28, 2026), with its frozen context, measured style references, phase state and warning history beside it. It remains an unapproved draft.

The live run exposed three issues that were corrected: empty first-section headings; duplicate voice/context material exceeding the input budget; and whole-file opening excerpts depriving later sections of distinct evidence. Attached files now expose bounded selectable passages. The pipeline safely removes unsupported/generic sentences and validates/audits the remainder. Some transition responses were still too long or structurally invalid after bounded retries. Those boundaries were left empty with explicit warnings so the author can enter a transition or retain a direct cut; the assembly proposal and saved sections were retained.

A real local ComfyUI run used the installed `flux2-klein-quality` profile at 512 × 512. Its manifest retained the accepted prompt ID and output hash. The generated illustration was attached as the sample's hero through the local editor, and the finished phase/media state was verified. No Notion job, media upload or publishing request occurred. ComfyUI was started with the existing worker's supported startup command.

Voice checks cover selected references, measured style instructions, copying/unsupported-personal-statement checks and independent model audits. **They cannot certify subjective voice or factual perfection.** Reading the sample still reveals wording the author may want to change; final author review remains mandatory. Long-target segmentation and failure/resume gates are covered with deterministic tests; a 20,000-word live run was not performed.

The rebuilt native Article Studio layout was visually inspected. Computer-use clicks on the saved-draft disclosure were unreliable and eventually hit a macOS capture error. Native drag/drop and a complete manual UI walk-through should be checked by the developer using `docs/LOCAL_ARTICLES.md`. No screenshot was fabricated.

## Migration preservation

Nine existing public article bundles moved to `published/`. Twenty-six Notion records were exported to local private drafts/archive with original page/Markdown response backups. No Notion pages were edited or deleted; the social article relations remain intact.

Four imported records contain pre-existing missing local image placeholders. Approval refuses those references. Supply real images or remove the placeholders during review. The private import report names them.

## Repeatable commands

From Articles: `.venv/bin/python -m pytest -q tests`.

From Content Manager: `xcodebuild -project ContentManager.xcodeproj -scheme ContentManager -derivedDataPath build/DerivedData test`.

From the media worker: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/unit tests/integration`.

From the portfolio: `.venv/bin/python -m pytest -q tests_python --ignore=tests_python/test_notion_integration.py`, `npm run test:unit`, `npm run typecheck`, `npm run test:e2e`, and `npx next build`.

Publication remains paused. Release preparation copies the public bundle only; GitHub/deployment/cross-posting are separate operations and were not exercised live.
