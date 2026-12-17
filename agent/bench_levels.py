from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.craft_service import DEPARTMENTS, PROJECT_ROOT


BENCH_LEVELS_PATH = PROJECT_ROOT / "config" / "bench_levels.json"
GUI_SETTINGS_PATH = PROJECT_ROOT / "config" / "gui_settings.json"


def load_bench_levels() -> dict[str, int]:
    """读取最近一次自动识别或手动保存的四个制造台等级。"""
    levels: dict[str, int] = {}
    if BENCH_LEVELS_PATH.is_file():
        try:
            data = json.loads(BENCH_LEVELS_PATH.read_text(encoding="utf-8"))
            raw = data.get("levels") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                for dep in DEPARTMENTS:
                    if dep in raw:
                        try:
                            levels[dep] = max(1, min(3, int(raw[dep])))
                        except (TypeError, ValueError):
                            pass
        except Exception:
            pass
    if len(levels) < len(DEPARTMENTS) and GUI_SETTINGS_PATH.is_file():
        try:
            data = json.loads(GUI_SETTINGS_PATH.read_text(encoding="utf-8"))
            raw = data.get("bench_levels") if isinstance(data, dict) else None
            if isinstance(raw, dict):
                for dep in DEPARTMENTS:
                    if dep not in levels and dep in raw:
                        try:
                            levels[dep] = max(1, min(3, int(raw[dep])))
                        except (TypeError, ValueError):
                            pass
        except Exception:
            pass
    return levels


def load_bench_levels_meta() -> dict[str, Any]:
    if not BENCH_LEVELS_PATH.is_file():
        return {}
    try:
        data = json.loads(BENCH_LEVELS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_detected_bench_levels(levels: dict[str, int], *, source: str = "auto") -> dict[str, int]:
    """保存识别结果到 config/bench_levels.json，并同步 gui_settings.json。"""
    clean: dict[str, int] = {}
    for dep in DEPARTMENTS:
        try:
            clean[dep] = max(1, min(3, int(levels.get(dep) or 1)))
        except (TypeError, ValueError):
            clean[dep] = 1
    BENCH_LEVELS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": source,
        "detected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "levels": clean,
    }
    BENCH_LEVELS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if GUI_SETTINGS_PATH.is_file():
        try:
            settings = json.loads(GUI_SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(settings, dict):
                settings["bench_levels"] = clean
                GUI_SETTINGS_PATH.write_text(
                    json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except Exception:
            pass
    return {dep: clean[dep] for dep in DEPARTMENTS}
