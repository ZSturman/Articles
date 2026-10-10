"""Article generation pipeline with a fake model and fake Notion services."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import pytest

from article_drafts.config import DEFAULTS
from article_drafts.journal import Journal
from article_drafts.pipeline import generate, parse_request
from article_drafts.validation import ValidationError, validate_section

NOW = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)


def rec(id, facts, kind="commit", strength="recorded", detail=""):
    return {"id": id, "kind": kind, "strength": strength, "timestamp": "2026-10-09T12:00:00+00:00", "project": "Hue Light Control",
            "project_key": "hue", "project_ids": [], "facts": facts, "detail": detail}


EVIDENCE = [
    rec("git:hue:1", "Add rotary encoder debounce handling for the ESP32 controller"),
    rec("git:hue:2", "Render the room name on the SSD1306 OLED display"),
    rec("worklog:1", "Documented the ESP32, rotary encoder and SSD1306 OLED controller wiring", "work_log", "logged",
        "Problems: the encoder skipped steps when turned quickly"),
    rec("project:hue:readme", "A physical Philips Hue controller built with an ESP32, rotary encoder, and OLED display.", "project_info", "documented"),
]
NOTES = rec("author-notes", "I wanted a physical dial because reaching for my phone to dim the lights felt wrong.", "author_note", "author-supplied")


class FakeModel:
    def __init__(self, audit_supported=True, bad_number=False):
        self.audit_supported = audit_supported
        self.bad_number = bad_number
        self.calls = []

    def outline(self, context, sections):
        self.calls.append(("outline", context))
        ids = [e["id"] for e in context["evidence"]]
        return {"insufficient_evidence": False, "reason": "", "title": "Building a Physical Hue Dial With an ESP32",
                "summary": "This article walks through a physical Philips Hue controller built with an ESP32, a rotary encoder, and an OLED display.",
                "tags": ["ESP32", "Hardware"], "cover_image_id": "",
                "sections": [{"heading": "Introduction", "purpose": "why", "evidence_ids": ids[:2]},
                             {"heading": "How the dial works", "purpose": "encoder", "evidence_ids": ids[:3]},
                             {"heading": "What comes next", "purpose": "remaining", "evidence_ids": ids[2:4]}]}

    def section(self, context, *, words, style, include_code, include_images):
        self.calls.append(("section", context))
        heading = "" if context["is_introduction"] else f"## {context['heading']}\n\n"
        number = " It took 42 hours." if self.bad_number else ""
        topic = context["heading"].lower()
        pool = ["The dial", "This part", "That choice", "In practice", "Right now", "For the wiring", "On the display side", "Later on"]
        verbs = ["kept", "made", "left", "turned", "showed", "forced", "let", "meant"]
        k = len(self.calls)
        nouns = ["wiring", "display", "encoder", "bridge", "firmware", "case", "menu", "zone", "button"]
        lines = [f"{pool[(k + i) % 8]} {verbs[(k * 3 + i) % 8]} the {nouns[(k + 2 * i) % 9]} part {k}x{i}." for i in range(14)]
        text = heading + f"Section {k} covers {topic}. " + " ".join(lines) + number
        return {"markdown": text, "image_ids": [],
                "claims": [{"source_id": e["id"], "quote": e["facts"][:30]} for e in context["evidence"][:2]]}

    def audit(self, context):
        self.calls.append(("audit", context))
        return {"supported": self.audit_supported, "specific": True, "unsupported": [] if self.audit_supported else ["invented"], "reason": ""}


class FakeServices:
    def __init__(self, records=None, model=None, existing=None):
        self.config = {**DEFAULTS, "minimum_evidence_records": 3, "minimum_evidence_characters": 200}
        self.records = EVIDENCE + [NOTES] if records is None else records
        self.model = model or FakeModel()
        self.existing = existing or []
        self.created = []
        self.collected_requests = []

    def collect(self, request, now):
        self.collected_requests.append(request)
        return [dict(r) for r in self.records], {"source_counts": {"git_commits": 2}, "warnings": [], "skipped_sources": {}}

    def style(self, text):
        return {"articles": 9}, [{"title": "Example", "excerpt": "Notion is where almost every project I work on starts."}]

    def existing_articles(self):
        return self.existing

    def find_created(self, title):
        return None

    def create_draft(self, **kwargs):
        self.created.append(kwargs)
        return {"id": f"new-{len(self.created)}", "url": "https://notion.so/new"}

    def attach_images(self, page_id, images, cover):
        return []

    def verify_draft(self, page_id):
        return None


REQUEST = {"id": "r1", "type": "article", "sources": ["git_commits", "work_logs", "project_info", "published_content"],
           "project": {"id": "p1", "title": "Hue Light Control"}, "notes": NOTES["facts"], "tone": "Explain what I learned",
           "article_options": {"article_type": "project_overview", "length": "short", "include_code": False, "include_images": False,
                               "outline_first": False}}


@pytest.fixture
def journal(tmp_path):
    j = Journal(tmp_path / "state")
    yield j
    j.close()


def test_generated_article_is_saved_as_unapproved_draft(journal):
    services = FakeServices()
    report = generate(REQUEST, services, journal, NOW)
    assert report["status"] == "completed" and report["page_id"] == "new-1"
    created = services.created[0]
    assert created["title"] == "Building a Physical Hue Dial With an ESP32" and created["project_ids"] == ["p1"]
    body = created["body"]
    assert body.count("## ") == 2 and not body.startswith("#") and body.count("```") % 2 == 0


def test_draft_properties_are_unapproved(fake_db):
    from article_drafts.pipeline import draft_properties
    props = draft_properties(fake_db, title="T", summary="S", tags=["A"], project_ids=[])
    assert props["status"] == {"status": {"name": "draft"}} and props["posted"] == {"checkbox": False}
    assert props["Approval Fingerprint"] == {"rich_text": []}


def test_selected_sources_notes_and_tone_reach_generation(journal):
    services = FakeServices()
    generate(REQUEST, services, journal, NOW)
    assert services.collected_requests[0]["sources"] == REQUEST["sources"]
    outline_context = services.model.calls[0][1]
    assert outline_context["author_direction"] == "Explain what I learned"
    assert any(e["id"] == "NOTES" and e["strength"] == "author-supplied" for e in outline_context["evidence"])
    # The model sees short aliases, never raw record ids (which contain digits that could leak into prose).
    assert all(e["id"] == "NOTES" or e["id"].startswith("E") for e in outline_context["evidence"])
    section_context = next(c for kind, c in services.model.calls if kind == "section")
    assert any(e["id"] == "NOTES" for e in section_context["evidence"])
    assert section_context["style_example"] is not None


def test_style_references_omitted_when_not_selected(journal):
    services = FakeServices()
    generate({**REQUEST, "sources": ["git_commits", "work_logs"]}, services, journal, NOW)
    assert next(c for kind, c in services.model.calls if kind == "section")["style_example"] is None


def test_insufficient_evidence_is_reported_without_generating(journal):
    services = FakeServices(records=[EVIDENCE[0]])
    report = generate(REQUEST, services, journal, NOW)
    assert report["status"] == "insufficient_evidence" and services.model.calls == [] and services.created == []


def test_unsupported_claims_are_rejected(journal):
    services = FakeServices(model=FakeModel(audit_supported=False))
    report = generate(REQUEST, services, journal, NOW)
    assert report["status"] == "unsupported_claims" and services.created == []


def test_ungroundable_later_section_is_left_out_not_kept(journal):
    model = FakeModel()
    original_audit = model.audit

    def audit(context):
        if "What comes next" in context["section"]:
            return {"supported": False, "specific": True, "unsupported": ["invented plan"], "reason": ""}
        return original_audit(context)
    model.audit = audit
    model.outline_extra = True
    original_outline = model.outline

    def outline(context, sections):
        result = original_outline(context, sections)
        result["sections"].insert(2, {"heading": "How the display works", "purpose": "display", "evidence_ids": result["sections"][1]["evidence_ids"]})
        return result
    model.outline = outline
    services = FakeServices(model=model)
    report = generate(REQUEST, services, journal, NOW)
    assert report["status"] == "completed"
    assert "What comes next" not in services.created[0]["body"]
    assert any("Left out section" in w for w in report["warnings"])


def test_invented_numbers_are_rejected(journal):
    services = FakeServices(model=FakeModel(bad_number=True))
    report = generate(REQUEST, services, journal, NOW)
    assert report["status"] == "unsupported_claims" and "42" in report["reason"]


def test_duplicate_generation_is_prevented(journal):
    services = FakeServices()
    assert generate(REQUEST, services, journal, NOW)["status"] == "completed"
    again = generate(REQUEST, services, journal, NOW)
    assert again["status"] == "duplicate_request" and len(services.created) == 1


def test_near_duplicate_of_existing_article_is_rejected(journal):
    existing = [{"title": "Building a Physical Hue Dial With an ESP32", "summary": "old"}]
    report = generate(REQUEST, FakeServices(existing=existing), journal, NOW)
    assert report["status"] == "duplicate"


def test_outline_first_stops_before_writing(journal):
    services = FakeServices()
    request = {**REQUEST, "article_options": {**REQUEST["article_options"], "outline_first": True}}
    report = generate(request, services, journal, NOW)
    assert report["status"] == "outline_ready" and services.created == []
    assert [k for k, _ in services.model.calls] == ["outline"]
    # The returned outline names real evidence records, not per-run aliases.
    assert all(not e.startswith("E") for sec in report["outline"]["sections"] for e in sec["evidence_ids"])
    # Continuing with the (possibly edited) outline writes the article without a new outline call.
    outline = dict(report["outline"], title="My Edited Title For The Hue Dial")
    services.model.calls.clear()
    done = generate({**request, "outline": outline}, services, journal, NOW)
    assert done["status"] == "completed" and services.created[0]["title"] == "My Edited Title For The Hue Dial"
    assert "outline" not in [k for k, _ in services.model.calls]


def test_too_short_article_is_reported_not_saved(journal):
    request = {**REQUEST, "article_options": {**REQUEST["article_options"], "length": "medium"}}
    services = FakeServices()
    report = generate(request, services, journal, NOW)
    assert report["status"] == "invalid_article" and services.created == []


def test_dry_run_creates_nothing(tmp_path):
    services = FakeServices()
    j = Journal(tmp_path / "dry", dry_run=True)
    try:
        report = generate(REQUEST, services, j, NOW, dry_run=True)
    finally:
        j.close()
    assert report["status"] == "dry_run" and services.created == [] and report["body"]


def test_code_is_rejected_unless_requested_and_copied():
    evidence = {"git:1": rec("git:1", "Add the encoder handler"), "code:1": rec("code:1", "Excerpt of src/encoder.py", "code_excerpt",
                                                                                 detail="def on_turn(delta):\n    brightness += delta * STEP")}
    section = {"markdown": "## Code\n\nThe handler added for the encoder is short and readable for the controller.\n\n```python\ndef on_turn(delta):\n    brightness += delta * STEP\n```\n" + "word " * 30 + "end.",
               "claims": [{"source_id": "git:1", "quote": "Add the encoder handler"}], "image_ids": []}
    with pytest.raises(ValidationError):
        validate_section(section, index=1, heading="Code", evidence=evidence, include_code=False, image_ids=set())
    assert "def on_turn" in validate_section(section, index=1, heading="Code", evidence=evidence, include_code=True, image_ids=set())
    invented = dict(section, markdown=section["markdown"].replace("brightness += delta * STEP", "brightness = compute_new_value()"))
    with pytest.raises(ValidationError):
        validate_section(invented, index=1, heading="Code", evidence=evidence, include_code=True, image_ids=set())


def test_request_validation():
    with pytest.raises(ValueError):
        parse_request({"type": "social"})
    with pytest.raises(ValueError):
        parse_request({"type": "article", "article_options": {"length": "epic"}})
    assert parse_request({"type": "article"})["article_options"]["length"] == "medium"


def test_unusable_outline_is_reported(journal):
    request = {**REQUEST, "article_options": {**REQUEST["article_options"], "length": "long"}}
    services = FakeServices()
    report = generate(request, services, journal, NOW)
    assert report["status"] == "invalid_outline" and services.created == []


def test_quotes_match_despite_typographic_differences():
    evidence = {"E1": rec("git:1", "Render the room name on the SSD1306 OLED display — it's centered")}
    section = {"markdown": "## Display\n\n" + "The room name is rendered on the SSD1306 OLED display and it stays centered. " * 4,
               "claims": [{"source_id": "E1", "quote": "render the room  name on the SSD1306 OLED display - it’s centered"}], "image_ids": []}
    assert validate_section(section, index=1, heading="Display", evidence=evidence, include_code=False, image_ids=set())
    section["claims"][0]["quote"] = "render the room name on a different display"
    with pytest.raises(ValidationError) as exc:
        validate_section(section, index=1, heading="Display", evidence=evidence, include_code=False, image_ids=set())
    assert "not exact substrings" in str(exc.value)


def test_misattributed_quote_is_corrected_and_unverifiable_minority_dropped():
    evidence = {"E1": rec("a", "Render the room name on the SSD1306 OLED display"), "E2": rec("b", "Debounce the rotary encoder input pins")}
    text = "## Display\n\n" + "The display shows the room name and the encoder input is debounced for reliable turns. " * 4
    section = {"markdown": text, "image_ids": [], "claims": [
        {"source_id": "E1", "quote": "Debounce the rotary encoder input pins"},       # wrong record, exact elsewhere -> corrected
        {"source_id": "E1", "quote": "Render the room name on the SSD1306 OLED display"},
        {"source_id": "E2", "quote": "a sentence that appears nowhere in evidence"}]}  # minority -> dropped, reported
    warnings = []
    assert validate_section(section, index=1, heading="Display", evidence=evidence, include_code=False, image_ids=set(), warnings=warnings)
    assert len(warnings) == 1 and "appears nowhere" in warnings[0]


def _section(text):
    return {"markdown": "## Results\n\n" + text, "image_ids": [], "claims": [{"source_id": "E1", "quote": "Render the room name on the SSD1306"}]}


def test_numbers_only_reported_by_an_assistant_are_rejected():
    evidence = {"E1": rec("a", "Render the room name on the SSD1306 OLED display"),
                "E2": rec("c", "Python checks passed with 141 tests", "conversation", "assistant-reported")}
    filler = "The display shows the room name clearly and the controller responds when the dial turns. " * 3
    with pytest.raises(ValidationError) as exc:
        validate_section(_section(filler + "Python checks passed with 141 tests."), index=1, heading="Results", evidence=evidence,
                         include_code=False, image_ids=set())
    assert "assistant session summary" in str(exc.value)


def test_commit_hashes_and_copied_sentences_are_rejected():
    evidence = {"E1": rec("a", "Render the room name on the SSD1306 OLED display")}
    filler = "The display shows the room name clearly and the controller responds when the dial turns. " * 3
    with pytest.raises(ValidationError):
        validate_section(_section(filler + "The commit is b70af8653ed38e28835aec4080090fbc5bed4d52."), index=1, heading="Results",
                         evidence=evidence, include_code=False, image_ids=set())
    from article_drafts.validation import sentences
    avoid = sentences("Notion is where almost every project I work on starts.", 6)
    with pytest.raises(ValidationError):
        validate_section(_section(filler + "Notion is where almost every project I work on starts."), index=1, heading="Results",
                         evidence=evidence, include_code=False, image_ids=set(), avoid_sentences=avoid)


def test_outline_is_retried_with_feedback(journal):
    model = FakeModel()
    original = model.outline
    calls = []

    def outline(context, sections):
        calls.append(context.get("previous_attempt_problem"))
        result = original(context, sections)
        if len(calls) == 1:
            result["summary"] = "A seamless way to control lights that is short enough to be rejected here only for generic phrasing."
        return result
    model.outline = outline
    report = generate(REQUEST, FakeServices(model=model), journal, NOW)
    assert report["status"] == "completed" and calls[0] is None and "generic phrasing" in calls[1]


def test_restating_earlier_sections_is_rejected():
    evidence = {"E1": rec("a", "Render the room name on the SSD1306 OLED display")}
    earlier = "The project is an active incomplete private utility with synthetic boundaries. It is an active incomplete private utility today."
    text = ("## Next\n\nIt is still an active incomplete private utility with synthetic boundaries and more to verify. "
            + "The display renders the room name on the panel for each zone that is selected. " * 3)
    section = {"markdown": text, "image_ids": [], "claims": [{"source_id": "E1", "quote": "Render the room name on the SSD1306"}]}
    with pytest.raises(ValidationError) as exc:
        validate_section(section, index=2, heading="Next", evidence=evidence, include_code=False, image_ids=set(), earlier=earlier)
    assert "restates wording" in str(exc.value)
    assert validate_section(section, index=2, heading="Next", evidence=evidence, include_code=False, image_ids=set(), earlier="Unrelated text.")


def test_evidence_wording_may_recur_across_sections():
    evidence = {"E1": rec("a", "A Mac background node for file flows and a Pi profile that owns hardware")}
    earlier = "There is a Mac background node for file flows and a Pi profile that owns hardware in this design."
    text = ("## Nodes\n\nThe Mac background node for file flows and a Pi profile that owns hardware now report status. "
            + "Each zone shows its own room name on the panel when it is selected. " * 3)
    section = {"markdown": text, "image_ids": [], "claims": [{"source_id": "E1", "quote": "A Mac background node for file flows"}]}
    assert validate_section(section, index=2, heading="Nodes", evidence=evidence, include_code=False, image_ids=set(), earlier=earlier)


@pytest.mark.parametrize("bad", ["The app detects chewing [E9] reliably for every meal.",
                                 "The app detects chewing (source: E9, \"chewing\") reliably.",
                                 "I used ChatGPT to write the motion filter for the controller.",
                                 "It is not just about alerts for the controller.",
                                 "The current state of the project is a native application; e"])
def test_prose_artifacts_are_rejected(bad):
    evidence = {"E1": rec("a", "Render the room name on the SSD1306 OLED display")}
    filler = "The display shows the room name for each zone. The encoder changes brightness in small steps. " * 3
    section = {"markdown": "## Part\n\n" + filler + "\n\n" + bad, "image_ids": [],
               "claims": [{"source_id": "E1", "quote": "Render the room name on the SSD1306"}]}
    with pytest.raises(ValidationError):
        validate_section(section, index=1, heading="Part", evidence=evidence, include_code=False, image_ids=set())


def test_truncated_model_output_is_retried_not_fatal(journal):
    model = FakeModel()
    original = model.section
    calls = []

    def section(context, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise ValidationError("Model response for article_section was incomplete (finish_reason=length)")
        return original(context, **kw)
    model.section = section
    report = generate(REQUEST, FakeServices(model=model), journal, NOW)
    assert report["status"] == "completed" and any("finish_reason=length" in w for w in report["warnings"])


# ── Perspective: verified facts, qualified interpretations, and the author's own words ──

from article_drafts.validation import check_perspective  # noqa: E402

FACTS = {"E1": rec("git:hue:1", "Add rotary encoder debounce handling for the ESP32 controller")}
WITH_NOTES = {**FACTS, "NOTES": NOTES}


@pytest.mark.parametrize("text", ["I wanted a dial instead of my phone.", "My goal was a physical control.",
                                  "I was frustrated with the app.", "I probably wanted fewer taps."])
def test_personal_motive_needs_the_authors_notes(text):
    with pytest.raises(ValidationError, match="has not provided"):
        check_perspective(text, index=0, evidence=FACTS, claims=[], perspective="qualified_inference")


def test_personal_motive_with_notes_must_cite_them():
    text = "I wanted a physical dial."
    with pytest.raises(ValidationError, match="without citing NOTES"):
        check_perspective(text, index=0, evidence=WITH_NOTES, claims=[{"source_id": "E1"}], perspective="qualified_inference")
    assert check_perspective(text, index=0, evidence=WITH_NOTES, claims=[{"source_id": "NOTES"}], perspective="qualified_inference") == []


def test_qualified_interpretations_are_collected_or_refused_in_verified_only_mode():
    text = "I added debounce handling. Reading back through the commits, the direction seems to be fewer missed steps."
    assert check_perspective(text, index=0, evidence=FACTS, claims=[], perspective="qualified_inference") == [
        "Reading back through the commits, the direction seems to be fewer missed steps."]
    with pytest.raises(ValidationError, match="verified evidence only"):
        check_perspective(text, index=0, evidence=FACTS, claims=[], perspective="verified_only")
    many = " ".join(f"The history suggests reason {w} mattered." for w in ("one", "two", "three"))
    with pytest.raises(ValidationError, match="at most two"):
        check_perspective(many, index=0, evidence=FACTS, claims=[], perspective="qualified_inference")


def test_plain_facts_in_first_person_are_not_perspective():
    text = "I moved the encoder handling into its own file. The display now shows the room name."
    assert check_perspective(text, index=0, evidence=FACTS, claims=[], perspective="verified_only") == []


def test_perspective_option_is_validated_and_reaches_the_prompt_context(tmp_path):
    with pytest.raises(ValueError, match="perspective"):
        parse_request({"type": "article", "article_options": {"perspective": "anything"}})
    services = FakeServices(records=EVIDENCE)
    report = generate({"id": "p", "type": "article", "sources": ["git_commits"], "article_options": {"perspective": "verified_only", "length": "short"}},
                      services, Journal(tmp_path, dry_run=True), NOW, dry_run=True)
    section = next(c for kind, c in services.model.calls if kind == "section")
    assert section["perspective"] == "verified_only" and section["author_notes_available"] is False
    assert report["status"] == "dry_run", report.get("reason")
    assert report["context_questions"][0].startswith("Why did you start")


def test_prompt_rules_follow_notes_and_mode():
    from article_drafts.generation import perspective_rules
    assert "Never write \"I wanted\"" in perspective_rules("qualified_inference", False, True)
    assert "only as NOTES states it" in perspective_rules("qualified_inference", True, True)
    assert "Do not interpret" in perspective_rules("verified_only", False, False)
    assert "no author notes" in perspective_rules("verified_only", False, True)


def test_sandbox_never_writes_to_notion(tmp_path, monkeypatch):
    from article_drafts import services as services_module

    calls = []

    class FakeClient:
        def request(self, method, path, payload=None, **kwargs):
            calls.append((method, path))
            return {}

    class FakeDb:
        class schema:
            names = {"status": "Status", "approval": "Approval", "posted": "posted"}

        def __init__(self, *a):
            pass

    monkeypatch.setattr(services_module.NotionClient, "from_config", classmethod(lambda cls, config: FakeClient()))
    monkeypatch.setattr(services_module, "ArticlesDatabase", FakeDb)
    monkeypatch.setattr(services_module, "draft_properties", lambda db, **k: {
        "Status": {"status": {"name": "draft"}}, "Approval": {"rich_text": []}, "posted": {"checkbox": False}})
    sandbox = services_module.SandboxServices({**DEFAULTS, "state_directory": str(tmp_path)})
    with pytest.raises(PermissionError):
        sandbox.client.request("POST", "/pages", {})
    with pytest.raises(PermissionError):
        sandbox.client.request("PATCH", "/pages/x/markdown", {})
    sandbox.client.request("POST", "/data_sources/x/query", {})
    page = sandbox.create_draft(title="T", summary="S", tags=[], project_ids=[], body="Body")
    sandbox.verify_draft(page["id"])
    assert sandbox.find_created("T") == page["id"]
    assert calls == [("POST", "/data_sources/x/query")]


def test_personal_statements_must_be_the_notes_in_other_words():
    from article_drafts.validation import PerspectiveError
    notes = {"NOTES": rec("author-notes", "I wanted more control over my data and less dependence on external services.",
                          "author_note", "author-supplied")}
    ok = "I wanted more control over my data and less dependence on outside services."
    assert check_perspective(ok, index=0, evidence=notes, claims=[{"source_id": "NOTES"}], perspective="qualified_inference") == []
    invented = "I wanted a way to capture intent without adding friction to my workflow."
    with pytest.raises(PerspectiveError, match="goes beyond") as caught:
        check_perspective(invented, index=0, evidence=notes, claims=[{"source_id": "NOTES"}], perspective="qualified_inference")
    assert caught.value.sentences == [invented]


def test_removing_sentences_keeps_the_rest_intact():
    from article_drafts.validation import remove_sentences
    text = "I built the watcher. I wanted fewer logs.\n\n- I needed this.\n- Debounced events\n\nIt runs at login."
    assert remove_sentences(text, ["I wanted fewer logs.", "I needed this."]) == "I built the watcher.\n\n- Debounced events\n\nIt runs at login."


@pytest.mark.parametrize("path", ["~/Workspace", "`~/Library/Application Support/X`", "/Users/someone/Projects"])
def test_local_paths_are_rejected(path):
    words = " ".join(["The watcher records changes in the folder tree."] * 6)
    with pytest.raises(ValidationError, match="local file path|private local path"):
        validate_section({"markdown": f"It watches {path} for edits. " + words, "claims": [{"source_id": "E1", "quote": EVIDENCE[0]["facts"]}]},
                         index=0, heading="Introduction", evidence={"E1": EVIDENCE[0]}, include_code=False, image_ids=set())


class SpeaksForAuthor(FakeModel):
    """Always adds one sentence in the author's voice; the rest of the section is grounded."""

    def section(self, context, **kwargs):
        result = super().section(context, **kwargs)
        text = re.sub(r" part \d+x\d+|Section \d+ covers", lambda m: "" if m.group(0).startswith(" ") else "This covers", result["markdown"])  # the base fake's counters become unsourced numbers after many calls
        return {**result, "markdown": text + " I wanted the dial to feel instant."}


def test_last_attempt_removes_only_sentences_that_speak_for_the_author(tmp_path):
    services = FakeServices(records=EVIDENCE, model=SpeaksForAuthor())
    report = generate({"id": "s", "type": "article", "sources": ["git_commits"], "article_options": {"length": "short"}},
                      services, Journal(tmp_path, dry_run=True), NOW, dry_run=True)
    sections = len(report["outline"]["sections"])
    assert not report.get("dropped_sections"), report["warnings"]
    assert sum("removed 1 sentence(s) that failed validation or the audit: I wanted the dial" in w for w in report["warnings"]) == sections
    assert sum(kind == "section" for kind, _ in services.model.calls) == 3 * sections
    assert report.get("body") is None or "I wanted" not in report["body"]


def test_result_is_valid_utf8_and_written_beside_the_request(tmp_path, capsys):
    from article_drafts.__main__ import emit
    target = tmp_path / "job.result.json"
    emit({"status": "completed", "title": "broken \udc80 surrogate"}, result_file=str(target))
    line = capsys.readouterr().out
    assert json.loads(line)["title"] == "broken ? surrogate"
    assert json.loads(target.read_text(encoding="utf-8"))["status"] == "completed"


class Cliche(SpeaksForAuthor):
    def section(self, context, **kwargs):
        result = super().section(context, **kwargs)
        return {**result, "markdown": result["markdown"].replace("I wanted the dial to feel instant.", "The dial works seamlessly.")}


class FlagsOneSentence(SpeaksForAuthor):
    """The auditor names one unsupported sentence; the rest of the section is fine."""

    def section(self, context, **kwargs):
        result = super().section(context, **kwargs)
        return {**result, "markdown": result["markdown"].replace("I wanted the dial to feel instant.", "It shipped to forty users.")}

    def audit(self, context):
        self.calls.append(("audit", context))
        bad = "It shipped to forty users."
        flagged = bad in context["section"]
        return {"supported": not flagged, "specific": True, "unsupported": [bad] if flagged else [], "reason": ""}


@pytest.mark.parametrize("model,removed", [(Cliche, "The dial works seamlessly."), (FlagsOneSentence, "It shipped to forty users.")])
def test_last_attempt_removes_cliches_and_audit_flagged_sentences(tmp_path, model, removed):
    services = FakeServices(records=EVIDENCE, model=model())
    report = generate({"id": "c", "type": "article", "sources": ["git_commits"], "article_options": {"length": "short"}},
                      services, Journal(tmp_path, dry_run=True), NOW, dry_run=True)
    assert not report.get("dropped_sections"), report["warnings"]
    assert sum(f"failed validation or the audit: {removed}" in w for w in report["warnings"]) == len(report["outline"]["sections"])


class MostlyUnsupported(FlagsOneSentence):
    def audit(self, context):
        self.calls.append(("audit", context))
        sentences = [x.strip() for x in re.findall(r"[^.!?\n]+[.!?]", context["section"])]
        return {"supported": False, "specific": True, "unsupported": sentences, "reason": ""}


def test_a_mostly_unsupported_section_is_left_out_not_trimmed(tmp_path):
    services = FakeServices(records=EVIDENCE, model=MostlyUnsupported())
    report = generate({"id": "m", "type": "article", "sources": ["git_commits"], "article_options": {"length": "short"}},
                      services, Journal(tmp_path, dry_run=True), NOW, dry_run=True)
    assert report["status"] == "unsupported_claims"


@pytest.mark.parametrize("text", ["These limitations led me to rethink the architecture.", "I realized the queue was the problem.",
                                  "The app felt less responsive when it waited on the network.", "I do not want my data leaving my machine.",
                                  "That is why I moved the files.", "I also wanted fewer API calls.",
                                  "Most existing tools felt like task lists.", "The goal is to decide what to do next.",
                                  "I found myself struggling to keep track of my work.", "My workflow often felt tied to the network."])
def test_reasoning_and_perceptions_speak_for_the_author(text):
    with pytest.raises(ValidationError, match="has not provided"):
        check_perspective(text, index=0, evidence=FACTS, claims=[], perspective="qualified_inference")


def test_my_goals_as_a_subject_is_not_a_motive():
    assert check_perspective("The app keeps my goals on one screen.", index=0, evidence=FACTS, claims=[], perspective="verified_only") == []


def test_latex_arrows_become_plain_text_and_other_latex_is_rejected():
    from article_drafts.validation import plain_symbols
    assert plain_symbols(r"project $\rightarrow$ metric $\to$ rating") == "project → metric → rating"
    words = " ".join(["The dial reads encoder steps and updates the display."] * 6)
    with pytest.raises(ValidationError, match="LaTeX"):
        validate_section({"markdown": r"It scales as $\sqrt{n}$ here. " + words, "claims": [{"source_id": "E1", "quote": EVIDENCE[0]["facts"]}]},
                         index=0, heading="Introduction", evidence={"E1": EVIDENCE[0]}, include_code=False, image_ids=set())


def test_runs_of_one_sentence_paragraphs_are_grouped_without_changing_words():
    from article_drafts.validation import group_short_paragraphs
    text = "\n\n".join(f"Sentence number {w} is here." for w in ("one", "two", "three", "four", "five", "six")) + "\n\n- a list item"
    grouped = group_short_paragraphs(text)
    assert grouped.split() == text.split()
    paragraphs = grouped.split("\n\n")
    assert [len(p.split(". ")) for p in paragraphs[:-1]] == [2, 1, 2, 1] and paragraphs[-1] == "- a list item"
    assert group_short_paragraphs("One here.\n\nTwo here.\n\nThree here.") == "One here.\n\nTwo here.\n\nThree here."


def test_removal_leaves_no_stray_leading_space():
    from article_drafts.validation import remove_sentences
    assert remove_sentences("Keep this. Drop this. The rest stays.", ["Drop this."]) == "Keep this. The rest stays."
    assert remove_sentences("Drop this. The rest stays.", ["Drop this."]) == "The rest stays."


def test_the_project_name_is_not_support_from_the_notes():
    from article_drafts.validation import PerspectiveError
    notes = {"NOTES": {**rec("author-notes", "I wanted a better way to organize my projects and less dependence on external services.",
                             "author_note", "author-supplied"), "project": "Better Projects"}}
    with pytest.raises(PerspectiveError, match="goes beyond"):
        check_perspective("This led me to rethink the architecture of Better Projects.", index=0, evidence=notes,
                          claims=[{"source_id": "NOTES"}], perspective="qualified_inference")


def test_quotes_may_drop_markdown_table_pipes_but_not_words():
    from article_drafts.validation import quoted_in
    row = "| Workspace Watcher | Watches macOS filesystem activity, detects active projects |"
    assert quoted_in("Workspace Watcher Watches macOS filesystem activity", row)
    assert not quoted_in("Workspace Watcher Watches all filesystem activity", row)
