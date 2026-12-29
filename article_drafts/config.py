"""Configuration. Private IDs and paths are blank here; the JSON file supplies them and can override any key."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home()
DEFAULT_CONFIG_PATH = HOME / "Library/Application Support/Content Jobs/article_drafts.json"

DEFAULTS: dict[str, Any] = {
    "repo_root": str(REPO_ROOT),
    # An existing .env holding the Notion integration token.
    "notion_env_path": "",
    "articles_database_id": "",
    "projects_database_id": "",
    "work_log_database_id": "",
    "social_drafts_src": "",
    "state_directory": str(HOME / "Library/Application Support/Content Jobs/article-drafts"),
    "projects_root": str(REPO_ROOT.parent),
    "workspace_root": str(REPO_ROOT.parent.parent),
    "lm_studio_endpoint": "http://localhost:1234/v1",
    "lm_studio_model": "google/gemma-4-12b-qat",
    "lm_timeout_seconds": 300,
    "lm_outline_tokens": 1400,
    "lm_section_tokens": 1800,
    "lm_audit_tokens": 700,
    "lm_idea_tokens": 1200,
    "notion_timeout_seconds": 30,
    "manual_lookback_days": 21,
    "max_conversations": 6,
    "max_work_logs": 30,
    "max_images": 8,
    "max_evidence_records": 24,
    "dedup_similarity": 0.62,
    "minimum_evidence_records": 3,
    "minimum_evidence_characters": 500,
    "style_excerpt_words": 420,
    # Idea suggestions: a project qualifies when its activity covers idea_min_days days spread over idea_min_span_days.
    "idea_lookback_days": 60,
    "idea_min_days": 3,
    "idea_min_span_days": 7,
    # Every project that passes the evidence checks is worth asking about; this only bounds a refresh's run time.
    "idea_max_projects": 12,
    "idea_records_per_project": 16,
    "idea_medium_min_records": 10,
    # Fewer substantive records than this could not fill even a short article in testing.
    "idea_min_content_records": 4,
    "telemetry_command": "",
    "telemetry_limit": 30000,
    "telemetry_timeout_seconds": 120,
    "sync_commit": True,
    "sync_push": False,
    # The website's projects.json, used to turn private project IDs into public slugs at release.
    "portfolio_projects_manifest": "",
    "property_map": {},
    "enable_notion_evidence": False,
    "lm_context_tokens": 8192,
    "editor_chunk_words": 350,
    "media_pipeline_root": "",
    "article_media_workflow": "flux2-klein-quality",
    "media_timeout_seconds": 7300,
}


def load_config(path: str | os.PathLike | None = None) -> dict[str, Any]:
    config = dict(DEFAULTS)
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    if target.is_file():
        overrides = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(overrides, dict):
            raise ValueError("article_drafts config must be a JSON object")
        config.update(overrides)
    elif path:
        raise FileNotFoundError(f"Config not found: {target}")
    for key in ("repo_root", "notion_env_path", "social_drafts_src", "state_directory", "projects_root", "workspace_root", "telemetry_command"):
        config[key] = str(Path(os.path.expanduser(str(config[key]))))
    return config
