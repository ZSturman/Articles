"""Reuse proven Social Drafts components (evidence collectors, LM Studio client,
strict JSON parsing, similarity) instead of maintaining a second copy."""
from __future__ import annotations

import sys
from pathlib import Path


def use_social_drafts(config: dict) -> None:
    src = Path(config["social_drafts_src"])
    if not (src / "social_drafts" / "sources.py").is_file():
        raise RuntimeError(f"Social Drafts package not found at {src}; set social_drafts_src")
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
