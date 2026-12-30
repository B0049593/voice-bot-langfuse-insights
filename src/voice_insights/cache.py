"""Local JSON snapshot cache for fetched Langfuse call datasets."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class DatasetCache:
    """Stores raw Langfuse datasets locally so reports can be iterated offline."""

    def __init__(self, base_dir: Path | str = "data") -> None:
        self.cache_dir = Path(base_dir) / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def latest_path(self) -> Path:
        return self.cache_dir / "latest.json"

    def save(self, dataset: dict[str, Any], label: str | None = None) -> Path:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        suffix = f"_{label}" if label else ""
        snapshot_path = self.cache_dir / f"langfuse_snapshot_{timestamp}{suffix}.json"

        payload = {
            "cached_at": datetime.now(timezone.utc).isoformat(),
            **dataset,
        }
        serialized = json.dumps(payload, indent=2, default=str)
        snapshot_path.write_text(serialized, encoding="utf-8")
        self.latest_path.write_text(serialized, encoding="utf-8")
        return snapshot_path

    def load_latest(self) -> dict[str, Any]:
        if not self.latest_path.exists():
            raise FileNotFoundError(
                f"No cached Langfuse dataset found at {self.latest_path}. "
                "Run `voice-insights sync --days 7` first."
            )
        return json.loads(self.latest_path.read_text(encoding="utf-8"))

    def load(self, path: Path | str) -> dict[str, Any]:
        file_path = Path(path)
        if not file_path.exists():
            raise FileNotFoundError(f"Cache file not found: {file_path}")
        return json.loads(file_path.read_text(encoding="utf-8"))
