from __future__ import annotations

from datetime import datetime
from typing import Any

from agent.accounts import load_accounts, update_account
from agent.ammo_exchange import fetch_ammo_exchange_plan, plan_summary


DAILY_AMMO_EXCHANGE_HOUR = 17
AMMO_EXCHANGE_MIN_GAME_LEVEL = 24
AMMO_EXCHANGE_MIN_PROFIT = 10000


def _now_text(now: datetime) -> str:
    return now.astimezone().isoformat(timespec="seconds")


def mark_daily_ammo_exchange(now: datetime | None = None) -> dict[str, Any]:
    """每天 17:00 后为行动等级 >=24 的已启用账号添加一次待兑换状态。

    返回 {"changed": int, "eligible": int, "plan": dict|None, "error": str}
    """
    current = now or datetime.now().astimezone()
    if current.hour < DAILY_AMMO_EXCHANGE_HOUR:
        return {"changed": 0, "eligible": 0, "plan": None, "error": ""}
    date_text = current.strftime("%Y-%m-%d")
    accounts = load_accounts()
    pending_accounts = [
        account
        for account in accounts
        if str(account.get("ammo_exchange", {}).get("last_scheduled_date") or "")
        != date_text
    ]
    if not pending_accounts:
        return {"changed": 0, "eligible": 0, "plan": None, "error": ""}

    eligible = [
        account
        for account in pending_accounts
        if account.get("enabled")
        and int(account.get("game_level") or 0) >= AMMO_EXCHANGE_MIN_GAME_LEVEL
    ]
    plan: dict[str, Any] | None = None
    error = ""
    if eligible:
        try:
            plan = fetch_ammo_exchange_plan(min_profit=AMMO_EXCHANGE_MIN_PROFIT)
        except Exception as exc:  # API 失败时仍保留待执行状态，下次打开时重新拉取
            error = str(exc)
    targets = []
    if plan:
        targets = [
            {
                "name": str(row.get("name") or ""),
                "profit": float(row.get("estimated_profit") or 0),
            }
            for row in plan.get("targets") or []
        ]

    changed = 0
    now_text = _now_text(current)
    for account in pending_accounts:
        account_id = str(account.get("id") or "")
        if not account_id:
            continue
        is_eligible = bool(account.get("enabled")) and int(
            account.get("game_level") or 0
        ) >= AMMO_EXCHANGE_MIN_GAME_LEVEL
        # 未达 24 级的账号暂不落盘标记；当天稍后补齐等级或启用后仍会被下一次检查命中。
        if not is_eligible:
            continue
        exchange = dict(account.get("ammo_exchange") or {})
        exchange["last_scheduled_date"] = date_text
        exchange.update(
            {
                "pending": True,
                "date": date_text,
                "created_at": now_text,
                "min_profit": AMMO_EXCHANGE_MIN_PROFIT,
                "targets": targets,
                "last_result": (
                    f"今日 17:00 状态已添加：等待下次打开执行；{plan_summary(plan)}"
                    if plan
                    else (
                        f"今日 17:00 状态已添加：等待下次打开执行；API 暂不可用，打开时重试（{error}）"
                        if error
                        else "今日 17:00 状态已添加：等待下次打开执行"
                    )
                ),
            }
        )
        changed += 1
        update_account(account_id, ammo_exchange=exchange)

    return {
        "changed": changed,
        "eligible": len(eligible),
        "plan": plan,
        "error": error,
    }
