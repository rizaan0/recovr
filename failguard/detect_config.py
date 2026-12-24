"""Load Phase 3 detector settings. Thresholds are configuration, not labels."""

from __future__ import annotations

from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).with_name("detect.yaml")


def load_config(path: Path | None = None) -> dict:
    payload = yaml.safe_load((path or CONFIG_PATH).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("detector config must be a mapping")
    return payload
