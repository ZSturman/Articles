"""Production adapters used by the pipeline. Tests substitute fakes for all of these."""
from __future__ import annotations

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
        return collect(request, self.config, now, self.notion_read, content_type="article")

    def style(self, evidence_text: str):
        from social_drafts.logic import similarity
        articles = published_articles(self.repo_root)
        return style_profile(articles), style_examples(articles, evidence_text, int(self.config["style_excerpt_words"]), similarity)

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
