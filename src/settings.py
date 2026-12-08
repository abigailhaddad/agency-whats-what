"""One settings object per topic: config/common.yaml plus config/<topic>.yaml, and where that topic's files live."""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TOPICS = ("omb", "acquisition")


class Settings(dict):
    def __init__(self, topic: str, root: Path = ROOT):
        if topic not in TOPICS:
            raise SystemExit(f"unknown topic {topic!r}; one of {', '.join(TOPICS)}")
        common = yaml.safe_load((ROOT / "config" / "common.yaml").read_text(encoding="utf-8"))
        own = yaml.safe_load((ROOT / "config" / f"{topic}.yaml").read_text(encoding="utf-8"))
        super().__init__({**common, **own})
        self["text"] = {**common["text"], **(own.get("text") or {})}
        self.topic, self.root = topic, root

    @property
    def text(self) -> dict:
        return self["text"]

    @property
    def store(self) -> Path:
        return self.root / "data" / self.topic / "items.json"

    @property
    def data(self) -> Path:
        return self.root / "data" / self.topic

    @property
    def digests(self) -> Path:
        return self.root / "digests" / self.topic

    def source(self, source_id: str) -> dict:
        return next((s for s in self["sources"] if s["id"] == source_id), {})
