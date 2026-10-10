"""Article Drafts pipeline: evidence -> outline -> sections -> validation/audit -> unapproved Notion draft."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .generation import ARTICLE_TYPES, LENGTHS
from .notion import STATUS
from .validation import PERSPECTIVES, SENTENCE as SENTENCE_SPLIT, RemovableError, ValidationError, duplicate_of, remove_sentences, sentences, validate_article, validate_outline, validate_section
from .voice import STYLE_GUIDE, style_targets

CODE_SUFFIXES = {".py", ".swift", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".lua", ".rs", ".go", ".java", ".kt", ".rb", ".sh",
                 ".sql", ".css", ".scss", ".html", ".c", ".cc", ".cpp", ".h", ".hpp", ".m", ".cs", ".yml", ".yaml", ".toml"}
SECRET_FILE = re.compile(r"(?i)(^|/)(\.env|.*secret.*|.*credential.*|.*\.pem|.*\.key|id_rsa.*)$")
KIND_ORDER = {"commit": 0, "work_log": 1, "project_info": 2, "code_excerpt": 3, "conversation": 4, "author_note": 5, "image": 6}
TECHNICAL = {"commit", "work_log", "project_info", "conversation"}
# Same destinations as the existing articles; the publisher posts only to platforms with configured credentials.
DEFAULT_DESTINATIONS = ("DEV", "Hashnode", "Medium")


def parse_request(request: dict) -> dict:
    if not isinstance(request, dict) or request.get("type") != "article":
        raise ValueError("Request must be an article request")
    options = dict(request.get("article_options") or {})
    options.setdefault("article_type", "technical_explanation")
    options.setdefault("length", "medium")
    options.setdefault("perspective", "qualified_inference")
    if options["perspective"] not in PERSPECTIVES:
        raise ValueError(f"Unknown perspective: {options['perspective']}")
    if options["article_type"] not in ARTICLE_TYPES:
        raise ValueError(f"Unknown article type: {options['article_type']}")
    if options["length"] not in LENGTHS:
        raise ValueError(f"Unknown length: {options['length']}")
    for key in ("include_code", "include_images", "outline_first"):
        options[key] = bool(options.get(key))
    if not isinstance(request.get("sources", []), list):
        raise ValueError("sources must be a list")
    idea = request.get("idea")
    if idea is not None:
        if not isinstance(idea, dict) or not isinstance(idea.get("evidence_ids", []), list):
            raise ValueError("idea must be an object with an evidence_ids list")
        request = {**request, "idea": {"title": str(idea.get("title", ""))[:200], "angle": str(idea.get("angle", ""))[:600],
                                       "evidence_ids": [str(e) for e in idea.get("evidence_ids", [])][:40]}}
    return {**request, "article_options": options}


def code_excerpts(records: list[dict], redact: Callable[[str, int], str], limit: int = 4) -> list[dict]:
    """Short excerpts of files changed by evidenced commits, so code in the article is copied, never invented."""
    excerpts, seen = [], set()
    for record in records:
        if record.get("kind") != "commit" or not record.get("local_path"):
            continue
        root = Path(record["local_path"])
        for relative in record.get("changed_files", []):
            path = root / relative
            if len(excerpts) >= limit:
                return excerpts
            if relative in seen or path.suffix.lower() not in CODE_SUFFIXES or SECRET_FILE.search(relative):
                continue
            try:
                if not path.is_file() or path.stat().st_size > 200_000:
                    continue
                lines = path.read_text(encoding="utf-8", errors="strict").splitlines()[:60]
            except (OSError, UnicodeDecodeError):
                continue
            code = redact("\n".join(lines), 1800)
            if len(code.strip()) < 40:
                continue
            seen.add(relative)
            excerpts.append({"id": f"code:{len(excerpts) + 1}", "kind": "code_excerpt", "strength": "recorded",
                             "timestamp": record["timestamp"], "project": record.get("project", ""), "project_key": record.get("project_key", ""),
                             "project_ids": record.get("project_ids", []), "facts": f"Excerpt of {relative} ({record.get('repository', root.name)})",
                             "detail": code})
    return excerpts


def evidence_for_model(record: dict, alias: str | None = None) -> dict:
    """Records are shown to the model under short aliases (E1, NOTES, ...) so ids never leak into prose."""
    limit = 1800 if record["kind"] == "code_excerpt" else (2500 if record["kind"] == "author_note" else 600)
    return {"id": alias or record["id"], "kind": record["kind"], "strength": record.get("strength", ""), "project": record.get("project", ""),
            "facts": record.get("facts", "")[:limit], "detail": record.get("detail", "")[:limit if record["kind"] == "code_excerpt" else 400]}


def make_aliases(records: list[dict]) -> dict[str, str]:
    aliases, n = {}, 0
    for record in records:
        if record["kind"] == "author_note":
            aliases[record["id"]] = "NOTES"
        elif record["kind"] == "code_excerpt":
            aliases[record["id"]] = "CODE" + record["id"].split(":")[-1]
        else:
            n += 1
            aliases[record["id"]] = f"E{n}"
    return aliases


def generate(request: dict, services: Any, journal: Any, now: datetime, *, dry_run: bool = False,
             progress: Callable[[str], None] = lambda s: None) -> dict:
    from social_drafts.logic import digest, request_fingerprint, similarity
    from social_drafts.sources import redact

    request = parse_request(request)
    options = request["article_options"]
    config = services.config
    idea = request.get("idea") or {}
    fingerprint = request_fingerprint(request) if not idea else digest([request_fingerprint(request), idea])
    report: dict[str, Any] = {"status": "started", "request_id": request.get("id"), "request_fingerprint": fingerprint, "dry_run": dry_run,
                              "warnings": [], "options": options}
    previous = journal.recent(fingerprint, (now - timedelta(hours=24)).isoformat())
    if previous and not dry_run:
        return {**report, "status": "duplicate_request", "page_id": previous["page_id"], "title": previous["title"],
                "reason": "An identical request already created this draft in the last 24 hours."}
    for pending in journal.pending():
        page_id = services.find_created(pending["title"])
        if page_id is None and not dry_run:
            return {**report, "status": "unresolved_create",
                    "reason": f"A previous article create ({pending['title']!r}) has an uncertain result. Check Notion before generating again."}
        journal.resolve_pending(pending["request"], page_id)

    progress("Collecting selected evidence")
    records, source_report = services.collect(request, now)
    report.update(source_report)
    if options["include_code"]:
        excerpts = code_excerpts(records, redact)
        records.extend(excerpts)
        report.setdefault("source_counts", {})["code_excerpts"] = len(excerpts)
    images = [r for r in records if r["kind"] == "image"] if options["include_images"] else []
    factual = [r for r in records if r["kind"] in TECHNICAL]
    notes = [r for r in records if r["kind"] == "author_note"]
    chars = sum(len(r.get("facts", "")) + len(r.get("detail", "")) for r in factual) + sum(len(r["facts"]) for r in notes)
    if len(factual) < int(config["minimum_evidence_records"]) and not (factual and notes and chars >= 2 * int(config["minimum_evidence_characters"])) \
            or chars < int(config["minimum_evidence_characters"]):
        return {**report, "status": "insufficient_evidence",
                "reason": f"Only {len(factual)} technical evidence record(s) ({chars} characters) were found for the selected sources. "
                          "An article needs more grounded material: add sources, widen the project, or add detailed notes."}
    factual.sort(key=lambda r: r["timestamp"], reverse=True)
    factual.sort(key=lambda r: KIND_ORDER.get(r["kind"], 9))
    # A suggested idea's records come first so the multi-week thread it was built on is in the evidence.
    cited_by_idea = set(idea.get("evidence_ids", []))
    factual.sort(key=lambda r: r["id"] not in cited_by_idea)
    chosen = factual[: int(config["max_evidence_records"])] + notes
    if options["include_code"]:
        chosen += [r for r in records if r["kind"] == "code_excerpt"]
    aliases = make_aliases(chosen)
    evidence = {aliases[r["id"]]: r for r in chosen}  # keyed by the alias the model sees
    image_ids = {r["id"].split(":")[1] for r in images}
    report["evidence_ids"] = {a: r["id"] for a, r in evidence.items()}
    report["attempts"] = []

    use_style = "published_content" in request.get("sources", [])
    profile, examples = services.style(" ".join(r["facts"] for r in chosen)) if use_style else ({}, [])
    style_text = STYLE_GUIDE + ("\n" + style_targets(profile) if profile else "")
    if not notes:
        style_text += ("\n- The author gave no notes for this article: take the voice (rhythm, plain wording, short paragraphs) from the "
                       "examples, never their statements of motive or feeling.")
    length = LENGTHS[options["length"]]
    base_context = {"article_type": ARTICLE_TYPES[options["article_type"]], "length_words": length["words"],
                    "author_direction": (request.get("tone") or "").strip() or None,
                    "perspective": options["perspective"], "author_notes_available": bool(notes),
                    "requested_angle": idea.get("angle") or None, "working_title": idea.get("title") or None,
                    "project": (request.get("project") or {}).get("title") or "All Projects"}

    alias_of = {record_id: alias for alias, record_id in report["evidence_ids"].items()}
    if request.get("outline"):
        # Outlines returned to the person carry real record ids; map them back to this run's aliases.
        outline = request["outline"]
        for section in outline.get("sections", []):
            ids = [alias_of.get(e, e) for e in section.get("evidence_ids", [])]
            section["evidence_ids"] = [e for e in ids if e in evidence] or list(evidence)
        outline = validate_outline({**outline, "insufficient_evidence": False}, set(evidence), {f"image:{i}" for i in image_ids},
                                   (1, max(len(outline.get("sections", [])), 1)))
    else:
        progress("Planning the outline with LM Studio")
        context = {**base_context, "evidence": [evidence_for_model(r, a) for a, r in evidence.items()],
                   "images": [{"id": r["id"], "file": r["facts"]} for r in images],
                   "style_examples": examples[:1]}
        outline, problem = None, None
        for attempt in range(3):
            try:
                raw = services.model.outline({**context, "previous_attempt_problem": problem}, length["sections"])
                outline = validate_outline(raw, set(evidence), {r["id"] for r in images}, length["sections"])
                break
            except ValidationError as exc:
                if str(exc).startswith("insufficient_evidence"):
                    return {**report, "status": "insufficient_evidence", "reason": str(exc).split(": ", 1)[1]}
                problem = str(exc)
                report["warnings"].append(f"Retried outline: {problem}")
                report["attempts"].append({"section": "outline", "problem": problem, "output": locals().get("raw")})
        if outline is None:
            return {**report, "status": "invalid_outline", "reason": f"The model's outline was not usable: {problem}"}
    report["outline"] = outline
    if options["outline_first"] and not request.get("outline"):
        portable = {**outline, "sections": [{**sec, "evidence_ids": [report["evidence_ids"].get(e, e) for e in sec["evidence_ids"]]}
                                            for sec in outline["sections"]]}
        return {**report, "status": "outline_ready", "outline": portable}

    sections_md: list[str] = []
    # Style examples teach voice; their sentences must never be copied into the draft.
    avoid = set().union(*(sentences(e.get("excerpt", ""), 6) for e in examples)) if examples else set()
    per_section = max(150, (sum(length["words"]) // 2) // max(1, len(outline["sections"])))
    headings = [s["heading"] for s in outline["sections"]]
    for index, section in enumerate(outline["sections"]):
        progress(f"Writing section {index + 1} of {len(outline['sections'])}: {section['heading']}")
        cited = {i: evidence[i] for i in section["evidence_ids"] if i in evidence}
        cited.update({a: r for a, r in evidence.items() if r["kind"] in ("author_note", "code_excerpt")})
        if index == 0:
            # The introduction says what the project is and where the work started: give it the project's own description
            # and the records a suggested idea was built on, whatever the outline cited.
            cited.update({a: r for a, r in evidence.items() if r["kind"] == "project_info" or r["id"] in cited_by_idea})
        context = {**base_context, "title": outline["title"], "outline": headings, "is_introduction": index == 0,
                   "heading": section["heading"], "purpose": section["purpose"], "is_last_section": index == len(headings) - 1,
                   "evidence": [evidence_for_model(r, a) for a, r in cited.items()],
                   "images": [{"id": r["id"].split(":")[1], "file": r["facts"]} for r in images],
                   "style_example": examples[index % len(examples)] if examples else None,
                   # What earlier sections already said, so this one does not restate it.
                   "already_written": " ".join(" ".join(sections_md).split()[-150:]) or None}
        markdown, feedback = None, None

        def check(result: dict) -> tuple[str, list[str], list[str]]:
            """Every deterministic check, then the independent audit. Returns (markdown, warnings, interpretations)."""
            notes_for_section: list[str] = []
            interpretations: list[str] = []
            candidate = validate_section(result, index=index, heading=section["heading"], evidence=cited,
                                         include_code=options["include_code"], image_ids=image_ids, warnings=notes_for_section,
                                         avoid_sentences=avoid, earlier=" ".join(sections_md), perspective=options["perspective"],
                                         inferences=interpretations)
            progress(f"Auditing section {index + 1}")
            audit = services.model.audit({"section": candidate, "qualified_interpretations": interpretations,
                                          "evidence": [evidence_for_model(r, a) for a, r in cited.items()]})
            if not (audit.get("supported") and audit.get("specific")):
                flagged = [u.strip() for u in audit.get("unsupported") or [] if u.strip() and u.strip() in candidate]
                message = f"Section {index + 1} failed the factual audit: " + "; ".join(audit.get("unsupported") or [audit.get("reason", "")])[:400]
                # Sentences the auditor names can be removed; a section that is generic, or mostly unsupported, cannot be saved.
                total = len(SENTENCE_SPLIT.findall(candidate))
                if audit.get("specific") and flagged and len(flagged) * 10 <= total * 4:
                    raise RemovableError(message, flagged)
                raise ValidationError(message)
            return candidate, notes_for_section, interpretations

        def repair(result: dict, error: RemovableError) -> tuple[str, list[str], list[str], list[str]]:
            """Last attempt: delete only the offending sentences and check again, a few rounds at most."""
            removed: list[str] = []
            for _ in range(4):
                removed += error.sentences
                result = {**result, "markdown": remove_sentences(result.get("markdown", ""), error.sentences)}
                try:
                    candidate, notes_for_section, interpretations = check(result)
                    return candidate, notes_for_section, interpretations, removed
                except RemovableError as again:
                    error = again
            raise ValidationError(str(error))

        for attempt in range(3):
            result = None
            try:
                result = services.model.section({**context, "previous_attempt_problem": feedback}, words=per_section, style=style_text,
                                                include_code=options["include_code"], include_images=options["include_images"])
                markdown, notes_for_section, interpretations = check(result)
            except RemovableError as exc:
                feedback = str(exc)
                report["attempts"].append({"section": index + 1, "problem": feedback, "output": result})
                if attempt < 2:
                    report["warnings"].append(f"Retried section {index + 1}: {feedback}")
                    continue
                try:
                    markdown, notes_for_section, interpretations, removed = repair(result, exc)
                except ValidationError as again:
                    feedback = str(again)
                    report["warnings"].append(f"Section {index + 1} still failed after removing the sentences at fault: {feedback}")
                    continue
                report["warnings"].append(f"Section {index + 1}: removed {len(removed)} sentence(s) that failed validation or the audit: "
                                          + " | ".join(t[:100] for t in removed))
            except ValidationError as exc:
                feedback = str(exc)
                report["warnings"].append(f"Retried section {index + 1}: {feedback}")
                report["attempts"].append({"section": index + 1, "problem": feedback, "output": result})
                continue
            report["warnings"].extend(notes_for_section)
            report.setdefault("interpretations", []).extend(interpretations)
            break
        if markdown is None:
            if index == 0:
                return {**report, "status": "unsupported_claims",
                        "reason": f"The introduction could not be written from the evidence without unsupported claims: {feedback}"}
            # Leave out a section that cannot be grounded; never keep its unverified text.
            report["warnings"].append(f"Left out section {index + 1} ({section['heading']}): {feedback}")
            report.setdefault("dropped_sections", []).append(section["heading"])
            continue
        sections_md.append(markdown)
        avoid |= sentences(markdown)

    if len(sections_md) < 3:
        return {**report, "status": "unsupported_claims",
                "reason": f"Only {len(sections_md)} section(s) could be grounded in the evidence; that is not enough for an article. "
                          + "; ".join(report.get("dropped_sections", []))}
    body = "\n\n".join(sections_md).strip() + "\n"
    try:
        report["warnings"].extend(validate_article(body, length["words"]))
    except ValidationError as exc:
        return {**report, "status": "invalid_article", "reason": str(exc)}
    progress("Checking for duplicate articles")
    duplicate = duplicate_of(outline["title"], outline["summary"], body, services.existing_articles(), float(config["dedup_similarity"]), similarity)
    if duplicate:
        return {**report, "status": "duplicate", "reason": f"The draft is too similar to the existing article {duplicate!r}; nothing was created."}
    report.update({"title": outline["title"], "summary": outline["summary"], "tags": outline["tags"], "body": body,
                   "context_questions": context_questions(request, notes, report.get("interpretations", []))})
    if dry_run:
        return {**report, "status": "dry_run"}

    progress("Saving the unapproved draft to Notion")
    created_at = datetime.now(timezone.utc).isoformat()
    journal.reserve(fingerprint, outline["title"], created_at)
    project_ids = [(request.get("project") or {}).get("id")] if (request.get("project") or {}).get("id") else []
    page = services.create_draft(title=outline["title"], summary=outline["summary"], tags=outline["tags"], project_ids=project_ids, body=body)
    journal.created(fingerprint, page["id"])
    used_images = sorted(set(re.findall(r"\[\[image:(\d+)\]\]", body)))
    cover = outline.get("cover_image_id", "")
    if used_images or cover:
        progress("Uploading images")
        by_number = {r["id"].split(":")[1]: r for r in images}
        report["warnings"].extend(services.attach_images(page["id"], {n: by_number[n] for n in used_images if n in by_number},
                                                         by_number.get(cover.split(":")[-1]) if cover else None))
    services.verify_draft(page["id"])
    journal.record(fingerprint, created_at, "completed", page["id"], outline["title"])
    return {**report, "status": "completed", "page_id": page["id"], "url": page.get("url", ""), "body": None}


def context_questions(request: dict, notes: list[dict], interpretations: list[str]) -> list[str]:
    """Where the author's own words would strengthen the draft. Shown to the reviewer; never written into the article."""
    project = (request.get("project") or {}).get("title") or "this project"
    questions = [] if notes else [f"Why did you start {project}? The introduction currently opens from the project records only."]
    questions += [f"Is this interpretation right, and how would you put it? \u201c{s}\u201d" for s in interpretations[:3]]
    return questions


def draft_properties(db, *, title: str, summary: str, tags: list[str], project_ids: list[str]) -> dict:
    """Generated drafts are always unapproved: status draft, no fingerprint, posted false."""
    props = db.props(title=title, summary=summary, tags=tags, projects=project_ids, status=STATUS["draft"], posted=False,
                     approval="", sync="Not Synced", publishing="Not Published", platform=list(DEFAULT_DESTINATIONS))
    return props
