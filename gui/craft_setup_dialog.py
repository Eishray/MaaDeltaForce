from __future__ import annotations

from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon,
    MessageBoxBase,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
)

from agent.bench_levels import load_bench_levels, load_bench_levels_meta
from agent.craft_catalog import items_for_level, load_craft_catalog
from agent.craft_service import DEPARTMENTS, DEPARTMENT_LABELS
from gui.state import AppState


class CraftSetupDialog(MessageBoxBase):
    """启动配置：自动显示游戏内识别到的四个制造台等级，并按识别等级筛选制造物品。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.catalog = load_craft_catalog()
        self._items_by_dep: dict[str, list[dict[str, Any]]] = {}
        self._level_labels: dict[str, StrongBodyLabel] = {}
        self._item_combos: dict[str, ComboBox] = {}
        self._selected_names: dict[str, str] = {}
        self._levels: dict[str, int] = {dep: 1 for dep in DEPARTMENTS}
        self._detected_levels: dict[str, int] = {}
        self.result_data: tuple[dict[str, int], dict[str, str]] | None = None

        self.title_lbl = SubtitleLabel("制造台等级自动识别与物品选择", self)
        self.desc_lbl = CaptionLabel(
            "四个制造台等级会在进入游戏特勤处主页面后自动识别并保存；"
            "本窗口会定时刷新识别结果，物品列表只显示当前识别等级已解锁的配方。保存后写入静态队列并切换为静态队列模式。",
            self,
        )
        self.desc_lbl.setWordWrap(True)

        self.viewLayout.setSpacing(12)
        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.desc_lbl)
        self.viewLayout.addSpacing(4)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        self.meta_lbl = CaptionLabel("", self)
        self.refresh_btn = PushButton(FluentIcon.SYNC, "刷新识别结果", self)
        self.refresh_btn.setFixedHeight(28)
        meta_row.addWidget(self.meta_lbl, 1)
        meta_row.addWidget(self.refresh_btn)
        self.viewLayout.addLayout(meta_row)

        header = QHBoxLayout()
        header.setSpacing(10)
        head_dep = CaptionLabel("制造台", self)
        head_dep.setFixedWidth(92)
        head_level = CaptionLabel("自动识别等级", self)
        head_level.setMinimumWidth(140)
        head_item = CaptionLabel("按识别等级筛选：选择要制造的物品", self)
        header.addWidget(head_dep)
        header.addWidget(head_level)
        header.addWidget(head_item, 1)
        self.viewLayout.addLayout(header)

        bench_levels = dict(self.state.gui_settings.get("bench_levels") or {})
        saved_levels = load_bench_levels()
        self._detected_levels = dict(saved_levels)
        for dep in DEPARTMENTS:
            fallback = bench_levels.get(dep, 1)
            try:
                fallback = int(fallback)
            except (TypeError, ValueError):
                fallback = 1
            self._levels[dep] = int(saved_levels.get(dep) or max(1, min(3, fallback)))

        ucfg = self.state.get_user_config()

        for dep in DEPARTMENTS:
            row = QHBoxLayout()
            row.setSpacing(10)

            name_lbl = StrongBodyLabel(DEPARTMENT_LABELS[dep], self)
            name_lbl.setFixedWidth(92)
            row.addWidget(name_lbl)

            level_lbl = StrongBodyLabel("", self)
            level_lbl.setMinimumWidth(140)
            row.addWidget(level_lbl)

            item_combo = ComboBox(self)
            item_combo.setMinimumWidth(400)
            item_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row.addWidget(item_combo, 1)

            self._level_labels[dep] = level_lbl
            self._item_combos[dep] = item_combo
            self.viewLayout.addLayout(row)

            existing_name = ""
            raw_queue = ucfg.get(dep) or []
            if isinstance(raw_queue, (list, tuple)) and raw_queue:
                first = raw_queue[0]
                if isinstance(first, (list, tuple)) and first:
                    existing_name = str(first[0]).strip()
                else:
                    existing_name = str(first).strip()
            self._selected_names[dep] = existing_name
            self._populate_items(dep, self._levels[dep], preferred=existing_name)

            item_combo.currentIndexChanged.connect(
                lambda _idx, d=dep: self._on_item_changed(d)
            )

        self.hint_lbl = CaptionLabel(
            "物品按每小时净利润从高到低排序。若队列里的旧物品在当前识别等级不可用，"
            "运行时会自动改用该等级可用候选；也可以在下方手动改选。",
            self,
        )
        self.hint_lbl.setWordWrap(True)
        self.viewLayout.addWidget(self.hint_lbl)

        self.error_lbl = CaptionLabel("", self)
        self.error_lbl.setStyleSheet("color: #E5484D;")
        self.error_lbl.setWordWrap(True)
        self.viewLayout.addWidget(self.error_lbl)

        self.yesButton.setText("保存并应用")
        self.cancelButton.setText("稍后再说")
        self.widget.setMinimumWidth(780)

        self.refresh_btn.clicked.connect(lambda: self._poll_levels(force=True))
        self._refresh_level_labels()
        self._refresh_meta()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1500)
        self._poll_timer.timeout.connect(self._poll_levels)
        self._poll_timer.start()

    def _refresh_meta(self) -> None:
        meta = load_bench_levels_meta()
        if self._detected_levels and meta:
            ts = str(meta.get("detected_at") or "--").replace("T", " ")[:19]
            source = "游戏画面 OCR" if str(meta.get("source") or "") == "auto" else str(meta.get("source") or "已保存")
            self.meta_lbl.setText(f"识别来源：{source} · 最近识别：{ts}")
        elif self._detected_levels:
            self.meta_lbl.setText("识别来源：已保存的识别结果")
        else:
            self.meta_lbl.setText("尚未识别：先点「稍后再说」运行一次，进入特勤处后会自动识别并更新本窗口")

    def _refresh_level_labels(self) -> None:
        for dep in DEPARTMENTS:
            lvl = int(self._levels.get(dep) or 1)
            if dep in self._detected_levels:
                text = f"Lv.{lvl}（自动）"
            else:
                text = f"Lv.{lvl}（待识别，暂按此级）"
            self._level_labels[dep].setText(text)

    def _populate_items(self, dep: str, level: int, preferred: str = "") -> None:
        items = items_for_level(self.catalog, dep, level)
        self._items_by_dep[dep] = items
        combo = self._item_combos[dep]
        combo.blockSignals(True)
        combo.clear()
        if not items:
            combo.addItem("（该等级没有可用物品）")
            combo.setEnabled(False)
            self._selected_names[dep] = ""
        else:
            combo.setEnabled(True)
            target_idx = 0
            for idx, item in enumerate(items):
                name = str(item.get("name") or "")
                pph = int(round(float(item.get("profit_per_hour") or 0)))
                req = int(item.get("required_level") or 1)
                period = str(item.get("period") or "")
                suffix = f" · {period}" if period else ""
                combo.addItem(f"{name}  ·  Lv.{req}  ·  +{pph:,}/h{suffix}")
                if preferred and name == preferred:
                    target_idx = idx
            combo.setCurrentIndex(target_idx)
            self._selected_names[dep] = str(items[target_idx].get("name") or "")
        combo.blockSignals(False)

    def _poll_levels(self, *, force: bool = False) -> None:
        latest = load_bench_levels()
        if not latest:
            if force:
                self._refresh_meta()
            return
        changed = any(int(latest.get(dep) or 0) != int(self._levels.get(dep) or 0) for dep in DEPARTMENTS)
        newly_detected = {dep: int(latest[dep]) for dep in DEPARTMENTS if dep in latest}
        if changed or newly_detected != self._detected_levels or force:
            self._detected_levels = newly_detected
            for dep in DEPARTMENTS:
                if dep in latest:
                    try:
                        self._levels[dep] = max(1, min(3, int(latest[dep])))
                    except (TypeError, ValueError):
                        pass
            for dep in DEPARTMENTS:
                self._populate_items(dep, self._levels[dep], preferred=self._selected_names.get(dep, ""))
            self._refresh_level_labels()
            self._refresh_meta()

    def _on_item_changed(self, dep: str) -> None:
        name = self._current_item_name(dep)
        if name:
            self._selected_names[dep] = name

    def _current_item_name(self, dep: str) -> str:
        items = self._items_by_dep.get(dep) or []
        combo = self._item_combos[dep]
        idx = combo.currentIndex()
        if 0 <= idx < len(items):
            return str(items[idx].get("name") or "")
        return ""

    def validate(self) -> bool:
        missing = [DEPARTMENT_LABELS[dep] for dep in DEPARTMENTS if not self._current_item_name(dep)]
        if missing:
            self.error_lbl.setText("以下制造台当前等级没有可用物品，请等待自动识别更新后再保存：" + "、".join(missing))
            return False
        levels = {dep: int(self._levels.get(dep) or 1) for dep in DEPARTMENTS}
        items = {dep: self._current_item_name(dep) for dep in DEPARTMENTS}
        self.result_data = (levels, items)
        return True
