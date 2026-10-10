"""Production adapters used by the pipeline. Tests substitute fakes for all of these."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .generation import ArticleModel
from .notion import ArticlesDatabase, NotionClient, NotionError, plain
from .pipeline import draft_properties
from .shared import use_social_drafts
from .voice import published_articles, style_examples, style_profile


class Services:
    def __init__(self, config: dict, *, with_model: bool = True) -> None:
        use_social_drafts(config)
        self.config = config
        self.client = NotionClient.from_config(config)
        self.db = ArticlesDatabase(self.client, config)
        self.model = ArticleModel(config) if with_model else None
        self.repo_root = Path(config["repo_root"])

    def notion_read(self, method: str, path: str, payload: dict | None = None) -> dict:
        if method not in ("GET", "POST") or (method == "POST" and not path.endswith("/query")):
            raise ValueError("Evidence collection may only read Notion")
        return self.client.request(method, path, payload)

    def collect(self, request: dict, now: datetime):
        from social_drafts.sources import collect
        config = self.config
        if request.get("idea"):
            # An idea spans weeks; read deeper so its older records are not cut off by the recent-first caps.
            config = {**config, "max_work_logs": 200, "max_conversations": 60, "max_commits_per_repo": 120}
        return collect(request, config, now, self.notion_read, content_type="article")

    def style(self, evidence_text: str):
        from social_drafts.logic import similarity
        articles = published_articles(self.repo_root)
        return style_profile(articles), style_examples(articles, evidence_text, int(self.config["style_excerpt_words"]), similarity)

    def projects(self) -> list[dict]:
        rows = self.client.query(self.client.data_source(self.config["projects_database_id"]))
        result = []
        for page in rows:
            p = page.get("properties", {})
            title = next((plain(v) for v in p.values() if v.get("type") == "title"), "").strip()
            if title:
                result.append({"id": page["id"], "title": title, "slug": plain(p.get("project slug")), "local_directory": plain(p.get("Local Directory")),
                               "repo_roots": plain(p.get("repo roots")), "one_liner": plain(p.get("one liner")), "summary": plain(p.get("summary"))})
        return result

    def article_coverage(self) -> list[dict]:
        """Existing articles with their project links and dates, so ideas can skip stories already told."""
        rows = [{"title": r.title, "project_ids": r.project_ids, "date": (r.post_on or r.last_edited_time)[:10]} for r in self.db.all_rows() if r.title]
        rows += [{"title": a.title, "project_ids": [], "date": str(a.raw_frontmatter.get("publishedAt", ""))[:10]}
                 for a in published_articles(self.repo_root)]
        return rows

    def activity(self, since: datetime) -> tuple[list[dict], list[str]]:
        """Read-only evidence from every project over the idea window."""
        from social_drafts.sources import collect_claude, collect_codex, collect_git, collect_work_logs
        wide = {**self.config, "max_work_logs": 500, "max_notion_pages": 30, "max_conversations": 500, "max_commits_per_repo": 200}
        records, warnings = [], []
        for label, collect in (("Work logs", lambda: collect_work_logs(self.notion_read, wide, since, None)),
                               ("Git commits", lambda: collect_git(wide, since, None)),
                               ("Claude conversations", lambda: collect_claude(wide, since, None)),
                               ("Codex conversations", lambda: collect_codex(wide, since, None))):
            try:
                records += collect()
            except Exception as exc:
                warnings.append(f"{label} unavailable: {type(exc).__name__}")
        return records, warnings

    def telemetry(self, since: datetime):
        from .ideas import telemetry_days
        return telemetry_days(self.config, since)

    def existing_articles(self) -> list[dict]:
        rows = [{"title": r.title, "summary": r.summary} for r in self.db.all_rows() if r.title]
        from publish.discover import discover_articles
        rows += [{"title": a.title, "summary": a.summary, "body": a.body} for a in discover_articles(self.repo_root)]
        return rows

    def find_created(self, title: str) -> str | None:
        since = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        rows = self.client.query(self.db.source, {"filter": {"and": [
            {"property": self.db.schema["title"], "title": {"equals": title}},
            {"timestamp": "created_time", "created_time": {"on_or_after": since}}]}})
        return rows[0]["id"] if len(rows) == 1 else None

    def create_draft(self, *, title: str, summary: str, tags: list[str], project_ids: list[str], body: str) -> dict:
        properties = draft_properties(self.db, title=title, summary=summary, tags=tags, project_ids=project_ids)
        return self.client.request("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": self.db.source},
                                                      "properties": properties, "markdown": body}, safe_retry=False)

    def _children(self, block_id: str) -> list[dict]:
        rows, cursor = [], None
        while True:
            path = f"/blocks/{block_id}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else "")
            data = self.client.request("GET", path)
            rows.extend(data.get("results", []))
            if not data.get("has_more"):
                return rows
            cursor = data.get("next_cursor")

    def attach_images(self, page_id: str, images: dict[str, dict], cover: dict | None) -> list[str]:
        warnings: list[str] = []
        blocks = {}
        for block in self._children(page_id):
            if block.get("type") == "paragraph":
                text = "".join(t.get("plain_text", "") for t in block["paragraph"].get("rich_text", [])).strip()
                if text.startswith("[[image:") and text.endswith("]]"):
                    blocks[text[8:-2]] = block["id"]
        for number, record in images.items():
            try:
                upload = self.client.upload_file(Path(record["local_path"]))
                caption = record.get("relative_path", "")
                image = {"type": "image", "image": {"type": "file_upload", "file_upload": {"id": upload},
                                                    "caption": [{"type": "text", "text": {"content": Path(caption).stem.replace('_', ' ')[:200]}}]}}
                anchor = blocks.get(number)
                payload: dict[str, Any] = {"children": [image]}
                if anchor:
                    payload["position"] = {"type": "after_block", "after_block": {"id": anchor}}
                self.client.request("PATCH", f"/blocks/{page_id}/children", payload, safe_retry=False)
                if anchor:
                    self.client.request("DELETE", f"/blocks/{anchor}", safe_retry=True)
            except Exception as exc:  # The unresolved placeholder blocks approval until fixed.
                warnings.append(f"Image {number} could not be attached ({type(exc).__name__}); remove its [[image:{number}]] placeholder or add the image in Notion.")
        if cover:
            try:
                upload = self.client.upload_file(Path(cover["local_path"]))
                self.client.update(page_id, {self.db.schema["cover"]: {"files": [{"type": "file_upload", "file_upload": {"id": upload},
                                                                                  "name": Path(cover["local_path"]).name}]}})
            except Exception as exc:
                warnings.append(f"The suggested cover image could not be uploaded ({type(exc).__name__}).")
        return warnings

    def verify_draft(self, page_id: str) -> None:
        page = self.client.page(page_id)
        props = page.get("properties", {})
        schema = self.db.schema
        if plain(props.get(schema["status"], {})) != "draft" or plain(props.get(schema["approval"], {})) or \
                props.get(schema["posted"], {}).get("checkbox"):
            raise NotionError("Created article draft failed read-back verification (it must be an unapproved draft)")


class SandboxServices(Services):
    """The full generation pipeline against real (read-only) evidence, for testing with simulated author notes.

    Drafts go to a local folder instead of Notion, every Notion write is refused, and images are not uploaded,
    so simulated input can never become evidence, a Notion page, or anything the publisher sees.
    """

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.directory = Path(config["state_directory"]) / "sandbox" / "drafts"
        self.directory.mkdir(parents=True, exist_ok=True)
        real = self.client.request

        def read_only(method: str, path: str, payload: dict | None = None, **kwargs):
            if method == "GET" or (method == "POST" and path.endswith("/query")):
                return real(method, path, payload, **kwargs)
            raise PermissionError(f"Sandbox runs never write to Notion ({method} {path})")
        self.client.request = read_only

    def find_created(self, title: str) -> str | None:
        for path in self.directory.glob("*.json"):
            if json.loads(path.read_text(encoding="utf-8")).get("title") == title:
                return path.stem
        return None

    def create_draft(self, *, title: str, summary: str, tags: list[str], project_ids: list[str], body: str) -> dict:
        properties = draft_properties(self.db, title=title, summary=summary, tags=tags, project_ids=project_ids)
        page_id = "sandbox-" + uuid.uuid4().hex[:12]
        path = self.directory / f"{page_id}.json"
        path.write_text(json.dumps({"id": page_id, "title": title, "summary": summary, "tags": tags, "properties": properties, "body": body,
                                    "created_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"id": page_id, "url": str(path)}

    def attach_images(self, page_id: str, images: dict[str, dict], cover: dict | None) -> list[str]:
        return ["Sandbox run: images were not uploaded."] if images or cover else []

    def verify_draft(self, page_id: str) -> None:
        props = json.loads((self.directory / f"{page_id}.json").read_text(encoding="utf-8"))["properties"]
        schema = self.db.schema

        def value(role: str):
            prop = props.get(schema.names.get(role, ""), {})
            for kind in ("status", "select"):
                if prop.get(kind):
                    return prop[kind].get("name")
            if "rich_text" in prop:
                return "".join(part["text"]["content"] for part in prop["rich_text"])
            return prop.get("checkbox")
        if value("status") != "draft" or value("approval") or value("posted"):
            raise NotionError("Sandbox draft failed verification (it must be an unapproved draft)")
