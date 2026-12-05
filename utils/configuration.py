from __future__ import annotations
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "server_layout.json"

def load_layout() -> dict[str, Any]:
    with CONFIG_PATH.open(encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data.get("categories"), list) or not isinstance(data.get("roles"), list):
        raise ValueError("Layout must contain categories and roles arrays.")
    if data.get("permissions", {}).get("never_grant_administrator") is not True:
        raise ValueError("Administrator permission grants are prohibited.")
    for category in data["categories"]:
        for channel in category.get("channels", []):
            if channel.get("type") not in {"text", "voice"}:
                raise ValueError(f"Unsupported channel type: {channel.get('type')}")
    return data
