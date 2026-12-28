"""Offline evidence and voice adapters; optional Notion evidence is explicitly configured."""
from pathlib import Path
from datetime import datetime
import hashlib
from .services import Services
from .shared import use_social_drafts
from .generation import ArticleModel
from .local import LocalStore
from .voice import PREFERRED, published_articles, style_profile, excerpt


class LocalServices(Services):
    def __init__(self, config, *, with_model=True):
        use_social_drafts(config)
        self.config = config
        self.repo_root = Path(config["repo_root"])
        self.model = ArticleModel(config) if with_model else None
        self.client = None
        if config.get("enable_notion_evidence", False):
            from .notion import NotionClient
            self.client = NotionClient.from_config(config)

    def collect(self, request, now):
        from social_drafts.sources import collect, redact
        from .pipeline import code_excerpts
        rows, report = collect(request, self.config, now, self.notion_read if self.client else None, content_type="article")
        if (request.get("article_options") or {}).get("include_code"):
            rows += code_excerpts(rows, redact)
        # Additional author-selected local context files are bounded and redacted.
        for raw in request.get("context_files", [])[:20]:
            path = Path(raw).expanduser().resolve()
            from .pipeline import SECRET_FILE
            if SECRET_FILE.search(str(path)) or not path.is_file() or path.stat().st_size > 200_000:
                report["warnings"].append(f"Skipped unavailable or unsafe context file: {path.name}")
                continue
            try:
                text = redact(path.read_text(encoding="utf-8"), 24000)
            except (OSError, UnicodeDecodeError):
                report["warnings"].append(f"Cannot read context file: {path.name}")
                continue
            import re
            passages = []
            for part in re.split(r"(?m)(?=^#{1,3} )", text):
                for offset in range(0, len(part), 1200):
                    passage = part[offset:offset + 1200].strip()
                    if passage:
                        passages.append(passage)
            for index, passage in enumerate(passages[:20]):
                rows.append({"id": "file:" + hashlib.sha256((str(path) + ":" + str(index)).encode()).hexdigest()[:16],
                             "kind": "project_info", "strength": "documented", "timestamp": datetime.fromtimestamp(path.stat().st_mtime).isoformat(),
                             "facts": passage[:1000], "detail": passage[1000:1200], "project": path.parent.name,
                             "local_path": str(path), "source_name": path.name, "passage": index + 1})
            if len(passages) > 20:
                report["warnings"].append(f"Only the first 20 passages of {path.name} are available; attach a smaller focused excerpt for more")

        return rows, report

    def voice_catalog(self):
        root = Path(self.config.get("voice_repo_root") or self.repo_root)
        return [{"slug": a.slug, "title": a.title, "preferred": a.slug in PREFERRED,
                 "excerpt": excerpt(a, 320), "profile": style_profile([a]), "path": str(a.index_path)} for a in published_articles(root)]

    def projects(self):
        import yaml
        root = Path(self.config["projects_root"])
        result = []
        for folder in sorted(root.iterdir()) if root.is_dir() else []:
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            meta = {}
            try:
                meta = yaml.safe_load((folder / ".metadata.yml").read_text()) or {}
            except (OSError, ValueError, yaml.YAMLError):
                pass
            result.append({"id": str(meta.get("notion_page_id") or meta.get("page_id") or "project:" + folder.name),
                           "title": folder.name, "slug": folder.name.lower().replace(" ", "-"), "local_directory": str(folder),
                           "repo_roots": str(folder), "summary": "", "one_liner": ""})
        return result

    def article_coverage(self):
        return [{"title": a["title"], "project_ids": a["projects"], "date": a["published_at"][:10]}
                for a in LocalStore(self.config).list()["articles"]]

    def activity(self, since):
        from social_drafts.sources import collect_git, collect_claude, collect_codex
        records, warnings = [], []
        for name, fn in (("Git", collect_git), ("Claude", collect_claude), ("Codex", collect_codex)):
            try:
                records += fn(self.config, since, None)
            except Exception as exc:
                warnings.append(f"{name}: {type(exc).__name__}")
        return records, warnings

    def telemetry(self, since):
        return {}, None  # Local collectors supply activity; no external automation is required.

    def existing_articles(self):
        return LocalStore(self.config).list()["articles"]
