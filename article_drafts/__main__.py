"""Article Drafts command line. Every command prints one JSON object on stdout.

    python -m article_drafts generate --request request.json [--dry-run]
    python -m article_drafts availability --request request.json
    python -m article_drafts ideas [--lookback-days N] [--limit N] [--no-model] [--cached]
    python -m article_drafts digest  --page-id <id>
    python -m article_drafts approve --page-id <id> --review-digest <sha256>
    python -m article_drafts revoke  --page-id <id>
    python -m article_drafts sync [--dry-run]
    python -m article_drafts publish-status [--dry-run] [--no-fetch]
    python -m article_drafts ensure-schema [--dry-run]

Progress for `generate` is written to stderr as JSON lines. None of these
commands publishes anything; publication stays with `python -m publish`.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .config import load_config

REFUSED = 3


def result_text(value: dict) -> str:
    # Evidence can carry lone surrogates from transcripts; replace them so the line is always valid UTF-8.
    return json.dumps(value, ensure_ascii=False, default=str).encode("utf-8", "replace").decode("utf-8")


def emit(value: dict, result_file: str | None = None) -> None:
    text = result_text(value)
    if result_file:
        # The job runner reads this copy if stdout cannot be parsed.
        Path(result_file).write_text(text + "\n", encoding="utf-8")
    sys.stdout.buffer.write(text.encode("utf-8") + b"\n")
    sys.stdout.flush()


def progress(stage: str) -> None:
    print(json.dumps({"progress": stage}), file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="article_drafts", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["generate", "availability", "ideas", "digest", "approve", "revoke", "sync", "publish-status", "ensure-schema"])
    parser.add_argument("--config")
    parser.add_argument("--request")
    parser.add_argument("--page-id")
    parser.add_argument("--review-digest", default="")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--lookback-days", type=int)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--no-model", action="store_true", help="ideas: list qualifying projects without proposing angles")
    parser.add_argument("--cached", action="store_true", help="ideas: print the last saved suggestions without collecting")
    parser.add_argument("--no-fetch", action="store_true", help="publish-status: read the local checkout instead of fetching origin")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    try:
        if args.command == "availability":
            return availability(config, args)
        if args.command == "generate":
            return generate(config, args)
        if args.command == "ideas":
            return ideas(config, args)
        from .services import Services
        services = Services(config, with_model=False)
        db = services.db
        if args.command in ("digest", "approve", "revoke") and not args.page_id:
            parser.error("--page-id is required")
        if args.command == "digest":
            from .approve import describe
            emit({"status": "ok", **describe(db, args.page_id)})
        elif args.command == "approve":
            from .approve import ApprovalRefused, approve
            try:
                emit({"status": "ok", **approve(db, args.page_id, args.review_digest)})
            except ApprovalRefused as exc:
                emit({"status": "refused", "code": exc.code, "reason": str(exc)})
                return REFUSED
        elif args.command == "revoke":
            from .approve import revoke
            emit({"status": "ok", **revoke(db, args.page_id)})
        elif args.command == "ensure-schema":
            emit({"status": "ok", **db.ensure_schema(dry_run=args.dry_run)})
        elif args.command == "sync":
            from .sync import Syncer
            results = Syncer(db, config, dry_run=args.dry_run).run()
            emit({"status": "ok", "dry_run": args.dry_run, "results": results})
            return 0 if not any(r["action"] in ("conflict", "error") for r in results) else REFUSED
        elif args.command == "publish-status":
            from .publish_status import RepoSnapshot, refresh
            snapshot = RepoSnapshot(Path(config["repo_root"]), fetch=not args.no_fetch)
            emit({"status": "ok", "dry_run": args.dry_run, "results": refresh(db, Path(config["repo_root"]), dry_run=args.dry_run, snapshot=snapshot)})
        return 0
    except BlockingIOError:
        emit({"status": "deferred", "reason": "Another article job is running. Try again when it finishes."})
        return 2
    except Exception as exc:
        emit({"status": "error", "code": type(exc).__name__, "reason": str(exc)[:500]})
        return 2


def load_request(path: str | None) -> dict:
    if not path:
        raise ValueError("--request is required")
    request = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(request, dict):
        raise ValueError("The request must be a JSON object")
    return request


def availability(config: dict, args) -> int:
    from .shared import use_social_drafts
    use_social_drafts(config)
    from dotenv import dotenv_values
    from social_drafts.sources import Project, availability as source_availability
    request = load_request(args.request) if args.request else {}
    project = Project.from_request(request.get("project"))
    has_token = bool(dotenv_values(config["notion_env_path"]).get("NOTION_TOKEN"))
    result = source_availability(config, project, content_type="article", notion_available=has_token)
    from .voice import published_articles
    count = len(published_articles(Path(config["repo_root"])))
    result["published_content"] = {"available": count > 0, "reason": "" if count else "No published articles were found in the Articles repository."}
    emit({"status": "ok", "sources": result})
    return 0


def ideas(config: dict, args) -> int:
    """Suggestions are saved locally only; they never touch Notion."""
    path = Path(config["state_directory"]) / "ideas.json"
    if args.cached:
        emit(json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"status": "ok", "ideas": [], "skipped": [], "warnings": [],
                                                                                     "generated_at": None})
        return 0
    from .ideas import suggest
    from .services import Services
    progress("Connecting to Notion" + ("" if args.no_model else " and LM Studio"))
    services = Services(config, with_model=not args.no_model)
    result = suggest(services, datetime.now().astimezone(), lookback_days=args.lookback_days, limit=args.limit,
                     use_model=not args.no_model, progress=progress)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)
    emit(result)
    return 0


def generate(config: dict, args) -> int:
    from .journal import Journal
    from .pipeline import generate as run
    from .services import Services
    from .services import SandboxServices
    request = load_request(args.request)
    dry = args.dry_run or bool(request.get("dry_run"))
    # Sandbox: real evidence and model, local drafts, no Notion writes. Used to test with simulated author notes.
    sandbox = bool(request.get("sandbox"))
    journal = Journal(Path(config["state_directory"]) / "sandbox" if sandbox else config["state_directory"], dry_run=dry)
    try:
        progress("Connecting to Notion and LM Studio" + (" (sandbox: nothing is written to Notion)" if sandbox else ""))
        services = SandboxServices(config) if sandbox else Services(config)
        report = run(request, services, journal, datetime.now().astimezone(), dry_run=dry, progress=progress)
        report["sandbox"] = sandbox
        path = journal.report(report, "last-generate-dry-run.json" if dry else "last-generate.json")
    finally:
        journal.close()
    summary = {k: report.get(k) for k in ("status", "reason", "page_id", "url", "title", "summary", "warnings", "outline", "source_counts",
                                          "skipped_sources", "dry_run", "context_questions", "interpretations", "dropped_sections")}
    if sandbox:
        # Never hand a sandbox id to anything that treats page_id as a Notion page.
        summary.update(sandbox=True, sandbox_draft=summary.pop("url"), page_id=None, body=report.get("body"))
    if dry:
        summary["body"] = report.get("body")
    emit({**summary, "report": path}, result_file=str(Path(args.request).with_suffix(".result.json")))
    return 0 if report["status"] in ("completed", "dry_run", "outline_ready") else REFUSED


if __name__ == "__main__":
    sys.exit(main())
