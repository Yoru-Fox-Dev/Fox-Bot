from __future__ import annotations
from dataclasses import dataclass
from typing import Any

@dataclass(frozen=True)
class Change:
    action: str
    kind: str
    name: str
    detail: str = ""

def build_plan(layout: dict[str, Any], guild: Any | None = None) -> list[Change]:
    if guild is None:
        return [Change("create", "category", c["name"]) for c in layout["categories"]] + [Change("create", x["type"], x["name"], f"category: {c['name']}") for c in layout["categories"] for x in c.get("channels", [])] + [Change("create", "role", r["name"]) for r in layout["roles"]]
    categories = {x.name.casefold(): x for x in guild.categories}
    pools = {"text": {x.name.casefold(): x for x in guild.text_channels}, "voice": {x.name.casefold(): x for x in guild.voice_channels}}
    roles = {x.name.casefold() for x in guild.roles}
    result: list[Change] = []
    for category in layout["categories"]:
        existing_category = categories.get(category["name"].casefold())
        if existing_category is None:
            result.append(Change("create", "category", category["name"]))
        for channel in category.get("channels", []):
            existing = pools[channel["type"]].get(channel["name"].casefold())
            if existing is None:
                result.append(Change("create", channel["type"], channel["name"], f"category: {category['name']}"))
            elif existing_category is not None and getattr(existing, "category", None) != existing_category:
                result.append(Change("review", channel["type"], channel["name"], "channel is in a different category; no move will be made"))
    result.extend(Change("create", "role", r["name"]) for r in layout["roles"] if r["name"].casefold() not in roles)
    return result
