"""Article Drafts command line. Every command prints one JSON object on stdout.

    python -m article_drafts workspace --request action.json
    python -m article_drafts generate --request phase.json
    python -m article_drafts availability --request request.json
    python -m article_drafts ideas [--lookback-days N] [--limit N] [--no-model] [--cached]
    python -m article_drafts migrate-notion

workspace: local list/get/context/edit/phase approval/final approval/archive/release.
generate: the same phase request interface for the Hammerspoon background runner.
Legacy Notion digest/approve/revoke/ensure-schema commands remain for compatibility.
Legacy sync/publish-status are safe no-ops after the local cutover.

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
    parser.add_argument("command", choices=["generate", "availability", "ideas", "digest", "approve", "revoke", "sync", "publish-status", "ensure-schema", "workspace", "migrate-notion"])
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
        if args.command == "workspace":
            from .editor import Editor
            emit(Editor(config, progress=progress).run(load_request(args.request)))
            return 0
        if args.command == "migrate-notion":
            from .migration import migrate
            emit(migrate(config))
            return 0
        if args.command in ("sync", "publish-status"):
            # Legacy timers are safe no-ops after the local cutover; never push or publish.
            emit({"status": "ok", "results": [], "local_workspace": True})
            return 0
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
    has_token = config.get("enable_notion_evidence", False) and bool(dotenv_values(config["notion_env_path"]).get("NOTION_TOKEN"))
    result = source_availability(config, project, content_type="article", notion_available=has_token)
    if not config.get("enable_notion_evidence", False):
        result["work_logs"] = {"available": False, "reason": "Optional online Work Logs are disabled. Local evidence works offline."}
    if project is None:
        result["project_info"]["reason"] = "Choose a project to include its local README and documentation."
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
    from .local_services import LocalServices
    progress("Reading local project activity" + ("" if args.no_model else " and LM Studio"))
    services = LocalServices(config, with_model=not args.no_model)
    result = suggest(services, datetime.now().astimezone(), lookback_days=args.lookback_days, limit=args.limit,
                     use_model=not args.no_model, progress=progress)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    temporary.replace(path)
    emit(result)
    return 0


def generate(config: dict, args) -> int:
    from .editor import Editor
    request = load_request(args.request)
    if args.dry_run or request.get("dry_run"):
        emit({"status": "refused", "code": "local_dry_run", "reason": "Local editorial phases save checkpoints. Use an isolated repo_root configuration for a disposable run; no changes were made."})
        return REFUSED
    report = Editor(config, progress=progress).run(request)
    emit(report, result_file=str(Path(args.request).with_suffix(".result.json")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
