"""Five persisted editorial phases. Every generated proposal requires human approval."""
from __future__ import annotations
import copy
import math
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from .generation import ARTICLE_TYPES, LENGTHS, EVIDENCE_RULES, obj, STR, LIST_STR
from .local import LocalStore, digest
from .local_services import LocalServices
from .pipeline import make_aliases, evidence_for_model
from .validation import ValidationError, RemovableError, remove_sentences, validate_outline, validate_section, sentences
from .voice import STYLE_GUIDE, style_targets

STRUCTURE_SCHEMA = obj({"observations": LIST_STR, "suggested_order": LIST_STR, "length_advice": STR, "voice_advice": STR})
TRANSITION_SCHEMA = obj({"markdown": STR})
MEDIA_SCHEMA = obj({"proposals": {"type": "array", "items": obj({"position": STR, "kind": STR, "purpose": STR, "prompt": STR, "alt": STR})}})


def compose(state):
    if "manual_body" in state:
        return state["manual_body"]
    parts = []
    for index, row in enumerate(state.get("outline", [])):
        section = state.get("sections", {}).get(row["id"], {})
        body = section.get("markdown", "").strip()
        if not body:
            continue
        body = re.sub(r"^## [^\n]*\n+", "", body).strip()
        if index:
            body = "## " + row["heading"] + "\n\n" + body
        parts.append(body)
        for media in state.get("media", []):
            if media.get("placed") and media.get("position") == row["id"] and media.get("kind") != "hero":
                parts.append(f"![{media.get('alt', '').replace(']', '')}]({media['asset']})")
        transition = state.get("transitions", {}).get(row["id"], {})
        if transition.get("markdown"):
            parts.append(transition["markdown"].strip())
    return "\n\n".join(parts)


def outline_context(state):
    selected = set(state["selected_context"])
    records = [r for r in state["context"] if r["id"] in selected and r["kind"] != "image"]
    aliases = make_aliases(records)
    evidence = {aliases[r["id"]]: r for r in records}
    options = state["request"].get("article_options") or {}
    voice = [v for v in state.get("voice", []) if v["slug"] in state.get("selected_voice", [])][:3]
    return records, aliases, evidence, {"article_type": ARTICLE_TYPES.get(options.get("article_type"), options.get("article_type", "technical_explanation")),
            "author_direction": state["request"].get("tone", ""), "author_notes_available": any(r["kind"] == "author_note" for r in records),
            "perspective": options.get("perspective", "qualified_inference"),
            "requested_angle": (state["request"].get("idea") or {}).get("angle", ""),
            "working_title": (state["request"].get("idea") or {}).get("title", ""),
            "evidence": [{**evidence_for_model(r, aliases[r["id"]]), "facts": r.get("facts", "")[:320], "detail": r.get("detail", "")[:160]} for r in records], "images": [],
            "style_examples": [{"title": v["title"], "excerpt": v["excerpt"][:900]} for v in voice],
            "length_words": options.get("target_words") or sum(LENGTHS.get(options.get("length", "medium"), LENGTHS["medium"])["words"]) // 2}


def retry(stage, operation, progress):
    errors = []
    for attempt in range(3):
        progress(f"{stage} · attempt {attempt + 1}/3")
        try:
            return operation(errors[-1] if errors else "")
        except (ValidationError, ValueError, TimeoutError) as exc:
            errors.append(str(exc))
    raise ValidationError(f"{stage} failed after three attempts: {errors[-1]}. The last saved checkpoint is intact.")


class Editor:
    def __init__(self, config, services=None, progress=lambda _: None):
        from .shared import use_social_drafts
        use_social_drafts(config)
        self.config = config
        self.store = LocalStore(config)
        self.services = services
        self.progress = progress

    def service(self, model=True):
        if self.services is None:
            self.services = LocalServices(self.config, with_model=model)
        return self.services

    def run(self, request):
        action = request.get("action", "prepare")
        # Readers take coherent file snapshots and never compete with a long model job's writer lease.
        if action == "list":
            return self.store.list()
        if action == "get":
            return {"status": "ok", "article": self.store.get(request.get("article_id", ""))}
        if action == "projects":
            return {"status": "ok", "projects": self.service(False).projects()}
        with self.store.lock():
            if action == "list":
                return self.store.list()
            if action == "projects":
                return {"status": "ok", "projects": self.service(False).projects()}
            if action == "prepare":
                records, report = self.service(False).collect(request, datetime.now(timezone.utc))
                article = self.store.create(request, records, report, self.service(False).voice_catalog())
                return {"status": "completed", "article": article, "page_id": article["id"], "title": article["title"]}
            article = self.store.get(request.get("article_id", ""))
            if request.get("revision") and request["revision"] != article["revision"]:
                raise ValueError("Article changed after loading; refresh before continuing")
            if action == "revise":
                return {"status": "ok", "article": self.store.revise(article)}
            if action == "get":
                return {"status": "ok", "article": article}
            if action == "approve":
                return self.store.approve(article, request.get("review_digest", ""))
            if action == "revoke":
                return {"status": "ok", "article": self.store.save(article)}
            if action in ("archive", "restore"):
                return {"status": "ok", "article": self.store.archive(article, action == "restore")}
            if action == "release":
                return {"status": "ok", "release": self.store.release(article)}
            if action == "save_article":
                state = copy.deepcopy(article["workspace"])
                if request.get("markdown", article["markdown"]) != article["markdown"]:
                    state["manual_body"] = request["markdown"]
                # A final manual edit is a reviewed working version, requiring publication approval again.
                return {"status": "ok", "article": self.store.save(article, body=request.get("markdown", article["markdown"]), state=state,
                    metadata={k: request[k] for k in ("title", "summary", "tags", "publishAfter", "platform", "cover_image", "slug") if k in request},
                    revoke=any(k in request for k in ("title", "summary", "tags", "markdown", "platform", "cover_image", "slug")))}
            if "manual_body" in article["workspace"]:
                raise ValueError("The full article has manual edits. Continue in final Review; phase generation would replace those edits.")
            if article["workspace"].get("external_edit"):
                raise ValueError("Markdown was edited externally. Review/save the full article before resuming phase generation.")
            state = copy.deepcopy(article["workspace"])
            meta = {}
            if action == "context":
                if state["phase"] != 1:
                    raise ValueError("Context is locked after outline generation. Create a new draft to use different evidence.")
                known = {r["id"] for r in state["context"]}
                state["selected_context"] = [i for i in request.get("selected_context", []) if i in known]
                state["selected_voice"] = [i for i in request.get("selected_voice", []) if i in {v["slug"] for v in state["voice"]}]
                if "notes" in request:
                    from social_drafts.sources import author_note_record, Project
                    state["context"] = [r for r in state["context"] if r["kind"] != "author_note"]
                    note = author_note_record(request["notes"], datetime.now(timezone.utc), Project.from_request(state["request"].get("project")))
                    if note:
                        state["context"].append(note)
                        if note["id"] not in state["selected_context"]:
                            state["selected_context"].append(note["id"])
                    state["request"]["notes"] = request["notes"]
                if "tone" in request:
                    state["request"]["tone"] = request["tone"]
                if "target_words" in request:
                    state["request"].setdefault("article_options", {})["target_words"] = max(300, min(20000, int(request["target_words"])))
            elif action in ("outline", "regenerate_outline"):
                if state["phase"] > 2:
                    raise ValueError("Reopen the outline first; approved later phases must be invalidated explicitly")
                records, aliases, evidence, context = outline_context(state)
                if not evidence:
                    raise ValueError("Select factual context or author notes before generating an outline")
                options = state["request"].get("article_options") or {}
                count = max(3, min(24, math.ceil(context["length_words"] / 450)))
                section_range = (max(2, count - 1), count + 1)
                selected = set(request.get("section_ids", []))
                if selected - {row["id"] for row in state["outline"]}:
                    raise ValueError("Unknown section selected for regeneration")
                if selected:
                    section_range = (len(selected), len(selected))
                context.update(existing_outline=state["outline"], revise_section_ids=list(selected), revision_direction=request.get("tips", ""))
                def propose(problem):
                    raw = self.service().model.outline({**context, "previous_attempt_problem": problem}, section_range)
                    clean = validate_outline(raw, set(evidence), set(), section_range)
                    if selected and len(clean["sections"]) != len(selected):
                        raise ValidationError("Return exactly one proposal per selected section")
                    for row in clean["sections"]:
                        row["id"] = uuid.uuid4().hex[:12]
                        row["evidence_ids"] = [next(r["id"] for r in records if aliases[r["id"]] == i) for i in row["evidence_ids"]]
                        row["role"] = row.get("role") or row.get("purpose", "")
                    return clean
                clean = retry("Proposing outline", propose, self.progress)
                if selected:
                    replacement = iter(clean["sections"])
                    state["outline"] = [next(replacement) if row["id"] in selected else row for row in state["outline"]]
                else:
                    state["outline"] = clean["sections"]
                    meta.update(title=clean["title"], summary=clean["summary"], tags=clean["tags"], slug=slugify_title(clean["title"]), canonical_url="https://zacharysturman.com/articles/" + slugify_title(clean["title"]))
                state.update(phase=2, outline_approved=False, sections={}, transitions={}, overall_approved=False, complete=False)
            elif action in ("save_outline", "approve_outline"):
                rows = request.get("outline", state["outline"])
                if not 2 <= len(rows) <= 30 or any(not r.get("heading", "").strip() or not r.get("purpose", "").strip() for r in rows):
                    raise ValueError("Outline needs 2–30 sections with headings and purposes")
                if len({r["id"] for r in rows}) != len(rows):
                    raise ValueError("Outline section IDs must be unique")
                known = set(state["selected_context"])
                if any(set(r.get("evidence_ids", [])) - known for r in rows):
                    raise ValueError("Outline cites context that was not selected")
                changed = rows != state["outline"]
                old = {r["id"]: r for r in state["outline"]}
                for i, row in enumerate(rows):
                    if old.get(row["id"]) != row or (state["outline"] and (i >= len(state["outline"]) or state["outline"][i]["id"] != row["id"])):
                        if row["id"] in state["sections"]:
                            state["sections"][row["id"]]["approved"] = False
                state["outline"] = rows
                state.update(phase=3 if action == "approve_outline" else 2, outline_approved=action == "approve_outline", complete=False)
                if changed:
                    state.update(transitions={}, overall_approved=False, media=[])
                meta.update({k: request[k] for k in ("title", "summary", "tags") if k in request})
            elif action in ("section", "save_section", "approve_section"):
                if not state.get("outline_approved"):
                    raise ValueError("Approve the outline before writing sections")
                section_id = request.get("section_id")
                row = next((r for r in state["outline"] if r["id"] == section_id), None)
                if not row:
                    raise ValueError("Unknown section")
                index = state["outline"].index(row)
                if action == "section":
                    if any(not state["sections"].get(r["id"], {}).get("approved") for r in state["outline"][:index]):
                        raise ValueError("Approve earlier sections before generating this section")
                    self.generate_section(state, row, index, request.get("tips", ""), Path(article["directory"]))
                else:
                    previous = state["sections"].get(section_id, {})
                    body = request.get("markdown", previous.get("markdown", "")).strip()
                    if not body:
                        raise ValueError("A section cannot be approved empty")
                    state["sections"][section_id] = {**previous, "markdown": body, "approved": action == "approve_section", "hash": digest(body)}
                # Existing later sections are retained but their context/ordering must be reviewed again.
                for later in state["outline"][index + 1:]:
                    if later["id"] in state["sections"]:
                        state["sections"][later["id"]]["approved"] = False
                state.update(phase=3, transitions={}, overall_approved=False, media=[], complete=False)
                if all(state["sections"].get(r["id"], {}).get("approved") for r in state["outline"]):
                    state["phase"] = 4
            elif action in ("assembly", "save_assembly", "approve_assembly"):
                if not all(state["sections"].get(r["id"], {}).get("approved") for r in state["outline"]) or not state["outline"]:
                    raise ValueError("Approve every section before the whole-article pass")
                if action == "assembly":
                    self.assembly(state)
                else:
                    state["transitions"] = request.get("transitions", state["transitions"])
                    if set(state["transitions"]) - {r["id"] for r in state["outline"][:-1]}:
                        raise ValueError("Transition refers to a missing section")
                    state.update(overall_approved=action == "approve_assembly", phase=5 if action == "approve_assembly" else 4)
                state.update(complete=False, media=[])
            elif action in ("media_proposals", "save_media", "generate_media", "place_media", "finish_media"):
                if not state.get("overall_approved"):
                    raise ValueError("Approve the assembled article before media")
                self.media(state, article, request, action)
                if action == "finish_media":
                    state.update(phase=5, complete=True)
            elif action in ("reopen_sections", "reopen_assembly"):
                if not state["outline"]:
                    raise ValueError("Imported articles are edited in final Review")
                state.update(phase=3 if action == "reopen_sections" else 4, overall_approved=False, media=[], complete=False)
            elif action == "reopen_outline":
                state.update(phase=2, outline_approved=False, overall_approved=False, transitions={}, media=[], complete=False)
                for section in state["sections"].values():
                    section["approved"] = False
            else:
                raise ValueError(f"Unknown article action: {action}")
            state["title"] = meta.get("title", article["title"])
            body = compose(state)
            if state.get("imported") and not state["outline"]:
                body = article["markdown"]
            if not state.get("imported"):
                meta["cover_image"] = ""
            for media in state["media"]:
                if media.get("placed") and media.get("kind") == "hero":
                    meta["cover_image"] = media["asset"]
            result = self.store.save(article, body=body, state=state, metadata=meta)
            return {"status": "completed", "article": result, "page_id": result["id"], "title": result["title"], "warnings": state["warnings"]}

    def generate_section(self, state, row, index, tips, folder):
        records, aliases, all_evidence, base = outline_context(state)
        relevant = [r for r in records if r["id"] in row["evidence_ids"] or r["kind"] in ("author_note", "code_excerpt")]
        relevant = relevant[:8]
        evidence = {aliases[r["id"]]: r for r in relevant}
        if not evidence:
            raise ValueError("This section has no selected context")
        options = state["request"].get("article_options") or {}
        target = max(100, int(row.get("target_words") or base["length_words"] // len(state["outline"])))
        chunk_words = int(self.config.get("editor_chunk_words", 350))
        chunks = min(20, max(1, math.ceil(target / chunk_words)))
        earlier = "\n\n".join(state["sections"].get(r["id"], {}).get("markdown", "") for r in state["outline"][:index])
        generated = []
        cache_key = digest([row, target, tips, relevant, base, earlier])
        cache = folder / ".generation" / (row["id"] + "-" + cache_key[:16])
        cache.mkdir(parents=True, exist_ok=True)
        voice = base["style_examples"]
        avoid = set().union(*(sentences(v["excerpt"], 6) for v in voice)) if voice else set()
        selected_profiles = [v["profile"] for v in state.get("voice", []) if v["slug"] in state.get("selected_voice", []) and v.get("profile")]
        profile = {key: sum(p[key] for p in selected_profiles) / len(selected_profiles) for key in selected_profiles[0]} if selected_profiles else {}
        profile["articles"] = len(selected_profiles)
        measured_style = STYLE_GUIDE + "\n" + style_targets(profile)
        for part in range(chunks):
            part_path = cache / f"part-{part}.json"
            if part_path.exists():
                import json
                saved = json.loads(part_path.read_text())
                if saved.get("hash") == digest(saved.get("markdown", "")):
                    generated.append(saved["markdown"])
                    self.progress(f"Restored checked segment {part + 1}/{chunks}")
                    continue
            context = {**{k: v for k, v in base.items() if k != "style_examples"}, "title": state.get("title", ""), "outline": [r["heading"] for r in state["outline"]], "heading": row["heading"], "purpose": row["purpose"], "narrative_role": row.get("role", ""),
                       "is_introduction": index == 0 or part > 0, "is_last_section": index == len(state["outline"]) - 1 and part == chunks - 1,
                       "evidence": [evidence_for_model(r, aliases[r["id"]]) for r in relevant], "style_example": voice[part % len(voice)] if voice else None,
                       "revision_direction": tips, "chunk": part + 1, "chunks": chunks,
                       "already_written": (earlier + "\n\n" + "\n\n".join(generated))[-1800:],
                       "chunk_instruction": "Continue this same section without a heading or restating it" if part else "Open this section"}
            def write(problem):
                raw = self.service().model.section({**context, "previous_attempt_problem": problem}, words=min(chunk_words, math.ceil(target / chunks)), style=measured_style,
                                                   include_code=bool(options.get("include_code")), include_images=False)
                interpretations = []
                def check(candidate):
                    return validate_section(candidate, index=0 if index == 0 or part else index, heading=row["heading"], evidence=evidence,
                        include_code=bool(options.get("include_code")), image_ids=set(), warnings=state["warnings"], avoid_sentences=avoid,
                        earlier=context["already_written"], perspective=base["perspective"], inferences=interpretations)
                try:
                    md = check(raw)
                except RemovableError as exc:
                    # Reuse the proven pipeline's safe repair: deleting whole unsupported sentences never adds a claim.
                    repaired = remove_sentences(raw.get("markdown", ""), exc.sentences)
                    md = check({**raw, "markdown": repaired})
                    state["warnings"].append("Removed unsupported/generic sentences: " + str(exc))
                audit = self.service().model.audit({"section": md, "evidence": context["evidence"], "qualified_interpretations": interpretations})
                if not audit.get("supported") or not audit.get("specific"):
                    raise ValidationError("Evidence audit refused this section: " + str(audit.get("unsupported") or audit.get("reason")))
                return md
            generated.append(retry(f"Writing {row['heading']} · part {part + 1}/{chunks}", write, self.progress))
            import json
            from .local import atomic
            atomic(part_path, json.dumps({"markdown": generated[-1], "hash": digest(generated[-1])}))
        body = "\n\n".join(generated)
        state["sections"][row["id"]] = {"markdown": body, "approved": False, "hash": digest(body), "target_words": target,
                                              "actual_words": len(body.split()), "chunks": chunks}

    def assembly(self, state):
        _, _, _, base = outline_context(state)
        # Global pass sees a bounded synopsis of EVERY section. Boundary passes see full ends only.
        excerpt_chars = max(80, min(400, 4200 // len(state["outline"])))
        summaries = [{"id": r["id"], "heading": r["heading"], "purpose": r["purpose"][:320], "words": len(state["sections"][r["id"]]["markdown"].split()),
                      "opening": state["sections"][r["id"]]["markdown"][:excerpt_chars], "ending": state["sections"][r["id"]]["markdown"][-excerpt_chars:]} for r in state["outline"]]
        system = "Review this article's beginning, middle, ending, ordering, pacing, length and voice. " + STYLE_GUIDE + "\nReturn suggestions only. Do not rewrite approved sections or invent facts. suggested_order contains supplied IDs exactly once."
        raw = retry("Reviewing the overall article", lambda problem: self.service().model.call(system, {"sections": summaries, "target_words": base["length_words"],
            "direction": base["author_direction"], "style_examples": base["style_examples"][:1], "previous_attempt_problem": problem}, STRUCTURE_SCHEMA, "article_assembly", 800, 0.2), self.progress)
        order = raw.get("suggested_order", [])
        ids = [r["id"] for r in state["outline"]]
        if sorted(order) != sorted(ids):
            raw["suggested_order"] = ids
            state["warnings"].append("Model returned an invalid section order; the approved order was retained")
        state["assembly"] = raw
        for left, right in zip(state["outline"], state["outline"][1:]):
            def propose(problem):
                raw = self.service().model.call("Write at most two short transition sentences linking the supplied adjacent sections. " + STYLE_GUIDE +
                    "\nUse only ideas already present. Never add experiences or factual claims. Return empty markdown if no transition improves the article.",
                    {"left_end": state["sections"][left["id"]]["markdown"][-1100:], "right_start": state["sections"][right["id"]]["markdown"][:1100],
                     "previous_attempt_problem": problem}, TRANSITION_SCHEMA, "article_transition", 700, 0.2)
                text = raw.get("markdown", "").strip()
                if len(text.split()) > 90 or "#" in text or "![" in text:
                    raise ValidationError("Transition was too long or included structure/media")
                if text:
                    audit = self.service().model.audit({"section": text, "evidence": [{"id": "LEFT", "facts": state["sections"][left["id"]]["markdown"][-1100:]},
                        {"id": "RIGHT", "facts": state["sections"][right["id"]]["markdown"][:1100]}], "qualified_interpretations": []})
                    if not audit.get("supported"):
                        raise ValidationError("Transition added unsupported claims")
                return {"markdown": text, "approved": False, "next_id": right["id"]}
            try:
                state["transitions"][left["id"]] = retry("Proposing a transition", propose, self.progress)
            except ValidationError as exc:
                state["transitions"][left["id"]] = {"markdown": "", "approved": False, "next_id": right["id"], "error": str(exc)}
                state["warnings"].append(f"Transition after {left['heading']} needs manual input or a direct cut: {exc}")
        state["phase"] = 4

    def media(self, state, article, request, action):
        if action == "media_proposals":
            summaries = [{"id": r["id"], "heading": r["heading"], "purpose": r["purpose"],
                          "excerpt": state["sections"][r["id"]]["markdown"][:500]} for r in state["outline"]]
            raw = retry("Proposing media placements", lambda problem: self.service().model.call(
                "Suggest a hero image and up to four useful inline media placements for this article. position is a supplied section ID or hero. "
                "kind is hero, illustration, screenshot or diagram. Screenshots require real supplied files; never propose fabricating a product screenshot. "
                "Write a concrete ComfyUI illustration prompt, purpose, and accessible alt text. Avoid decorative filler.",
                {"title": article["title"], "sections": summaries, "previous_attempt_problem": problem}, MEDIA_SCHEMA, "article_media", 1000, 0.3), self.progress)
            known = {r["id"] for r in state["outline"]} | {"hero"}
            state["media"] = [{**p, "id": uuid.uuid4().hex[:12], "placed": False} for p in raw["proposals"][:5] if p.get("position") in known]
        elif action == "save_media":
            known = {r["id"] for r in state["outline"]} | {"hero"}
            supplied = request.get("media", [])
            if any(p.get("position") not in known for p in supplied):
                raise ValueError("Media placement refers to an unknown section")
            for p in supplied:
                if p["position"] == "hero":
                    p["kind"] = "hero"
                elif p.get("kind") == "hero":
                    p["kind"] = "illustration"
            old = {p["id"]: p for p in state["media"]}
            state["media"] = [{**p, **{k: v for k, v in old.get(p["id"], {}).items() if k in ("asset", "placed")}} for p in supplied]
        elif action in ("generate_media", "place_media"):
            proposal = next((m for m in state["media"] if m["id"] == request.get("media_id")), None)
            if not proposal:
                raise ValueError("Unknown media proposal")
            if action == "generate_media":
                if proposal.get("kind") in ("screenshot", "diagram"):
                    raise ValueError("Attach a real screenshot or accurate diagram; use ComfyUI for illustrations")
                from .media import render
                proposal["asset"] = render(self.config, Path(article["directory"]), proposal, self.progress)
                proposal["placed"] = False
            else:
                if request.get("local_path"):
                    import shutil
                    source = Path(request["local_path"]).expanduser().resolve()
                    if source.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg") or not source.is_file():
                        raise ValueError("Choose an existing image file")
                    target = Path(article["directory"]) / "images" / (uuid.uuid4().hex[:12] + source.suffix.lower())
                    target.parent.mkdir(exist_ok=True)
                    shutil.copy2(source, target)
                    proposal["asset"] = str(target.relative_to(Path(article["directory"])))
                if not proposal.get("asset"):
                    raise ValueError("Generate or attach the image before placing it")
                if proposal.get("kind") == "hero":
                    for other in state["media"]:
                        if other.get("kind") == "hero":
                            other["placed"] = False
                proposal["placed"] = True
        elif action == "finish_media":
            from .local import assets
            assets(Path(article["directory"]), compose(state), next((p["asset"] for p in state["media"] if p.get("placed") and p["kind"] == "hero"), ""))


def slugify_title(title):
    from .local import slugify
    return slugify(title)
