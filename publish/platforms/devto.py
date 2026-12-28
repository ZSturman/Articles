"""DEV.to publishing client."""

import logging
import re
import time
from urllib.parse import urlsplit

import requests

from .. import config
from ..discover import Article
from . import PlatformClient, PublishResult

logger = logging.getLogger(__name__)

BASE_URL = "https://dev.to/api"
MAX_RETRIES = 3
TIMEOUT = 30


def _title_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").casefold()).strip()


class DevToClient(PlatformClient):
    name = "devto"

    def __init__(self):
        self.api_key = config.DEVTO_API_KEY
        self.session = requests.Session()
        self.session.headers.update({
            "api-key": self.api_key,
            "Accept": "application/vnd.forem.api-v1+json",
            "Content-Type": "application/json",
        })

    def publish(self, article: Article, body: str, tags: list[str], cover_image_url: str) -> PublishResult:
        payload = self._build_payload(article, body, tags, cover_image_url)
        resp = self._request("POST", f"{BASE_URL}/articles", json=payload)
        data = resp.json()
        return PublishResult(
            post_id=str(data["id"]),
            url=data["url"],
            platform=self.name,
        )

    def update(self, article: Article, body: str, tags: list[str], cover_image_url: str, existing_id: str) -> PublishResult:
        payload = self._build_payload(article, body, tags, cover_image_url)
        resp = self._request("PUT", f"{BASE_URL}/articles/{existing_id}", json=payload)
        data = resp.json()
        return PublishResult(
            post_id=str(data["id"]),
            url=data["url"],
            platform=self.name,
        )

    def find_existing(self, article: Article) -> str | None:
        """Look for this article among the account's own posts, drafts included.

        Matches the canonical path (whatever the domain) or the title, so a lost
        state file or an unconfirmed earlier create cannot produce a second post.
        """
        path = urlsplit(article.canonical_url).path.rstrip("/")
        page = 1
        while True:
            posts = self._request("GET", f"{BASE_URL}/articles/me/all", params={"per_page": 100, "page": page}).json()
            for post in posts:
                same_path = path and urlsplit(post.get("canonical_url") or "").path.rstrip("/") == path
                if same_path or _title_key(post.get("title", "")) == _title_key(article.title):
                    return f"{post.get('url')} (id {post.get('id')})"
            if len(posts) < 100:
                return None
            page += 1

    def _build_payload(self, article: Article, body: str, tags: list[str], cover_image_url: str) -> dict:
        payload: dict = {
            "article": {
                "title": article.title,
                "body_markdown": body,
                "published": True,
                "canonical_url": article.canonical_url,
            }
        }
        if article.summary:
            payload["article"]["description"] = article.summary
        if tags:
            payload["article"]["tags"] = tags
        if cover_image_url:
            payload["article"]["main_image"] = cover_image_url
        if article.series:
            payload["article"]["series"] = article.series
        return payload

    def _request(self, method: str, url: str, **kwargs) -> requests.Response:
        for attempt in range(MAX_RETRIES):
            resp = self.session.request(method, url, timeout=TIMEOUT, **kwargs)
            if resp.status_code == 429:
                retry_after = int(resp.headers.get("Retry-After", 2 ** attempt))
                logger.warning("DEV.to rate limited, retrying in %ds", retry_after)
                time.sleep(retry_after)
                continue
            # A create may have succeeded despite a 5xx; retrying it could post twice.
            if resp.status_code >= 500 and method != "POST":
                wait = 2 ** attempt
                logger.warning("DEV.to server error %d, retrying in %ds", resp.status_code, wait)
                time.sleep(wait)
                continue
            if 400 <= resp.status_code < 500:
                logger.debug("DEV.to error response body: %s", resp.text)
            resp.raise_for_status()
            return resp
        if 400 <= resp.status_code < 500:
            logger.debug("DEV.to error response body: %s", resp.text)
        resp.raise_for_status()
        return resp
