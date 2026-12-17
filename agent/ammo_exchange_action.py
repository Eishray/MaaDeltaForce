from __future__ import annotations

import json
import re
import time
import traceback
import unicodedata
from typing import Any

import numpy as np
from maa.context import Context
from maa.custom_action import CustomAction

from agent.actions import BlackSiteCraftOrchestrator, SecurityVerifyRequiredError
from agent.craft_service import normalize_ocr_text, parse_price


def _box_center(box: Any) -> tuple[int, int]:
    if isinstance(box, (list, tuple)) and len(box) >= 4:
        return int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
    if box is not None and all(hasattr(box, attr) for attr in ("x", "y", "w", "h")):
        return int(box.x + box.w // 2), int(box.y + box.h // 2)
    return 0, 0


class AmmoExchangeOrchestrator(BlackSiteCraftOrchestrator):
    """在特勤处 -> 部门 -> 军需处 -> 战术部门中兑换高利润子弹。"""

    @staticmethod
    def _key(text: str) -> str:
        value = unicodedata.normalize("NFKC", str(text or "")).lower()
        for mark in ("×", "✕", "✖", "╳", "⨯", "✗"):
            value = value.replace(mark, "x")
        value = value.replace("–", "-").replace("—", "-")
        value = normalize_ocr_text(value)
        return re.sub(r"\s+", "", value)

    def _name_score(self, target: str, other: str) -> float:
        """只接受归一化后 100% 相同的文本；x/X/× 与全角符号统一归一化。"""
        key = self._key(target)
        text = self._key(other)
        return 100.0 if key and key == text else 0.0

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        try:
            return self._run_exchange(context, argv)
        except SecurityVerifyRequiredError as exc:
            print(f"[AmmoExchange] FAIL 触发安全验证: {exc}")
            return CustomAction.RunResult(success=False)
        except Exception as exc:
            print(f"[AmmoExchange] FAIL {exc}")
            traceback.print_exc()
            return CustomAction.RunResult(success=False)

    def _params(self, argv: CustomAction.RunArg) -> dict[str, Any]:
        try:
            data = json.loads(getattr(argv, "custom_action_param", "") or "{}")
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _run_exchange(
        self, context: Context, argv: CustomAction.RunArg
    ) -> CustomAction.RunResult:
        params = self._params(argv)
        plan_file = str(params.get("plan_file") or "").strip()
        if not plan_file:
            raise RuntimeError("缺少兑换清单文件 plan_file")
        plan = json.loads(open(plan_file, "r", encoding="utf-8").read())
        targets = plan.get("targets") if isinstance(plan, dict) else None
        if not isinstance(targets, list) or not targets:
            print("[AmmoExchange] OK completed=0 skipped=0 failed=0 无符合条件目标")
            return CustomAction.RunResult(success=True)

        print(f"[AmmoExchange] 待兑换 {len(targets)} 种子弹，开始导航到军需处战术部门...")
        if not self._navigate_to_ammo_shop(context):
            print("[AmmoExchange] FAIL 导航到军需处/战术部门失败")
            return CustomAction.RunResult(success=False)

        pending = {str(row.get("name") or ""): row for row in targets if row.get("name")}
        completed = 0
        skipped = 0
        failed = 0
        attempted = 0
        processed: set[str] = set()

        for _step in range(32):
            if not pending:
                break
            image = self._grab_image(context)
            if not self._node_hit(context, "AmmoNavBulletsTab", image):
                print("[AmmoExchange] 返回兑换列表页...")
                if not self._navigate_to_ammo_shop(context):
                    break
                image = self._grab_image(context)
            visible = self._find_visible_targets(context, image, list(pending.keys()))
            matched = False
            for target_name, click_point in visible:
                if target_name in processed:
                    continue
                processed.add(target_name)
                matched = True
                attempted += 1
                if context.tasker.stopping:
                    break
                try:
                    result = self._exchange_one(context, pending[target_name], click_point)
                    if result == "ok":
                        completed += 1
                        pending.pop(target_name, None)
                    elif result == "skipped":
                        skipped += 1
                        pending.pop(target_name, None)
                    else:
                        failed += 1
                except SecurityVerifyRequiredError:
                    raise
                except Exception as exc:
                    failed += 1
                    print(f"[AmmoExchange] {target_name} 异常: {exc}")
                    try:
                        self._press_esc(context)
                    except Exception:
                        pass
                break
            if not pending:
                break
            if not matched:
                if not self._scroll_shop_once(context):
                    print("[AmmoExchange] 已到兑换列表底部，停止扫描")
                    break

        failed += len(pending)
        for name in pending:
            print(f"[AmmoExchange] {name}: 未找到或未完成")
        if failed:
            print(
                f"[AmmoExchange] FAIL completed={completed} skipped={skipped} "
                f"failed={failed} remaining={len(pending)}"
            )
            return CustomAction.RunResult(success=False)
        print(
            f"[AmmoExchange] OK completed={completed} skipped={skipped} "
            f"failed=0 attempted={attempted}"
        )
        return CustomAction.RunResult(success=True)

    # ---------- navigation ----------

    def _node_hit(self, context: Context, node: str, image: np.ndarray) -> bool:
        reco = context.run_recognition(node, image)
        return bool(reco and reco.hit)

    def _click_node(self, context: Context, node: str, post_delay_ms: int = 800) -> bool:
        image = self._grab_image(context)
        reco = context.run_recognition(node, image)
        if not (reco and reco.hit and reco.best_result is not None):
            return False
        x, y = _box_center(getattr(reco.best_result, "box", None))
        if x <= 0 or y <= 0:
            return False
        print(
            f"[AmmoExchange] 点击 {node}: text={getattr(reco.best_result, 'text', '')} "
            f"box={getattr(reco.best_result, 'box', None)} -> ({x},{y})"
        )
        self._click(context, x, y, post_delay_ms=post_delay_ms)
        return True

    def _wait_node(self, context: Context, node: str, timeout: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if context.tasker.stopping:
                return False
            image = self._grab_image(context)
            reco = context.run_recognition(node, image)
            if reco and reco.hit:
                return True
            time.sleep(0.45)
        return False

    def _navigate_to_ammo_shop(self, context: Context) -> bool:
        image = self._grab_image(context)
        modal_open = any(
            self._node_hit(context, node, image)
            for node in (
                "AmmoShopFillModalTitle",
                "AmmoShopPriceChangeTitle",
                "AmmoShopExchangeConfirmTitle",
            )
        )
        if self._node_hit(context, "AmmoNavBulletsTab", image) and not modal_open:
            return True

        # 每按一次 Esc 重新截图，直到真正回到 2D 大厅首页，再从顶部“部门”入口进入。
        if not self._return_to_lobby_by_esc(context, max_steps=10):
            print("[AmmoExchange] 按 Esc 未能返回大厅首页")
            return False

        image = self._grab_image(context)
        if not self._node_hit(context, "AmmoNavTopDepartment", image):
            print("[AmmoExchange] 大厅中未找到顶部部门入口")
            return False
        if not self._click_node(context, "AmmoNavTopDepartment"):
            return False
        time.sleep(0.8)
        if self._wait_node(context, "AmmoNavQuartermaster", timeout=6.0):
            image = self._grab_image(context)
            if not self._node_hit(context, "AmmoNavTacticalCard", image):
                if not self._click_node(context, "AmmoNavQuartermaster"):
                    return False
                time.sleep(0.8)
        if not self._wait_node(context, "AmmoNavTacticalCard", timeout=8.0):
            print("[AmmoExchange] 未找到战术部门卡片")
            return False
        if not self._click_node(context, "AmmoNavTacticalCard"):
            return False
        time.sleep(1.2)
        if not self._wait_node(context, "AmmoNavBulletsTab", timeout=8.0):
            print("[AmmoExchange] 未找到子弹子页签")
            return False
        self._click_node(context, "AmmoNavBulletsTab", post_delay_ms=900)
        return True

    # ---------- target lookup and scroll ----------

    def _find_visible_targets(
        self, context: Context, image: np.ndarray, target_names: list[str]
    ) -> list[tuple[str, tuple[int, int]]]:
        reco = context.run_recognition("AmmoShopCardScan", image)
        if not (reco and reco.all_results):
            return []
        texts: list[tuple[str, Any]] = []
        for res in reco.all_results:
            text = str(getattr(res, "text", "") or "")
            if text.strip():
                texts.append((text, getattr(res, "box", None)))
        found: list[tuple[str, tuple[int, int]]] = []
        used: set[int] = set()
        for target in target_names:
            best_idx = -1
            best_score = 0.0
            for idx, (text, _box) in enumerate(texts):
                if idx in used:
                    continue
                score = self._name_score(target, text)
                if score > best_score:
                    best_score = score
                    best_idx = idx
            if best_idx >= 0 and best_score >= 96.0:
                used.add(best_idx)
                _text, box = texts[best_idx]
                x, y = _box_center(box)
                # 卡片只在底部露出一小截时先不点，继续向下微调让它完整进入可点击区域。
                if x > 0 and 0 < y <= 610:
                    found.append((target, (x, y)))
        return found

    def _locate_card(self, context: Context, image: np.ndarray, target_name: str) -> tuple[int, int] | None:
        reco = context.run_recognition("AmmoShopCardScan", image)
        if not (reco and reco.all_results):
            return None
        best: tuple[float, tuple[int, int]] | None = None
        for res in reco.all_results:
            text = str(getattr(res, "text", "") or "")
            score = self._name_score(target_name, text)
            if score >= 96.0 and (best is None or score > best[0]):
                x, y = _box_center(getattr(res, "box", None))
                if x > 0 and 0 < y <= 610:
                    best = (score, (x, y))
        return best[1] if best else None

    def _scroll_shop_once(self, context: Context) -> bool:
        image = self._grab_image(context)
        thumb_y = self._find_scrollbar_thumb(image)
        if thumb_y is None:
            self._swipe_scrollbar(context, 320, 350)
            time.sleep(0.4)
            return True
        if thumb_y >= 570:
            return False
        # 列表一次拖动 90px 会跨过多行卡片，容易把目标拉过去；改为小步滚动并每步重新 OCR。
        end_y = min(595, thumb_y + 28)
        print(f"[AmmoExchange] 向下微调列表: thumb {thumb_y} -> {end_y}")
        self._swipe_scrollbar(context, thumb_y, end_y)
        time.sleep(0.4)
        return True

    @staticmethod
    def _find_scrollbar_thumb(image: np.ndarray) -> int | None:
        try:
            arr = np.asarray(image)
            if arr.ndim != 3 or arr.shape[0] < 650:
                return None
            gray = arr[:, :, :3].mean(axis=2)
            strip = gray[150:640, 939] - gray[150:640, 928:934].mean(axis=1)
            mask = strip > 30
            best_len = 0
            best_center: int | None = None
            start: int | None = None
            for idx, value in enumerate(list(mask) + [False]):
                if value and start is None:
                    start = idx
                elif not value and start is not None:
                    length = idx - start
                    if length > best_len:
                        best_len = length
                        best_center = 150 + start + length // 2
                    start = None
            return best_center if best_len >= 8 else None
        except Exception:
            return None

    def _swipe_scrollbar(self, context: Context, start_y: int, end_y: int) -> None:
        context.run_action(
            "AmmoShopSwipe",
            pipeline_override={
                "AmmoShopSwipe": {
                    "begin": [935, int(start_y)],
                    "end": [935, int(end_y)],
                    "duration": 500,
                    "post_delay": 1000,
                }
            },
        )

    # ---------- exchange ----------

    def _is_target_locked(
        self, context: Context, image: np.ndarray, click_point: tuple[int, int]
    ) -> bool:
        reco = context.run_recognition("AmmoShopLockScan", image)
        if not (reco and reco.all_results):
            return False
        for res in reco.all_results:
            text = normalize_ocr_text(str(getattr(res, "text", "") or ""))
            if "行动等级" not in text and "级解锁" not in text:
                continue
            lx, ly = _box_center(getattr(res, "box", None))
            if abs(lx - click_point[0]) <= 125 and abs(ly - click_point[1]) <= 150:
                return True
        return False

    def _detail_name(self, context: Context, image: np.ndarray) -> str:
        reco = context.run_recognition("AmmoShopDetailName", image)
        if not (reco and reco.all_results):
            return ""
        return "".join(
            normalize_ocr_text(str(getattr(res, "text", "") or ""))
            for res in reco.all_results
        )

    def _action_text(self, context: Context, image: np.ndarray) -> str:
        parts: list[str] = []
        raw = context.run_recognition("AmmoShopActionRaw", image)
        if raw and raw.all_results:
            parts.extend(
                normalize_ocr_text(str(getattr(res, "text", "") or ""))
                for res in raw.all_results
            )
        expected = context.run_recognition("AmmoShopActionButton", image)
        if expected and expected.best_result is not None:
            parts.append(
                normalize_ocr_text(str(getattr(expected.best_result, "text", "") or ""))
            )
        return "".join(parts)

    def _click_action_button(self, context: Context, image: np.ndarray, delay_ms: int = 1500) -> bool:
        reco = context.run_recognition("AmmoShopActionButton", image)
        if not (reco and reco.hit and reco.best_result is not None):
            return False
        x, y = _box_center(getattr(reco.best_result, "box", None))
        if x <= 0 or y <= 0:
            return False
        self._click(context, x, y, post_delay_ms=delay_ms)
        return True

    def _exchange_one(
        self,
        context: Context,
        target: dict[str, Any],
        click_point: tuple[int, int] | None = None,
    ) -> str:
        name = str(target.get("name") or "")
        if click_point is None:
            image = self._grab_image(context)
            click_point = self._locate_card(context, image, name)
        if click_point is None:
            raise RuntimeError("当前画面未找到卡片")
        selected = False
        last_detail = ""
        selected_point = click_point
        image = self._grab_image(context)
        # 先点击 100% 匹配文本所在位置；失败时重新截图定位并尝试同一卡片图片区域。
        # 列表滚动后可能仍有惯性位移，因此每次重试都使用新截图，不复用旧坐标。
        for attempt in range(3):
            current_point = click_point
            if attempt > 0:
                time.sleep(0.5)
                image = self._grab_image(context)
                current_point = self._locate_card(context, image, name)
                if current_point is None:
                    last_detail = "当前画面未找到卡片"
                    print(f"[AmmoExchange] 定位校验未通过 {name}: 重新截图后未找到卡片")
                    continue
            dy = 48 if attempt == 2 else 0
            click_x = int(current_point[0])
            click_y = int(max(0, min(710, current_point[1] + dy)))
            self._click(context, click_x, click_y, post_delay_ms=900)
            image = self._grab_image(context)
            detail = self._detail_name(context, image)
            if self._name_score(name, detail) >= 100.0:
                print(
                    f"[AmmoExchange] 定位 {name}: 第{attempt + 1}次点击({click_x},{click_y}) "
                    f"详情={detail}"
                )
                selected = True
                selected_point = current_point
                break
            last_detail = detail
            print(
                f"[AmmoExchange] 定位校验未通过 {name}: 第{attempt + 1}次点击"
                f"({click_x},{click_y}) 详情={detail or '未识别'}"
            )
        if not selected:
            raise RuntimeError(f"定位错误：目标 {name}，详情 {last_detail or '未识别'}")
        if self._is_target_locked(context, image, selected_point):
            print(f"[AmmoExchange] {name}: 卡片显示行动等级未解锁（需 24 级），跳过")
            return "skipped"
        action_text = self._action_text(context, image)
        if not action_text:
            raise RuntimeError("未识别到兑换页操作按钮")
        if "售罄" in action_text:
            print(f"[AmmoExchange] {name}: 已售罄，跳过")
            return "skipped"

        if "补齐" in action_text:
            for retry in range(2):
                if context.tasker.stopping:
                    return "failed"
                print(f"[AmmoExchange] {name}: 材料不足，点击一键补齐（第 {retry + 1} 次）...")
                if not self._click_action_button(context, image):
                    break
                time.sleep(0.5)
                modal_img = self._grab_image(context)
                modal = context.run_recognition("AmmoShopFillModalTitle", modal_img)
                action_text = ""
                if modal and modal.hit:
                    price_reco = context.run_recognition("BlackSiteScanPrice", modal_img)
                    price = None
                    price_xy = (640, 502)
                    if price_reco and price_reco.best_result is not None:
                        price = parse_price(getattr(price_reco.best_result, "text", ""))
                        price_xy = _box_center(getattr(price_reco.best_result, "box", None))
                    if price is None or price <= 0:
                        print(f"[AmmoExchange] {name}: 无法识别补齐总价，按 Esc 放弃")
                        self._press_esc(context)
                        return "failed"
                    planned_cost = float(target.get("estimated_cost") or 0)
                    revenue = float(target.get("revenue") or 0)
                    fee = float(target.get("fee") or 0)
                    max_fill_cost = revenue - fee - 10000.0 if revenue > 0 else 0.0
                    if planned_cost > 0 and price > planned_cost * 1.5 + 5000:
                        print(
                            f"[AmmoExchange] {name}: 补齐价 {price:,} 明显高于 API 成本 "
                            f"{planned_cost:,.0f}，放弃本次兑换"
                        )
                        self._press_esc(context)
                        return "skipped"
                    if max_fill_cost > 0 and price > max_fill_cost:
                        print(
                            f"[AmmoExchange] {name}: 补齐价 {price:,} 超过实时保本上限 "
                            f"{max_fill_cost:,.0f}（保证净利润 > 10000），放弃本次兑换"
                        )
                        self._press_esc(context)
                        return "skipped"
                    print(f"[AmmoExchange] {name}: 补齐材料总价 {price:,}，确认购买...")
                    self._click(context, price_xy[0], price_xy[1], post_delay_ms=2200)
                    action_text = ""
                    for _buy_try in range(5):
                        image = self._grab_image(context)
                        sec_hint = self._check_security_verify(context, image)
                        if sec_hint:
                            raise SecurityVerifyRequiredError(sec_hint)
                        price_change = context.run_recognition("AmmoShopPriceChangeTitle", image)
                        if price_change and price_change.hit:
                            price_reco2 = context.run_recognition("BlackSiteScanPrice", image)
                            price2 = None
                            price_xy2 = (640, 502)
                            if price_reco2 and price_reco2.best_result is not None:
                                price2 = parse_price(getattr(price_reco2.best_result, "text", ""))
                                price_xy2 = _box_center(getattr(price_reco2.best_result, "box", None))
                            if price2 is None or price2 <= 0:
                                print(f"[AmmoExchange] {name}: 价格变动提醒中无法识别购买按钮，停止本次补齐")
                                break
                            if max_fill_cost > 0 and price2 > max_fill_cost:
                                print(
                                    f"[AmmoExchange] {name}: 价格变动后总价 {price2:,} 超过实时保本上限 "
                                    f"{max_fill_cost:,.0f}，放弃本次兑换"
                                )
                                self._press_esc(context)
                                return "skipped"
                            print(
                                f"[AmmoExchange] {name}: 检测到价格变动提醒，新总价 {price2:,}，再次点击购买..."
                            )
                            self._click(context, price_xy2[0], price_xy2[1], post_delay_ms=2500)
                            continue
                        modal_again = context.run_recognition("AmmoShopFillModalTitle", image)
                        if modal_again and modal_again.hit:
                            price_reco2 = context.run_recognition("BlackSiteScanPrice", image)
                            price2 = None
                            price_xy2 = (640, 502)
                            if price_reco2 and price_reco2.best_result is not None:
                                price2 = parse_price(getattr(price_reco2.best_result, "text", ""))
                                price_xy2 = _box_center(getattr(price_reco2.best_result, "box", None))
                            if price2 is None or price2 <= 0:
                                print(f"[AmmoExchange] {name}: 补齐清单中无法识别购买按钮")
                                break
                            if max_fill_cost > 0 and price2 > max_fill_cost:
                                self._press_esc(context)
                                return "skipped"
                            print(f"[AmmoExchange] {name}: 补齐清单仍在，重新点击购买 {price2:,}...")
                            self._click(context, price_xy2[0], price_xy2[1], post_delay_ms=2500)
                            continue
                        action_text = self._action_text(context, image)
                        if any(key in action_text for key in ("兑换", "售罄", "补齐")):
                            break
                        time.sleep(0.7)
                else:
                    # 有些情况下游戏直接扣款补齐，没有弹窗；继续复检按钮
                    image = self._grab_image(context)
                    action_text = self._action_text(context, image)
                if "兑换" in action_text:
                    break
                if "售罄" in action_text:
                    print(f"[AmmoExchange] {name}: 补齐后已售罄，跳过")
                    return "skipped"
                if "补齐" not in action_text:
                    break

        image = self._grab_image(context)
        action_text = self._action_text(context, image)
        if "售罄" in action_text:
            print(f"[AmmoExchange] {name}: 已售罄，跳过")
            return "skipped"
        if "兑换" not in action_text:
            print(f"[AmmoExchange] {name}: 补齐后按钮为 {action_text or '未知'}，兑换失败")
            return "failed"

        if not self._click_action_button(context, image, delay_ms=1200):
            print(f"[AmmoExchange] {name}: 点击兑换按钮失败")
            return "failed"
        image = self._grab_image(context)
        confirm = context.run_recognition("AmmoShopExchangeConfirmTitle", image)
        if confirm and confirm.hit:
            confirm_btn = context.run_recognition("AmmoShopExchangeConfirmButton", image)
            if not (confirm_btn and confirm_btn.hit and confirm_btn.best_result is not None):
                print(f"[AmmoExchange] {name}: 未找到确认按钮")
                return "failed"
            x, y = _box_center(getattr(confirm_btn.best_result, "box", None))
            print(f"[AmmoExchange] {name}: 确认兑换...")
            self._click(context, x, y, post_delay_ms=2500)
        else:
            print(f"[AmmoExchange] {name}: 未检测到二次确认弹窗，继续检查结果")

        image = self._grab_image(context)
        action_text = self._action_text(context, image)
        if "售罄" in action_text:
            print(f"[AmmoExchange] {name}: 兑换成功（卡片已售罄）")
            return "ok"
        if "兑换" in action_text:
            print(f"[AmmoExchange] {name}: 确认后仍显示兑换，可能未成功")
            return "failed"
        print(f"[AmmoExchange] {name}: 已提交兑换，当前按钮={action_text or '未知'}")
        return "ok"
