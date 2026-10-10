"""Article idea suggestions from work that recurs across days or weeks.

Work logs, commits, AI conversations, and Telemetry file activity are grouped by
Notion project. A project qualifies only when its activity spans several distinct
days; the model then proposes angles grounded in that evidence. Suggestions are
cached locally and never written to Notion: an idea only pre-fills the Generate
form, and the resulting draft still needs explicit manual approval.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .generation import ARTICLE_TYPES
from .validation import BANNED, INSTRUCTION, ValidationError, quoted_in

# Telemetry file events inside dependency and build folders say nothing about the work.
TELEMETRY_NOISE = re.compile(r"(?i)(^|/)(node_modules|\.git|\.build|build|DerivedData|Pods|\.venv|venv|__pycache__|dist|\.next)(/|$)"
                             r"|\.DS_Store$|\.tmp(\.|$)|~$")
# Work log lines that only say which apps were open or how many files changed.
ACTIVITY_LINE = re.compile(r"(?i)^(the user (?:spent|worked|used|modified|changed)|worked on|worked in|used |modified|changed|accessed|activity|no files|file modifications|"
                           r"research and documentation|significant activity|extended work|initial commit|\d+ meaningful changes|"
                           r"updated documentation files|web research|navigated|worked across|spent |continued work|one file|\d+ files? (?:was|were) changed|"
                           r"null$|none$)")
GENERIC_OBJECT = r"(?:project|app|application|code|files?|docs?|documentation|implementation|permissions|file permissions)"
TRIVIAL_COMMIT = re.compile(r"(?i)^(wip|update|updates|initial commit|first commit|save|sync|backup|merge|cleanup|misc|changes?)\b\.?$|"
                            rf"^(?:update|improve|refactor|normalize|tidy|clean ?up)\s+(?:the\s+)?{GENERIC_OBJECT}(?:\s+(?:and\s+|&\s+)?{GENERIC_OBJECT})*\.?$")
# Assistant replies that are errors or quota notices say nothing about the work.
ASSISTANT_NOISE = re.compile(r"(?i)^(you've hit your|you have hit your|usage limit|rate limit|api error|request failed|interrupted|conversation compacted)")
SOURCE_FOR_KIND = {"work_log": "work_logs", "commit": "git_commits"}


def day(record: dict) -> str:
    return str(record.get("timestamp", ""))[:10]


def content_text(record: dict) -> str:
    """The part of a record that says something about the work, or "" when it is activity only."""
    facts = (record.get("facts") or "").strip()
    if record["kind"] == "work_log":
        names = {facts.splitlines()[0].strip().casefold() if facts else "", str(record.get("project", "")).strip().casefold()}
        lines = [line for line in facts.splitlines()[1:] if line.strip() and not ACTIVITY_LINE.search(line.strip())
                 and line.strip().casefold() not in names]
        if not lines and not record.get("detail"):
            return ""
        lines = [line for line in lines if not line.startswith("Changed ")]
        return "\n".join(lines + ([record["detail"]] if record.get("detail") else [])).strip()
    if record["kind"] == "commit":
        return "" if TRIVIAL_COMMIT.search(facts.splitlines()[0] if facts else "") else facts
    if record["kind"] == "conversation" and ASSISTANT_NOISE.search(facts):
        return ""
    return facts + ("\n" + record["detail"] if record.get("detail") else "")


def telemetry_days(config: dict, since: datetime, runner: Callable = subprocess.run) -> tuple[dict[str, set[str]], str | None]:
    """Distinct active days per project folder name, from Telemetry's public read-only export."""
    lookback = max(1, (datetime.now(timezone.utc) - since).days + 1)
    command = [config["telemetry_command"], "export-social-evidence", "--lookback-days", str(lookback), "--limit", str(config["telemetry_limit"])]
    try:
        result = runner(command, capture_output=True, text=True, timeout=int(config["telemetry_timeout_seconds"]), check=True)
        payload = json.loads(result.stdout)
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise ValueError("invalid export")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {}, f"Telemetry activity unavailable: {type(exc).__name__}"
    days: dict[str, set[str]] = defaultdict(set)
    for row in payload.get("records", []):
        if isinstance(row, dict) and not TELEMETRY_NOISE.search(str(row.get("facts", ""))):
            days[str(row.get("project", "")).casefold()].add(day(row))
    return days, None


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path)).rstrip("/")


class ProjectIndex:
    """Matches evidence to Notion projects by relation id, local directory, folder name, or title."""

    def __init__(self, projects: list[dict]) -> None:
        self.projects = {p["id"]: p for p in projects}
        self.by_id = {p["id"].replace("-", ""): p["id"] for p in projects}
        self.dirs: list[tuple[str, str]] = []
        self.names: dict[str, str] = {}
        for p in projects:
            roots = [p.get("local_directory", "")] + [r.strip() for r in re.split(r"[\n,]", p.get("repo_roots", "")) if r.strip()]
            for root in filter(None, roots):
                self.dirs.append((_real(root), p["id"]))
                self.names.setdefault(Path(root).name.casefold(), p["id"])
        for p in projects:
            self.names.setdefault(p["title"].casefold(), p["id"])
        self.dirs.sort(key=lambda item: -len(item[0]))

    def match(self, record: dict) -> str | None:
        for pid in record.get("project_ids") or []:
            if pid.replace("-", "") in self.by_id:
                return self.by_id[pid.replace("-", "")]
        if record.get("local_path"):
            path = _real(record["local_path"])
            for root, pid in self.dirs:
                if path == root or path.startswith(root + "/"):
                    return pid
        return self.names.get(str(record.get("project", "")).casefold())


def covering_article(project: dict, articles: list[dict]) -> dict | None:
    """The newest existing article about this project (linked by relation, or naming it in the title)."""
    title = project["title"].casefold()
    found = [a for a in articles if project["id"] in a.get("project_ids", [])
             or (len(title) >= 4 and re.search(rf"(?<!\w){re.escape(title)}(?!\w)", a.get("title", "").casefold()))]
    return max(found, key=lambda a: a.get("date") or "", default=None)


def candidates(records: list[dict], projects: list[dict], telemetry: dict[str, set[str]], articles: list[dict],
               config: dict) -> tuple[list[dict], list[dict]]:
    """Projects whose activity recurs over several days, ranked; and the projects skipped with reasons."""
    index = ProjectIndex(projects)
    grouped: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        pid = index.match(record)
        if pid:
            grouped[pid].append(record)
    for name, days in telemetry.items():
        pid = index.names.get(name)
        if pid:
            grouped.setdefault(pid, [])
    result, skipped = [], []
    for pid, rows in grouped.items():
        project = index.projects[pid]
        folder = Path(project.get("local_directory") or project["title"]).name.casefold()
        tdays = telemetry.get(folder, set()) | telemetry.get(project["title"].casefold(), set())
        covered = covering_article(project, articles)
        since = (covered or {}).get("date") or ""
        content = [r for r in rows if content_text(r) and day(r) > since[:10]]
        all_days = {day(r) for r in rows} | tdays
        content_days = {day(r) for r in content}
        span = (date.fromisoformat(max(all_days)) - date.fromisoformat(min(all_days))).days if all_days else 0
        activity = {"days": len(all_days), "span_days": span, "telemetry_days": len(tdays),
                    "work_logs": sum(r["kind"] == "work_log" for r in rows), "commits": sum(r["kind"] == "commit" for r in rows),
                    "conversations": sum(r["kind"] == "conversation" for r in rows)}
        reason = None
        if len(all_days) < int(config["idea_min_days"]) or span < int(config["idea_min_span_days"]):
            reason = f"active on {len(all_days)} day(s) over {span} day(s)"
        elif len(content) < int(config["idea_min_content_records"]) or len(content_days) < 2:
            reason = ("only activity counts since " + covered["title"] if covered else "the logs record activity but not what was done")
        if reason:
            if len(all_days) >= 2:  # one-off activity is not worth explaining
                skipped.append({"project": project["title"], "reason": reason})
            continue
        score = len(all_days) + 0.5 * min(len(tdays), 10) + 0.25 * min(len(content), 16) + 2 * bool(project.get("one_liner") or project.get("summary"))
        result.append({"project": project, "records": content, "activity": activity, "score": round(score, 2),
                       "covered_by": covered["title"] if covered else None, "covered_on": since[:10] or None,
                       "first_date": min(content_days), "last_date": max(content_days)})
    result.sort(key=lambda c: (-c["score"], c["project"]["title"]))
    return result, skipped


def spread(records: list[dict], limit: int) -> list[dict]:
    """Up to `limit` records taken round-robin across days, so every period of the work is represented."""
    by_day: dict[str, list[dict]] = defaultdict(list)
    for record in sorted(records, key=lambda r: r["timestamp"], reverse=True):
        by_day[day(record)].append(record)
    chosen, days = [], sorted(by_day)
    while len(chosen) < limit and any(by_day.values()):
        for d in days:
            if by_day[d] and len(chosen) < limit:
                chosen.append(by_day[d].pop(0))
    return sorted(chosen, key=lambda r: r["timestamp"])


def model_context(candidate: dict, limit: int) -> tuple[dict, dict[str, dict]]:
    chosen = spread(candidate["records"], limit)
    evidence = {f"E{i}": r for i, r in enumerate(chosen, start=1)}
    project = candidate["project"]
    info = {k: project.get(k, "") for k in ("one_liner", "summary") if project.get(k)}
    if info:
        evidence["PROJECT"] = {"id": f"project:{project['id']}", "kind": "project_info", "strength": "documented",
                               "timestamp": candidate["last_date"], "facts": "\n".join(info.values()), "detail": ""}
    context = {"project": project["title"], "already_written_about": candidate["covered_by"],
               "evidence": [{"id": alias, "date": day(r), "kind": r["kind"], "strength": r.get("strength", ""),
                             "facts": content_text(r)[:320] if r["kind"] != "project_info" else r["facts"][:600],
                             } for alias, r in evidence.items()]}
    return context, evidence


def validate_ideas(raw: dict, evidence: dict[str, dict], existing_titles: list[str], similarity, warnings: list[str]) -> list[dict]:
    ideas = raw.get("ideas")
    if not isinstance(ideas, list):
        raise ValidationError("ideas must be a list")
    valid = []
    for idea in ideas[:2]:
        title, angle = str(idea.get("title", "")).strip(), str(idea.get("angle", "")).strip()
        if not 8 <= len(title) <= 120 or BANNED.search(title) or INSTRUCTION.search(title):
            raise ValidationError(f"Idea title {title!r} is too short, too long, or generic")
        if not 40 <= len(angle) <= 500 or BANNED.search(angle) or INSTRUCTION.search(angle):
            raise ValidationError(f"The angle for {title!r} must be 40-500 characters of plain description"
                                  + (f" (it uses {BANNED.search(angle).group(0)!r})" if BANNED.search(angle) else ""))
        if idea.get("article_type") not in ARTICLE_TYPES:
            raise ValidationError(f"Unknown article_type {idea.get('article_type')!r}")
        ids = [e for e in dict.fromkeys(idea.get("evidence_ids") or []) if e in evidence and e != "PROJECT"]
        if len(ids) < 3 or len({day(evidence[e]) for e in ids}) < 2:
            raise ValidationError(f"{title!r} must cite at least 3 evidence ids from at least 2 different dates")
        if any(similarity(title, t) >= 0.7 for t in existing_titles):
            warnings.append(f"Dropped idea {title!r}: too close to an existing article")
            continue
        why = None
        quote, source = str(idea.get("why_quote", "")).strip(), str(idea.get("why_source_id", "")).strip()
        record = evidence.get(source)
        if quote and record:
            # Motivation must be the author's own words: project documentation or their request to an assistant.
            words = record["facts"] if record["kind"] == "project_info" else \
                (record.get("detail", "").removeprefix("Requested: ") if record["kind"] == "conversation" else "")
            if len(quote) >= 20 and quoted_in(quote, words):
                why = {"quote": quote, "source": "project documentation" if record["kind"] == "project_info" else "your request to an AI assistant",
                       "date": day(record)}
        if quote and not why:
            warnings.append(f"Ignored the motivation for {title!r}: it is not a verbatim quote of your own words")
        valid.append({"title": title, "angle": angle, "article_type": idea["article_type"], "evidence_ids": ids, "why": why})
    return valid


def suggest(services: Any, now: datetime, *, lookback_days: int | None = None, limit: int | None = None, use_model: bool = True,
            progress: Callable[[str], None] = lambda s: None) -> dict:
    from social_drafts.logic import digest, similarity

    config = services.config
    lookback = int(lookback_days or config["idea_lookback_days"])
    since = now - timedelta(days=lookback)
    progress("Loading projects and existing articles")
    projects = services.projects()
    articles = services.article_coverage()
    progress(f"Collecting {lookback} days of work logs, commits, and conversations")
    records, warnings = services.activity(since)
    progress("Reading Telemetry activity")
    telemetry, problem = services.telemetry(since)
    warnings += [problem] if problem else []
    found, skipped = candidates(records, projects, telemetry, articles, config)
    existing_titles = [a["title"] for a in articles if a.get("title")]
    ideas = []
    for candidate in found[: int(limit or config["idea_max_projects"])]:
        project = candidate["project"]
        context, evidence = model_context(candidate, int(config["idea_records_per_project"]))
        proposed: list[dict] = []
        declined = ""
        if use_model:
            progress(f"Proposing ideas for {project['title']}")
            problem_text = None
            rich = len(candidate["records"]) >= int(config["idea_medium_min_records"])
            reconsidered = False
            for attempt in range(3):
                try:
                    raw = services.model.ideas({**context, "previous_attempt_problem": problem_text})
                    proposed = validate_ideas(raw, evidence, existing_titles, similarity, warnings)
                    declined = str(raw.get("reason", ""))[:300]
                    if proposed or not rich or reconsidered:
                        break
                    # A well-evidenced project declined for lacking a single storyline can still be an overview; ask once.
                    reconsidered = True
                    problem_text = (f"You declined because: {declined} These records span many sessions, so a project_overview of what was "
                                    "built and where it stands is a valid idea if the records support it. Decline again only if they do not.")
                except ValidationError as exc:
                    problem_text = str(exc)
                    if attempt == 2:
                        warnings.append(f"No usable idea for {project['title']}: {problem_text}")
        if not proposed:
            skipped.append({"project": project["title"], "reason": ("no grounded angle: " + declined if declined else "no grounded angle was proposed")
                            if use_model else "model not used"})
            continue
        for idea in proposed:
            cited = [evidence[e] for e in idea["evidence_ids"]]
            first = min(day(r) for r in cited)
            kinds = {r["kind"] for r in cited} | {r["kind"] for r in candidate["records"]}
            sources = [s for k, s in SOURCE_FOR_KIND.items() if k in kinds]
            sources += sorted({r.get("assistant", "") for r in candidate["records"] if r["kind"] == "conversation"} & {"claude", "codex"})
            ideas.append({
                "key": digest([project["id"], idea["title"].casefold()])[:16],
                "project": {k: project.get(k, "") for k in ("id", "title", "slug", "local_directory", "repo_roots")},
                "title": idea["title"], "angle": idea["angle"], "article_type": idea["article_type"], "why": idea["why"],
                # Thin threads support a short article; asking for more only gets sections left out for lack of evidence.
                "length": "short" if len(candidate["records"]) < int(config["idea_medium_min_records"]) else "medium",
                "evidence": [{"id": r["id"], "date": day(r), "kind": r["kind"], "text": content_text(r)[:240]} for r in cited],
                "evidence_ids": [r["id"] for r in cited],
                "first_date": first, "last_date": max(day(r) for r in cited),
                "lookback_days": min(lookback, (now.date() - date.fromisoformat(first)).days + 1),
                "sources": sources + ["project_info", "published_content"],
                "activity": candidate["activity"], "covered_by": candidate["covered_by"], "covered_on": candidate["covered_on"]})
    return {"status": "ok", "generated_at": now.isoformat(timespec="seconds"), "lookback_days": lookback, "ideas": ideas, "skipped": skipped, "warnings": warnings}
