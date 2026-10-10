"""Idea suggestions: multi-day grouping, grounding checks, and the hand-off to generation."""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone

import pytest

from article_drafts.config import DEFAULTS
from article_drafts.ideas import candidates, content_text, spread, suggest, telemetry_days, validate_ideas
from article_drafts.journal import Journal
from article_drafts.pipeline import generate, parse_request
from article_drafts.validation import ValidationError
from tests.test_article_generation import FakeServices, NOW

CONFIG = {**DEFAULTS, "idea_min_content_records": 3}  # the fixtures are deliberately small
PROJECT = {"id": "p-1", "title": "Hue Light Control", "slug": "hue", "local_directory": "/w/Projects/Hue Light Control", "repo_roots": "",
           "one_liner": "A physical dial for Philips Hue lights because reaching for a phone to dim them felt wrong.", "summary": ""}
OTHER = {"id": "p-2", "title": "Weather App", "slug": "", "local_directory": "/w/Projects/Weather App", "repo_roots": "", "one_liner": "", "summary": ""}


def rec(id, kind, when, facts, detail="", **extra):
    return {"id": id, "kind": kind, "timestamp": f"{when}T12:00:00+00:00", "facts": facts, "detail": detail, "project": extra.pop("project", ""),
            "project_ids": extra.pop("project_ids", []), "strength": {"commit": "recorded", "work_log": "logged"}.get(kind, "assistant-reported"), **extra}


RECORDS = [
    rec("worklog:1", "work_log", "2026-09-01", "Hue Light Control\nWired the rotary encoder to the ESP32 and read steps", project_ids=["p-1"]),
    rec("git:hue:1", "commit", "2026-09-08", "Debounce rotary encoder steps", local_path="/w/Projects/Hue Light Control"),
    rec("claude:1", "conversation", "2026-09-15", "Moved room selection to a long press", "Requested: I want to switch rooms without a phone",
        project="Hue Light Control", assistant="claude"),
    rec("git:hue:2", "commit", "2026-09-20", "Show the room name on the OLED", local_path="/w/Projects/Hue Light Control"),
    rec("worklog:2", "work_log", "2026-09-21", "Hue Light Control\nUsed Xcode and Finder and changed 4 files.", project_ids=["p-1"]),
    rec("git:weather:1", "commit", "2026-09-20", "Add forecast view", local_path="/w/Projects/Weather App"),
]


class IdeaModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.contexts = []

    def ideas(self, context):
        self.contexts.append(context)
        return self.replies.pop(0)


class IdeaServices:
    def __init__(self, model, records=RECORDS, articles=(), telemetry=None):
        self.config = CONFIG
        self.model = model
        self.records = records
        self.articles = list(articles)
        self.tel = telemetry or {}

    def projects(self):
        return [PROJECT, OTHER]

    def article_coverage(self):
        return self.articles

    def activity(self, since):
        return [dict(r) for r in self.records], []

    def telemetry(self, since):
        return self.tel, None


def good_idea(**overrides):
    return {"title": "Building a Physical Dial for Hue Lights", "angle": "How the ESP32 dial went from raw encoder steps to a room switcher with an OLED label.",
            "article_type": "case_study", "evidence_ids": ["E1", "E2", "E4"], "why_quote": "", "why_source_id": "", **overrides}


def test_activity_only_work_logs_and_trivial_commits_carry_no_content():
    assert content_text(RECORDS[4]) == ""
    assert content_text(rec("git:x", "commit", "2026-09-01", "wip")) == ""
    for generic in ("Update project documentation and files", "Update app implementation", "Normalize file permissions"):
        assert content_text(rec("git:x", "commit", "2026-09-01", generic)) == ""
    assert content_text(rec("git:x", "commit", "2026-09-01", "Improve pending transaction handling and balance workflows"))
    for line in ("One file was changed during a 103-second active session.", "Navigated and modified files across subdirectories.",
                 "Spent significant time on the project using Code.", "null", "Hue Light Control"):
        assert content_text(rec("worklog:x", "work_log", "2026-09-01", f"Hue Light Control\n{line}")) == "", line
    assert "rotary encoder" in content_text(RECORDS[0])
    assert "Requested:" in content_text(RECORDS[2])
    assert content_text(rec("codex:9", "conversation", "2026-09-28", "You've hit your weekly limit · resets 4am", "Requested: test the app")) == ""


def test_candidates_need_activity_spread_over_days():
    found, skipped = candidates(RECORDS, [PROJECT, OTHER], {}, [], CONFIG)
    assert [c["project"]["id"] for c in found] == ["p-1"]
    hue = found[0]
    # Matched by relation id, by commit path inside the local directory, and by conversation folder name.
    assert {r["id"] for r in hue["records"]} == {"worklog:1", "git:hue:1", "claude:1", "git:hue:2"}
    assert hue["activity"]["days"] == 5 and hue["activity"]["span_days"] == 20
    assert not any(s["project"] == "Weather App" for s in skipped)  # one day of activity is not reported


def test_telemetry_days_count_toward_recurrence_but_not_content():
    sparse = [r for r in RECORDS if r["id"] in ("git:hue:1", "claude:1", "git:hue:2")]
    assert candidates(sparse, [PROJECT], {}, [], {**CONFIG, "idea_min_days": 4})[0] == []
    found, _ = candidates(sparse, [PROJECT], {"hue light control": {"2026-08-30", "2026-09-02"}}, [], {**CONFIG, "idea_min_days": 4})
    assert found and found[0]["activity"]["telemetry_days"] == 2 and len(found[0]["records"]) == 3


def test_projects_already_written_about_only_count_newer_work():
    article = {"title": "Building a Physical Hue Dial", "project_ids": ["p-1"], "date": "2026-09-16"}
    found, skipped = candidates(RECORDS, [PROJECT], {}, [article], CONFIG)
    assert found == [] and "since Building a Physical Hue Dial" in skipped[0]["reason"]
    found, _ = candidates(RECORDS, [PROJECT], {}, [{**article, "date": "2026-09-05"}], CONFIG)
    assert found[0]["covered_by"] == "Building a Physical Hue Dial" and found[0]["first_date"] == "2026-09-08"


def test_spread_takes_records_from_every_day():
    rows = [rec(f"git:{i}", "commit", "2026-09-01", f"Change {i} to the encoder") for i in range(6)] + \
           [rec("git:late", "commit", "2026-09-20", "Late change to the display")]
    assert "git:late" in {r["id"] for r in spread(rows, 3)}


def evidence():
    return {f"E{i}": r for i, r in enumerate(RECORDS[:4], start=1)} | {
        "PROJECT": {"id": "project:p-1", "kind": "project_info", "timestamp": "2026-09-21", "facts": PROJECT["one_liner"], "detail": ""}}


def test_ideas_must_cite_several_dates_and_avoid_generic_language():
    from social_drafts.logic import similarity
    with pytest.raises(ValidationError, match="2 different dates"):
        validate_ideas({"ideas": [good_idea(evidence_ids=["E1", "E1", "PROJECT"])]}, evidence(), [], similarity, [])
    with pytest.raises(ValidationError, match="(?i)leverag"):
        validate_ideas({"ideas": [good_idea(angle="Leveraging an ESP32 and an encoder to build a dial that controls lights.")]}, evidence(), [], similarity, [])
    warnings = []
    assert validate_ideas({"ideas": [good_idea()]}, evidence(), ["Building a Physical Dial for Hue Lights"], similarity, warnings) == []
    assert "too close to an existing article" in warnings[0]


@pytest.mark.parametrize("quote,source,kept", [
    ("reaching for a phone to dim them felt wrong", "PROJECT", True),
    ("I want to switch rooms without a phone", "E3", True),
    ("Moved room selection to a long press", "E3", False),   # the assistant's words, not the author's
    ("I hated using my phone for the lights", "PROJECT", False),  # paraphrase
])
def test_motivation_is_only_the_authors_verbatim_words(quote, source, kept):
    from social_drafts.logic import similarity
    warnings = []
    [idea] = validate_ideas({"ideas": [good_idea(why_quote=quote, why_source_id=source)]}, evidence(), [], similarity, warnings)
    assert (idea["why"] is not None) == kept
    assert bool(warnings) != kept


def test_suggest_retries_and_returns_a_prefilled_request_shape():
    model = IdeaModel([{"reason": "", "ideas": [good_idea(evidence_ids=["E1"])]},
                       {"reason": "", "ideas": [good_idea(why_quote="I want to switch rooms without a phone", why_source_id="E3")]}])
    result = suggest(IdeaServices(model), NOW)
    assert "at least 3 evidence ids" in model.contexts[1]["previous_attempt_problem"]
    [idea] = result["ideas"]
    assert idea["project"]["id"] == "p-1" and idea["article_type"] == "case_study"
    assert idea["evidence_ids"] == ["worklog:1", "git:hue:1", "git:hue:2"]
    assert idea["lookback_days"] == 40 and idea["first_date"] == "2026-09-01"
    assert idea["length"] == "short"  # four records of substance
    assert idea["sources"] == ["work_logs", "git_commits", "claude", "project_info", "published_content"]
    assert idea["why"]["source"] == "your request to an AI assistant"
    assert any(e["kind"] == "project_info" for e in model.contexts[0]["evidence"])


def test_suggest_reports_projects_without_a_story():
    result = suggest(IdeaServices(IdeaModel([{"reason": "Only wiring notes.", "ideas": []}])), NOW)
    assert result["ideas"] == [] and result["skipped"][-1] == {"project": "Hue Light Control", "reason": "no grounded angle: Only wiring notes."}
    assert suggest(IdeaServices(None), NOW, use_model=False)["skipped"][-1]["reason"] == "model not used"


def test_telemetry_noise_is_ignored_and_failures_degrade_to_a_warning():
    payload = {"ok": True, "records": [
        {"project": "Hue Light Control", "timestamp": "2026-09-01T10:00:00+00:00", "facts": "Projects/Hue Light Control/main.cpp"},
        {"project": "Hue Light Control", "timestamp": "2026-09-02T10:00:00+00:00", "facts": "Projects/Hue Light Control/node_modules/x.js"},
        {"project": "Hue Light Control", "timestamp": "2026-09-03T10:00:00+00:00", "facts": "Projects/Hue Light Control/.DS_Store"}]}
    ok = lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=json.dumps(payload))
    days, problem = telemetry_days(CONFIG, NOW, runner=ok)
    assert days == {"hue light control": {"2026-09-01"}} and problem is None

    def broken(*a, **k):
        raise subprocess.TimeoutExpired("telemetry", 1)
    assert telemetry_days(CONFIG, NOW, runner=broken) == ({}, "Telemetry activity unavailable: TimeoutExpired")


IDEA = {"title": "Building a Physical Dial", "angle": "How the dial grew from encoder steps to a room switcher.", "evidence_ids": ["project:hue:readme"]}


def article_request(**extra):
    return {"id": "r", "type": "article", "sources": ["git_commits", "work_logs"], "notes": "", "lookback_days": 40,
            "article_options": {"length": "short"}, **extra}


def test_parse_request_validates_the_idea():
    with pytest.raises(ValueError, match="idea"):
        parse_request(article_request(idea="a string"))
    assert parse_request(article_request(idea=IDEA))["idea"]["evidence_ids"] == ["project:hue:readme"]


def test_idea_angle_and_records_lead_the_outline(tmp_path):
    services = FakeServices()
    journal = Journal(tmp_path, dry_run=True)
    report = generate(article_request(idea=IDEA), services, journal, NOW, dry_run=True)
    outline_context = next(c for kind, c in services.model.calls if kind == "outline")
    assert outline_context["requested_angle"] == IDEA["angle"] and outline_context["working_title"] == IDEA["title"]
    assert report["evidence_ids"]["E1"] == "project:hue:readme"
    plain = generate(article_request(), FakeServices(), Journal(tmp_path / "b", dry_run=True), NOW, dry_run=True)
    assert plain["request_fingerprint"] != report["request_fingerprint"]


def test_default_minimum_rejects_a_three_record_thread():
    sparse = [r for r in RECORDS if r["id"] in ("worklog:1", "git:hue:1", "claude:1")] + [
        rec("worklog:9", "work_log", "2026-09-25", "Hue Light Control\nUsed Finder.", project_ids=["p-1"])]
    found, skipped = candidates(sparse, [PROJECT], {}, [], DEFAULTS)
    assert found == [] and skipped[0]["reason"] == "the logs record activity but not what was done"


def test_a_rich_project_declined_for_lacking_a_storyline_is_asked_once_more():
    many = RECORDS + [rec(f"git:hue:{i}", "commit", f"2026-09-{10 + i:02d}", f"Add encoder feature number {i}",
                          local_path="/w/Projects/Hue Light Control") for i in range(3, 10)]
    model = IdeaModel([{"reason": "Disconnected updates.", "ideas": []}, {"reason": "", "ideas": [good_idea(article_type="project_overview")]}])
    result = suggest(IdeaServices(model, records=many), NOW)
    assert len(model.contexts) == 2 and "project_overview" in model.contexts[1]["previous_attempt_problem"]
    assert result["ideas"][0]["article_type"] == "project_overview"
    thin = IdeaModel([{"reason": "Too thin.", "ideas": []}])
    assert suggest(IdeaServices(thin), NOW)["ideas"] == [] and len(thin.contexts) == 1
