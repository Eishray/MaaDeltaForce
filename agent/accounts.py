from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.craft_service import DEPARTMENTS, PROJECT_ROOT


ACCOUNTS_CONFIG_PATH = PROJECT_ROOT / "config" / "accounts.json"
ACCOUNTS_CACHE_DIR = PROJECT_ROOT / "cloud-shell" / "cache" / "accounts"


def _now_text() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def default_ammo_exchange() -> dict[str, Any]:
    return {
        "pending": False,
        "date": "",
        "created_at": "",
        "min_profit": 10000,
        "targets": [],
        "last_scheduled_date": "",
        "last_done_date": "",
        "last_result": "",
    }


def _normalize_ammo_exchange(raw: Any) -> dict[str, Any]:
    merged = default_ammo_exchange()
    if not isinstance(raw, dict):
        return merged
    merged["pending"] = bool(raw.get("pending", False))
    merged["date"] = str(raw.get("date") or "")
    merged["created_at"] = str(raw.get("created_at") or "")
    merged["last_scheduled_date"] = str(raw.get("last_scheduled_date") or "")
    merged["last_done_date"] = str(raw.get("last_done_date") or "")
    merged["last_result"] = str(raw.get("last_result") or "")
    try:
        merged["min_profit"] = max(0, int(raw.get("min_profit") or 10000))
    except (TypeError, ValueError):
        merged["min_profit"] = 10000
    targets: list[dict[str, Any]] = []
    for row in raw.get("targets") or []:
        if isinstance(row, dict):
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            try:
                profit = float(row.get("profit") or 0)
            except (TypeError, ValueError):
                profit = 0.0
            targets.append({"name": name, "profit": profit})
        elif isinstance(row, str) and row.strip():
            targets.append({"name": row.strip(), "profit": 0.0})
    merged["targets"] = targets
    return merged


_BENCH_STATUSES = {"crafting", "completed", "idle", "stash_full"}


def _normalize_benches(raw: Any) -> dict[str, dict[str, Any]]:
    benches: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return benches
    for dep in DEPARTMENTS:
        item = raw.get(dep)
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "")
        if status not in _BENCH_STATUSES:
            status = ""
        try:
            remaining = max(0, int(item.get("remaining") or 0))
        except (TypeError, ValueError):
            remaining = 0
        try:
            finish_ts = float(item.get("finish_ts") or 0.0)
        except (TypeError, ValueError):
            finish_ts = 0.0
        note = str(item.get("note") or "")
        item_name = str(item.get("item") or "").strip()
        if status or remaining or finish_ts or note or item_name:
            benches[dep] = {
                "status": status,
                "remaining": remaining,
                "finish_ts": finish_ts,
                "note": note,
                "item": item_name,
            }
    return benches


def _normalize_plan_targets(raw: Any) -> dict[str, str]:
    targets: dict[str, str] = {}
    if not isinstance(raw, dict):
        return targets
    for dep in DEPARTMENTS:
        name = str(raw.get(dep) or "").strip()
        if name:
            targets[dep] = name
    return targets


def _normalize_account(raw: dict[str, Any]) -> dict[str, Any] | None:
    account_id = str(raw.get("id") or "").strip()
    if not account_id:
        return None
    levels_raw = raw.get("levels") if isinstance(raw.get("levels"), dict) else {}
    levels: dict[str, int] = {}
    for dep in DEPARTMENTS:
        try:
            levels[dep] = max(1, min(3, int(levels_raw.get(dep) or 1)))
        except (TypeError, ValueError):
            levels[dep] = 1
    queue_raw = raw.get("queue") if isinstance(raw.get("queue"), dict) else {}
    queue: dict[str, list[list[object]]] = {}
    for dep in DEPARTMENTS:
        entries: list[list[object]] = []
        for row in queue_raw.get(dep) or []:
            if isinstance(row, (list, tuple)) and len(row) >= 2:
                name = str(row[0]).strip()
                if not name:
                    continue
                try:
                    qty = int(row[1])
                except (TypeError, ValueError):
                    qty = -1
                entries.append([name, qty])
        queue[dep] = entries
    plan_mode = str(raw.get("plan_mode") or "profit").lower()
    if plan_mode not in ("profit", "queue"):
        plan_mode = "profit"
    timers_raw = raw.get("timers") if isinstance(raw.get("timers"), dict) else {}
    timers: dict[str, int] = {}
    for dep in DEPARTMENTS:
        try:
            timers[dep] = max(0, int(timers_raw.get(dep) or 0))
        except (TypeError, ValueError):
            timers[dep] = 0
    try:
        game_level = max(0, min(100, int(raw.get("game_level") or 0)))
    except (TypeError, ValueError):
        game_level = 0
    return {
        "id": account_id,
        "name": str(raw.get("name") or account_id).strip() or account_id,
        "enabled": bool(raw.get("enabled", True)),
        "game_level": game_level,
        "save_cloud_time_mode": bool(raw.get("save_cloud_time_mode", True)),
        "levels": levels,
        "benches": _normalize_benches(raw.get("benches")),
        "plan_targets": _normalize_plan_targets(raw.get("plan_targets")),
        "ammo_exchange": _normalize_ammo_exchange(raw.get("ammo_exchange")),
        "plan_mode": plan_mode,
        "queue": queue,
        "timers": timers,
        "next_due": str(raw.get("next_due") or ""),
        "created_at": str(raw.get("created_at") or _now_text()),
        "last_login": str(raw.get("last_login") or ""),
        "last_run": str(raw.get("last_run") or ""),
        "last_status": str(raw.get("last_status") or ""),
        "last_message": str(raw.get("last_message") or ""),
        "last_out_dir": str(raw.get("last_out_dir") or ""),
    }


def load_accounts() -> list[dict[str, Any]]:
    if not ACCOUNTS_CONFIG_PATH.is_file():
        return []
    try:
        data = json.loads(ACCOUNTS_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []
    raw_list = data.get("accounts") if isinstance(data, dict) else data
    if not isinstance(raw_list, list):
        return []
    accounts: list[dict[str, Any]] = []
    for raw in raw_list:
        if isinstance(raw, dict):
            item = _normalize_account(raw)
            if item:
                accounts.append(item)
    return accounts


def save_accounts(accounts: list[dict[str, Any]]) -> None:
    ACCOUNTS_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": _now_text(),
        "accounts": accounts,
    }
    ACCOUNTS_CONFIG_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def account_dir(account_id: str) -> Path:
    return ACCOUNTS_CACHE_DIR / account_id


def session_path(account_id: str) -> Path:
    return account_dir(account_id) / "session.b64"


def has_session(account_id: str) -> bool:
    path = session_path(account_id)
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def new_account(name: str) -> dict[str, Any]:
    accounts = load_accounts()
    clean_name = str(name or "").strip() or f"账号 {len(accounts) + 1}"
    account = {
        "id": f"acct-{uuid.uuid4().hex[:8]}",
        "name": clean_name,
        "enabled": True,
        "game_level": 0,
        "save_cloud_time_mode": True,
        "levels": {dep: 1 for dep in DEPARTMENTS},
        "benches": {},
        "plan_targets": {},
        "ammo_exchange": default_ammo_exchange(),
        "plan_mode": "profit",
        "queue": {dep: [] for dep in DEPARTMENTS},
        "timers": {dep: 0 for dep in DEPARTMENTS},
        "next_due": "",
        "created_at": _now_text(),
        "last_login": "",
        "last_run": "",
        "last_status": "",
        "last_message": "",
        "last_out_dir": "",
    }
    accounts.append(account)
    save_accounts(accounts)
    return account


def update_account(account_id: str, **updates: Any) -> dict[str, Any] | None:
    accounts = load_accounts()
    for idx, account in enumerate(accounts):
        if account.get("id") == account_id:
            if "levels" in updates and isinstance(updates["levels"], dict):
                merged = dict(account.get("levels") or {})
                for dep in DEPARTMENTS:
                    if dep in updates["levels"]:
                        try:
                            merged[dep] = max(1, min(3, int(updates["levels"][dep])))
                        except (TypeError, ValueError):
                            pass
                updates["levels"] = merged
            if "plan_mode" in updates:
                mode = str(updates.get("plan_mode") or "profit").lower()
                updates["plan_mode"] = mode if mode in ("profit", "queue") else "profit"
            if "game_level" in updates:
                try:
                    updates["game_level"] = max(0, min(100, int(updates.get("game_level") or 0)))
                except (TypeError, ValueError):
                    updates["game_level"] = 0
            if "save_cloud_time_mode" in updates:
                updates["save_cloud_time_mode"] = bool(updates.get("save_cloud_time_mode"))
            if "benches" in updates and isinstance(updates["benches"], dict):
                updates["benches"] = _normalize_benches(updates["benches"])
            if "plan_targets" in updates and isinstance(updates["plan_targets"], dict):
                updates["plan_targets"] = _normalize_plan_targets(updates["plan_targets"])
            if "ammo_exchange" in updates and isinstance(updates["ammo_exchange"], dict):
                incoming = updates["ammo_exchange"]
                merged_exchange = _normalize_ammo_exchange(account.get("ammo_exchange"))
                for ex_key in (
                    "pending",
                    "date",
                    "created_at",
                    "min_profit",
                    "last_scheduled_date",
                    "last_done_date",
                    "last_result",
                ):
                    if ex_key in incoming:
                        merged_exchange[ex_key] = incoming[ex_key]
                if "targets" in incoming:
                    merged_exchange["targets"] = _normalize_ammo_exchange(incoming)["targets"]
                updates["ammo_exchange"] = _normalize_ammo_exchange(merged_exchange)
            if "queue" in updates and isinstance(updates["queue"], dict):
                merged_queue: dict[str, list[list[object]]] = {}
                for dep in DEPARTMENTS:
                    entries: list[list[object]] = []
                    for row in updates["queue"].get(dep) or []:
                        if isinstance(row, (list, tuple)) and len(row) >= 2:
                            name = str(row[0]).strip()
                            if not name:
                                continue
                            try:
                                qty = int(row[1])
                            except (TypeError, ValueError):
                                qty = -1
                            entries.append([name, qty])
                    merged_queue[dep] = entries
                updates["queue"] = merged_queue
            account.update(updates)
            accounts[idx] = account
            save_accounts(accounts)
            return account
    return None


def _bench_finish_state(
    benches: dict[str, Any],
    timers: dict[str, Any],
    dep: str,
    now_ts: float,
    last_run_ts: float | None = None,
) -> tuple[bool, float]:
    """返回 (是否仍在制造, 预计完成时间戳)。"""
    item = benches.get(dep) if isinstance(benches, dict) else None
    if isinstance(item, dict) and item.get("status"):
        status = str(item.get("status") or "")
        if status == "crafting":
            try:
                finish_ts = float(item.get("finish_ts") or 0.0)
            except (TypeError, ValueError):
                finish_ts = 0.0
            if finish_ts <= 0:
                try:
                    remaining = int(item.get("remaining") or 0)
                except (TypeError, ValueError):
                    remaining = 0
                finish_ts = now_ts + max(0, remaining)
            return finish_ts > now_ts, max(now_ts, finish_ts)
        return False, now_ts
    try:
        remaining = int((timers or {}).get(dep) or 0)
    except (TypeError, ValueError):
        remaining = 0
    if remaining > 0:
        finish_ts = (last_run_ts + remaining) if last_run_ts is not None else (now_ts + remaining)
        return finish_ts > now_ts, max(now_ts, finish_ts)
    return False, now_ts


def compute_smart_entry_due(
    benches: dict[str, Any],
    timers: dict[str, Any],
    now_ts: float,
    last_run_ts: float | None = None,
) -> tuple[bool, float, str]:
    """省云时长模式：只由工作台/防具台触发进入，且两者完成时间相差不超过 1 小时时合并进入。

    返回 (现在是否应进入, 下一次进入时间戳, 原因)。
    """
    work_crafting, work_finish = _bench_finish_state(benches, timers, "work", now_ts, last_run_ts)
    armor_crafting, armor_finish = _bench_finish_state(benches, timers, "armor", now_ts, last_run_ts)

    def _fmt(ts: float) -> str:
        return datetime.fromtimestamp(ts).strftime("%H:%M:%S")

    if not work_crafting and not armor_crafting:
        return True, now_ts, "工作台/防具台均已就绪"
    if not work_crafting:
        if armor_finish - now_ts <= 3600:
            return (
                False,
                armor_finish,
                f"防具台仍在制造，{_fmt(armor_finish)} 完成（与工作台间隔≤1小时，合并进入）",
            )
        return True, now_ts, "工作台已就绪，防具台完工超过1小时"
    if not armor_crafting:
        if work_finish - now_ts <= 3600:
            return (
                False,
                work_finish,
                f"工作台仍在制造，{_fmt(work_finish)} 完成（与防具台间隔≤1小时，合并进入）",
            )
        return True, now_ts, "防具台已就绪，工作台完工超过1小时"
    if abs(work_finish - armor_finish) <= 3600:
        trigger = max(work_finish, armor_finish)
        if now_ts + 2.0 < trigger:
            return (
                False,
                trigger,
                f"工作台/防具台完工时间相差≤1小时，等待 {_fmt(trigger)} 合并进入",
            )
        return True, now_ts, "工作台/防具台已到合并进入时间"
    trigger = min(work_finish, armor_finish)
    if now_ts + 2.0 < trigger:
        return False, trigger, f"工作台/防具台最早于 {_fmt(trigger)} 完成"
    return True, now_ts, "工作台/防具台最早制造台已到完成时间"


def _parse_local_timestamp(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.timestamp()
    except Exception:
        return None


def evaluate_account_due(
    account: dict[str, Any],
    now: datetime | None = None,
    *,
    save_cloud_time: bool | None = None,
) -> tuple[bool, float | None, str]:
    """根据系统真实时间与账号最近一次制造台状态，判断「全部收菜」是否应执行该账号。

    默认遵循省云游戏时长规则（工作台/防具台合并进入，技术中心/制药台不单独触发）。
    返回 (是否现在运行, 预计下次到期时间戳, 原因)。
    """
    if save_cloud_time is None:
        save_cloud_time = bool(account.get("save_cloud_time_mode", True))
    current = now or datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()
    now_ts = current.timestamp()
    account_id = str(account.get("id") or "")
    if not account.get("enabled"):
        return False, None, "账号已停用"
    if not account_id or not has_session(account_id):
        return False, None, "未保存登录会话"
    status = str(account.get("last_status") or "")
    if status == "login_required":
        return False, None, "登录已失效，需重新扫码"

    timers_raw = account.get("timers") if isinstance(account.get("timers"), dict) else {}
    positive: list[int] = []
    for value in timers_raw.values():
        try:
            seconds = int(value or 0)
        except (TypeError, ValueError):
            seconds = 0
        if seconds > 0:
            positive.append(seconds)
    last_run_ts = _parse_local_timestamp(account.get("last_run"))
    next_due_ts = _parse_local_timestamp(account.get("next_due"))

    finish_due: float | None = None
    if positive and last_run_ts is not None:
        finish_due = last_run_ts + min(positive) + 30.0

    if save_cloud_time:
        # success / running / failed / stopped 都按同一套省钱模式判断，
        # 避免中断残留的 running 或手动 stopped 绕过等待逻辑。
        benches_raw = account.get("benches") if isinstance(account.get("benches"), dict) else {}
        due_now, smart_due_ts, smart_reason = compute_smart_entry_due(
            benches_raw,
            timers_raw,
            now_ts,
            last_run_ts,
        )
        if not due_now:
            return False, smart_due_ts, smart_reason
        if status not in ("success", "running"):
            if next_due_ts is not None and now_ts + 2.0 < next_due_ts:
                return (
                    False,
                    next_due_ts,
                    f"未到重试时间 {datetime.fromtimestamp(next_due_ts).strftime('%H:%M:%S')}",
                )
        return True, now_ts, smart_reason

    if status in ("success", "running"):
        if positive:
            due = finish_due if finish_due is not None else next_due_ts
            if due is not None and now_ts + 2.0 < due:
                remain = max(0, int(due - now_ts))
                return (
                    False,
                    due,
                    f"制造台仍在制造，约 {remain // 3600:02d}:{(remain % 3600) // 60:02d}:{remain % 60:02d} 后完成",
                )
            return True, now_ts, "制造台已到完成时间"
        return True, now_ts, "制造台空闲/有待领取物品"

    # failed / stopped / 空状态：优先尊重 next_due 的失败重试时间；
    # 没有 next_due 时再参考最近一次的制造台剩余时间。
    if next_due_ts is not None and now_ts + 2.0 < next_due_ts:
        return (
            False,
            next_due_ts,
            f"未到重试时间 {datetime.fromtimestamp(next_due_ts).strftime('%H:%M:%S')}",
        )
    if finish_due is not None and now_ts + 2.0 < finish_due:
        return (
            False,
            finish_due,
            f"上次记录制造台仍在制造，约 {int(finish_due - now_ts)} 秒后完成",
        )
    return True, now_ts, "无正在制造的台，立即检查"


def find_account(account_id: str) -> dict[str, Any] | None:
    for account in load_accounts():
        if account.get("id") == account_id:
            return account
    return None


def delete_account(account_id: str) -> None:
    accounts = [a for a in load_accounts() if a.get("id") != account_id]
    save_accounts(accounts)
    shutil.rmtree(account_dir(account_id), ignore_errors=True)
