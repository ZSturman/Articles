"""Publish state tracking via .publish-state.json."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path


STATE_FILE = ".publish-state.json"


class PublishState:
    """Manages the .publish-state.json file that tracks what has been published."""

    def __init__(self, repo_root: Path):
        self.path = repo_root / STATE_FILE
        self._data: dict = {}
        self.load()

    def load(self):
        if self.path.exists():
            # An unreadable file must stop the run. Treating it as empty would make
            # every published article look new and create duplicates.
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                raise RuntimeError(f"Cannot read {self.path}; refusing to continue without publish state: {exc}") from exc
            if not isinstance(self._data, dict):
                raise RuntimeError(f"{self.path} is not a JSON object; refusing to continue")
        else:
            self._data = {}

    def save(self):
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(self._data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temp, self.path)

    def content_hash(self, index_path: Path) -> str:
        """SHA-256 hash of the full index.md file contents."""
        content = index_path.read_bytes()
        return hashlib.sha256(content).hexdigest()

    def is_published(self, slug: str, platform: str) -> bool:
        """Check if an article has ever been published to a platform."""
        return platform in self._data.get(slug, {})

    def is_published_anywhere(self, slug: str) -> bool:
        """Check if an article has any recorded platform publish."""
        return any(key != "content_hash" for key in self._data.get(slug, {}))

    def needs_update(self, slug: str, current_hash: str, platform: str | None = None) -> bool:
        """Check if the content changed since the last publish, per platform when recorded."""
        entry = self._data.get(slug, {})
        stored = entry.get(platform or "", {}).get("content_hash") or entry.get("content_hash", "")
        return stored != current_hash

    def get_platform_id(self, slug: str, platform: str) -> str | None:
        """Get the stored platform-specific ID for a published article."""
        return self._data.get(slug, {}).get(platform, {}).get("id")

    def get_platform_url(self, slug: str, platform: str) -> str | None:
        """Get the stored platform URL for a published article."""
        return self._data.get(slug, {}).get(platform, {}).get("url")

    def record_publish(self, slug: str, platform: str, post_id: str, url: str, content_hash: str):
        """Record a successful publish or update."""
        entry = self._data.setdefault(slug, {})
        # Pin other platforms to the version they last received before moving the shared hash.
        for name, record in entry.items():
            if name not in ("content_hash", platform) and "content_hash" not in record and entry.get("content_hash"):
                record["content_hash"] = entry["content_hash"]
        now = datetime.now(timezone.utc).isoformat()
        previous = entry.get(platform, {})
        entry["content_hash"] = content_hash
        entry[platform] = {
            "id": post_id,
            "url": url,
            "content_hash": content_hash,
            "published_at": previous.get("published_at", now),
        }
        if previous:
            entry[platform]["updated_at"] = now

    def all_slugs(self) -> list[str]:
        """Return all slugs that have any publish state."""
        return list(self._data.keys())
