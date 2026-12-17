from __future__ import annotations

import gzip
import hashlib
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fetch_crafting_profits import decrypt_aes_gcm


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RECIPES_PATH = PROJECT_ROOT / "config" / "ammo_exchange_recipes.json"
TRADE_HOUSE_SNAPSHOT_URL = "https://moligod.com/api/market/trade-house-snapshot"
TRADE_HOUSE_AAD = b"trade-house-snapshot-v1"
TRADE_HOUSE_VERSION = 1
TRADE_HOUSE_NONCE_LEN = 12
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
EXCHANGE_FEE_RATE = 0.13
TARGET_DEPARTMENT = "战术部门"
TARGET_MAIN_TYPE = "子弹"


def _now_text() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_exchange_recipes(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or RECIPES_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("ammo_exchange_recipes.json 格式应为列表")
    return [row for row in data if isinstance(row, dict)]


def decode_trade_house_payload(raw_bytes: bytes, wire_key: str) -> dict[str, Any]:
    """解包 /api/market/trade-house-snapshot 的加密交易行价格快照。"""
    if (
        len(raw_bytes) <= 1 + TRADE_HOUSE_NONCE_LEN + 16
        or raw_bytes[0] != TRADE_HOUSE_VERSION
    ):
        raise ValueError(
            f"不支持的交易行快照格式 (version={raw_bytes[0] if raw_bytes else 'empty'}, len={len(raw_bytes)})"
        )
    iv = raw_bytes[1 : 1 + TRADE_HOUSE_NONCE_LEN]
    ct_and_tag = raw_bytes[1 + TRADE_HOUSE_NONCE_LEN :]
    aes_key = hashlib.sha256(wire_key.encode("utf-8")).digest()
    compressed = decrypt_aes_gcm(aes_key, iv, ct_and_tag, TRADE_HOUSE_AAD)
    return json.loads(gzip.decompress(compressed).decode("utf-8"))


def fetch_trade_house_snapshot(
    url: str = TRADE_HOUSE_SNAPSHOT_URL, timeout: float = 15.0
) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/octet-stream, */*",
            "Referer": "https://moligod.com/ammo-exchange",
        },
    )
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    default_opener = urllib.request.build_opener()
    last_err: Exception | None = None
    for opener in (direct_opener, default_opener):
        try:
            with opener.open(req, timeout=timeout) as resp:
                wire_key = resp.headers.get("x-trade-house-key") or ""
                if not wire_key:
                    raise RuntimeError("响应缺少 x-trade-house-key，接口格式可能已变化")
                payload = decode_trade_house_payload(resp.read(), wire_key)
                payload["_meta"] = {
                    "source_url": url,
                    "fetched_at": _now_text(),
                    "wire": resp.headers.get("x-trade-house-wire"),
                    "ttl": resp.headers.get("x-trade-house-ttl"),
                    "generated_at_header": resp.headers.get("x-trade-house-generated-at"),
                }
                return payload
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"交易行快照请求失败: {exc.code} {exc.reason} ({url})"
            ) from exc
        except urllib.error.URLError as exc:
            last_err = exc
            continue
    raise RuntimeError(f"交易行快照网络连接失败: {last_err} ({url})") from last_err


def _positive_price(item: dict[str, Any] | None) -> float | None:
    if not item:
        return None
    value = item.get("current_price")
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


def build_ammo_exchange_plan(
    snapshot: dict[str, Any],
    recipes: list[dict[str, Any]] | None = None,
    *,
    min_profit: float = 10000.0,
) -> dict[str, Any]:
    """按 moligod 军需处兑换页口径计算子弹兑换净利润（13% 手续费）。"""
    if recipes is None:
        recipes = load_exchange_recipes()
    by_object_id: dict[str, dict[str, Any]] = {}
    for item in snapshot.get("items") or []:
        if not isinstance(item, dict):
            continue
        oid = str(item.get("object_id") or "").strip()
        if oid and oid not in by_object_id:
            by_object_id[oid] = item

    targets: list[dict[str, Any]] = []
    for recipe in recipes:
        if str(recipe.get("department") or "") != TARGET_DEPARTMENT:
            continue
        if str(recipe.get("category") or "") != "ammo":
            continue
        if str(recipe.get("mainType") or "") != TARGET_MAIN_TYPE:
            continue
        output = by_object_id.get(str(recipe.get("outputObjectId") or "").strip())
        output_price = _positive_price(output)
        if output_price is None:
            continue
        try:
            output_count = int(recipe.get("outputCount") or 0)
        except (TypeError, ValueError):
            continue
        if output_count <= 0:
            continue

        materials: list[dict[str, Any]] = []
        estimated_cost = 0.0
        complete = True
        for mat in recipe.get("materials") or []:
            if not isinstance(mat, dict):
                complete = False
                break
            item = by_object_id.get(str(mat.get("objectId") or "").strip())
            unit_price = _positive_price(item)
            if unit_price is None:
                complete = False
                break
            try:
                count = int(mat.get("count") or 0)
            except (TypeError, ValueError):
                complete = False
                break
            if count <= 0:
                complete = False
                break
            cost = unit_price * count
            estimated_cost += cost
            materials.append(
                {
                    "name": str(mat.get("name") or ""),
                    "object_id": str(mat.get("objectId") or ""),
                    "count": count,
                    "unit_price": unit_price,
                    "cost": cost,
                }
            )
        if not complete:
            continue

        revenue = output_price * output_count
        fee = round(revenue * EXCHANGE_FEE_RATE)
        profit = revenue - fee - estimated_cost
        if profit <= float(min_profit):
            continue
        targets.append(
            {
                "name": str(recipe.get("ammoName") or "").strip(),
                "exchange_id": str(recipe.get("exchangeId") or ""),
                "output_object_id": str(recipe.get("outputObjectId") or ""),
                "output_count": output_count,
                "output_unit_price": output_price,
                "revenue": revenue,
                "fee": fee,
                "fee_rate": EXCHANGE_FEE_RATE,
                "estimated_cost": estimated_cost,
                "estimated_profit": profit,
                "materials": materials,
            }
        )

    targets.sort(key=lambda row: float(row.get("estimated_profit") or 0), reverse=True)
    return {
        "source": "moligod.com/api/market/trade-house-snapshot",
        "department": TARGET_DEPARTMENT,
        "main_type": TARGET_MAIN_TYPE,
        "min_profit": float(min_profit),
        "generated_at": snapshot.get("generated_at"),
        "fetched_at": _now_text(),
        "snapshot_meta": snapshot.get("_meta") or {},
        "targets": targets,
    }


def fetch_ammo_exchange_plan(
    *, min_profit: float = 10000.0, timeout: float = 15.0
) -> dict[str, Any]:
    snapshot = fetch_trade_house_snapshot(timeout=timeout)
    return build_ammo_exchange_plan(snapshot, min_profit=min_profit)


def plan_summary(plan: dict[str, Any]) -> str:
    targets = plan.get("targets") or []
    if not targets:
        return "API 暂无利润超过 10,000 哈夫币的战术部门子弹兑换项"
    parts = []
    for row in targets:
        parts.append(
            f"{row.get('name')} +{float(row.get('estimated_profit') or 0):,.0f}"
        )
    return " | ".join(parts)
