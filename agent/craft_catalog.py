from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent.craft_service import DEPARTMENTS, PROJECT_ROOT


CATALOG_PATH = PROJECT_ROOT / "config" / "craft_catalog.json"
PROFIT_PLAN_PATH = PROJECT_ROOT / "config" / "profit_plan.json"


def _normalize_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    name = str(raw.get("name") or raw.get("game_name") or "").strip()
    if not name:
        return None
    try:
        level = int(raw.get("required_level") or 1)
    except (TypeError, ValueError):
        level = 1
    try:
        pph = float(raw.get("profit_per_hour") or 0)
    except (TypeError, ValueError):
        pph = 0.0
    return {
        "name": name,
        "required_level": max(1, min(3, level)),
        "period": str(raw.get("period") or ""),
        "profit_per_hour": pph,
        "estimated_profit": float(raw.get("estimated_profit") or 0),
    }


def load_craft_catalog(path: Path = CATALOG_PATH) -> dict[str, list[dict[str, Any]]]:
    """读取按部门分组的全量制造目录；失败时退回在线收益缓存中的 Top 候选。"""
    result: dict[str, list[dict[str, Any]]] = {dep: [] for dep in DEPARTMENTS}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            deps = data.get("departments") if isinstance(data, dict) else None
            if isinstance(deps, dict):
                for dep in DEPARTMENTS:
                    items: list[dict[str, Any]] = []
                    seen: set[str] = set()
                    for raw in deps.get(dep) or []:
                        item = _normalize_item(raw)
                        if item and item["name"] not in seen:
                            seen.add(item["name"])
                            items.append(item)
                    result[dep] = items
                if any(result.values()):
                    return result
        except Exception:
            pass

    if PROFIT_PLAN_PATH.is_file():
        try:
            plan = json.loads(PROFIT_PLAN_PATH.read_text(encoding="utf-8"))
            deps = plan.get("departments") if isinstance(plan, dict) else None
            if isinstance(deps, dict):
                for dep in DEPARTMENTS:
                    items = []
                    seen = set()
                    for raw in deps.get(dep) or []:
                        item = _normalize_item(raw)
                        if item and item["name"] not in seen:
                            seen.add(item["name"])
                            items.append(item)
                    result[dep] = items
        except Exception:
            pass
    return result


def items_for_level(
    catalog: dict[str, list[dict[str, Any]]],
    dep: str,
    level: int,
) -> list[dict[str, Any]]:
    """返回某制造台在当前等级下可解锁的物品，按每小时利润从高到低排序。"""
    target = max(1, min(3, int(level or 1)))
    items = [
        item
        for item in (catalog.get(dep) or [])
        if int(item.get("required_level") or 1) <= target
    ]
    items.sort(
        key=lambda x: (
            -float(x.get("profit_per_hour") or 0),
            int(x.get("required_level") or 1),
            str(x.get("name") or ""),
        )
    )
    return items
