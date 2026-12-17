from __future__ import annotations

import json
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml
from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QLabel, QTableWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon,
    LineEdit,
    MessageBoxBase,
    Pivot,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TextEdit,
    TitleLabel,
)

from agent.bench_levels import save_detected_bench_levels
from agent.accounts import (
    ACCOUNTS_CONFIG_PATH,
    account_dir,
    compute_smart_entry_due,
    delete_account,
    evaluate_account_due,
    find_account,
    has_session,
    load_accounts,
    new_account,
    session_path,
    update_account,
)
from agent.ammo_exchange import fetch_ammo_exchange_plan, plan_summary
from agent.ammo_scheduler import mark_daily_ammo_exchange
from agent.craft_catalog import items_for_level, load_craft_catalog
from agent.craft_service import DEPARTMENT_LABELS, DEPARTMENTS, PROJECT_ROOT
from gui.state import AppState
from gui.theme import badge_stylesheet, surface_palette


_LABEL_TO_DEP = {DEPARTMENT_LABELS[dep]: dep for dep in DEPARTMENTS}
_RE_LEVELS = re.compile(r"(技术中心|工作台|制药台|防具台)=Lv\.(\d)")
_RE_DONE = re.compile(r"\[Cloud\] 完成: status=([A-Za-z_]+) exit_code=(\d+)")
_RE_BENCH_LINE = re.compile(r"^\s*-\s*.*\((tech|work|medical|armor)\s*\):\s*(.+)$")
_RE_REMAIN = re.compile(r"剩余\s*(\d+):(\d{2}):(\d{2})")
_RE_STARTED_ITEM = re.compile(r"已开工\s*([^）)]+)")
_RE_TOP1 = re.compile(r"\((tech|work|medical|armor)\s*\):\s*Top1=(.+?)\s*\([+＋]")


def _now_text() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _fmt_ts(text: str, *, fallback: str = "--") -> str:
    if not text:
        return fallback
    try:
        return datetime.fromisoformat(text).strftime("%m-%d %H:%M")
    except Exception:
        return text[:16].replace("T", " ")


def _child_env() -> QProcessEnvironment:
    env = QProcessEnvironment.systemEnvironment()
    env.insert("PYTHONUTF8", "1")
    env.insert("PYTHONIOENCODING", "utf-8")
    env.insert("PYTHONUNBUFFERED", "1")
    return env


class AccountNameDialog(MessageBoxBase):
    def __init__(self, default_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title_lbl = SubtitleLabel("添加账号", self)
        self.desc_lbl = CaptionLabel("输入账号备注名；添加后会立即弹出扫码登录窗口。", self)
        self.name_edit = LineEdit(self)
        self.name_edit.setPlaceholderText("例如：主号 / 小号 1")
        self.name_edit.setText(default_name)
        self.error_lbl = CaptionLabel("", self)
        self.error_lbl.setStyleSheet("color: #E5484D;")
        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.desc_lbl)
        self.viewLayout.addWidget(self.name_edit)
        self.viewLayout.addWidget(self.error_lbl)
        self.yesButton.setText("添加并登录")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(420)

    @property
    def account_name(self) -> str:
        return self.name_edit.text().strip()

    def validate(self) -> bool:
        if not self.account_name:
            self.error_lbl.setText("账号名称不能为空")
            return False
        return True


class DeleteAccountDialog(MessageBoxBase):
    def __init__(self, account_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.title_lbl = SubtitleLabel("删除账号", self)
        self.desc_lbl = CaptionLabel(
            f"删除「{account_name}」会同时删除保存的登录会话和本地运行记录，操作后需要重新扫码登录。",
            self,
        )
        self.desc_lbl.setWordWrap(True)
        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.desc_lbl)
        self.yesButton.setText("删除")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(420)


class AccountConfigDialog(MessageBoxBase):
    """单个账号的制造策略：最高时薪或独立静态队列。"""

    def __init__(self, account: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.account = account
        self.catalog = load_craft_catalog()
        self._levels: dict[str, int] = {}
        for dep in DEPARTMENTS:
            try:
                self._levels[dep] = max(1, min(3, int((account.get("levels") or {}).get(dep) or 1)))
            except (TypeError, ValueError):
                self._levels[dep] = 1
        queue_raw = account.get("queue") or {}
        self._queues: dict[str, list[tuple[str, int]]] = {dep: [] for dep in DEPARTMENTS}
        for dep in DEPARTMENTS:
            for row in queue_raw.get(dep) or []:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    name = str(row[0]).strip()
                    if name:
                        try:
                            qty = int(row[1])
                        except (TypeError, ValueError):
                            qty = -1
                        self._queues[dep].append((name, qty))
        self._current_dep = "tech"
        self._current_items: list[dict] = []
        self.result_data: tuple[str, dict[str, list[list[object]]], int] | None = None

        self.title_lbl = SubtitleLabel(f"账号配置 · {account.get('name') or account.get('id')}", self)
        self.desc_lbl = CaptionLabel(
            "最高时薪模式会按该账号自动识别出的四个制造台等级单独折算每小时利润并选择最优物品；"
            "静态队列模式则严格使用本账号自己的制造队列。",
            self,
        )
        self.desc_lbl.setWordWrap(True)
        self.viewLayout.setSpacing(10)
        self.viewLayout.addWidget(self.title_lbl)
        self.viewLayout.addWidget(self.desc_lbl)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        mode_row.addWidget(StrongBodyLabel("规划模式", self))
        self.mode_combo = ComboBox(self)
        self.mode_combo.addItems(["联机最高时薪（按本账号等级）", "独立静态制造队列"])
        mode = str(account.get("plan_mode") or "profit")
        self.mode_combo.setCurrentIndex(1 if mode == "queue" else 0)
        self.mode_combo.setFixedWidth(300)
        mode_row.addWidget(self.mode_combo)
        mode_row.addStretch(1)
        self.viewLayout.addLayout(mode_row)

        level_text = " | ".join(
            f"{DEPARTMENT_LABELS[dep]} Lv.{self._levels[dep]}" for dep in DEPARTMENTS
        )
        self.level_lbl = CaptionLabel(f"当前识别等级：{level_text}", self)
        self.level_lbl.setWordWrap(True)
        self.viewLayout.addWidget(self.level_lbl)

        game_level_row = QHBoxLayout()
        game_level_row.setSpacing(10)
        game_level_row.addWidget(StrongBodyLabel("行动等级（烽火地带）", self))
        self.game_level_spin = SpinBox(self)
        self.game_level_spin.setRange(0, 100)
        self.game_level_spin.setValue(int(account.get("game_level") or 0))
        self.game_level_spin.setFixedWidth(120)
        game_level_row.addWidget(self.game_level_spin)
        game_level_row.addWidget(
            CaptionLabel("≥24 级：每天 17:00 自动添加军需处战术部门子弹兑换状态", self)
        )
        game_level_row.addStretch(1)
        self.viewLayout.addLayout(game_level_row)

        self.profit_info = CaptionLabel(
            "最高时薪模式：运行时将按技术中心 / 工作台 / 制药台 / 防具台各自的识别等级，"
            "分别折算配方耗时与每小时利润并选择各自最优候选；不同等级的账号会得到不同的最高时薪方案。",
            self,
        )
        self.profit_info.setWordWrap(True)
        self.viewLayout.addWidget(self.profit_info)

        self.queue_box = QWidget(self)
        q_layout = QVBoxLayout(self.queue_box)
        q_layout.setContentsMargins(0, 4, 0, 0)
        q_layout.setSpacing(8)
        self.pivot = Pivot(self.queue_box)
        for dep in DEPARTMENTS:
            self.pivot.addItem(
                routeKey=dep,
                text=DEPARTMENT_LABELS[dep],
                onClick=lambda _checked=False, d=dep: self._select_dep(d),
            )
        self.pivot.setCurrentItem("tech")
        q_layout.addWidget(self.pivot)
        self.queue_hint = CaptionLabel(
            "只列出该账号识别等级已解锁的物品；顺序即尝试顺序，数量填 -1 表示无限循环，留空的部门不会制造。",
            self.queue_box,
        )
        self.queue_hint.setWordWrap(True)
        q_layout.addWidget(self.queue_hint)

        self.table = TableWidget(self.queue_box)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["顺位", "物品名称", "数量"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(TableWidget.SelectionMode.SingleSelection)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setMinimumHeight(150)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        q_layout.addWidget(self.table)

        add_row = QHBoxLayout()
        add_row.setSpacing(8)
        self.item_combo = ComboBox(self.queue_box)
        self.item_combo.setMinimumWidth(320)
        self.spin_qty = SpinBox(self.queue_box)
        self.spin_qty.setRange(-1, 999)
        self.spin_qty.setValue(-1)
        self.spin_qty.setFixedWidth(110)
        self.btn_add = PushButton(FluentIcon.ADD, "加入队列", self.queue_box)
        add_row.addWidget(CaptionLabel("物品", self.queue_box))
        add_row.addWidget(self.item_combo, 1)
        add_row.addWidget(CaptionLabel("数量(-1无限)", self.queue_box))
        add_row.addWidget(self.spin_qty)
        add_row.addWidget(self.btn_add)
        q_layout.addLayout(add_row)

        row_btns = QHBoxLayout()
        self.btn_up = PushButton(FluentIcon.UP, "上移", self.queue_box)
        self.btn_down = PushButton(FluentIcon.DOWN, "下移", self.queue_box)
        self.btn_del = PushButton(FluentIcon.DELETE, "删除选中", self.queue_box)
        row_btns.addWidget(self.btn_up)
        row_btns.addWidget(self.btn_down)
        row_btns.addWidget(self.btn_del)
        row_btns.addStretch(1)
        q_layout.addLayout(row_btns)
        self.viewLayout.addWidget(self.queue_box)

        self.error_lbl = CaptionLabel("", self)
        self.error_lbl.setStyleSheet("color: #E5484D;")
        self.error_lbl.setWordWrap(True)
        self.viewLayout.addWidget(self.error_lbl)

        self.yesButton.setText("保存配置")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(860)

        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.btn_add.clicked.connect(self._on_add_item)
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))
        self.btn_down.clicked.connect(lambda: self._move_selected(1))
        self.btn_del.clicked.connect(self._on_delete_selected)

        self._select_dep("tech")
        self._on_mode_changed(self.mode_combo.currentIndex())

    def _is_queue_mode(self) -> bool:
        return self.mode_combo.currentIndex() == 1

    def _on_mode_changed(self, _idx: int) -> None:
        is_queue = self._is_queue_mode()
        self.queue_box.setVisible(is_queue)
        self.profit_info.setVisible(not is_queue)
        self.error_lbl.setText("")

    def _select_dep(self, dep: str) -> None:
        self._current_dep = dep
        self._current_items = items_for_level(self.catalog, dep, self._levels.get(dep, 1))
        self.item_combo.blockSignals(True)
        self.item_combo.clear()
        for item in self._current_items:
            pph = int(round(float(item.get("profit_per_hour") or 0)))
            self.item_combo.addItem(
                f"{item['name']}  ·  Lv.{item.get('required_level', 1)}  ·  +{pph:,}/h"
            )
        self.item_combo.blockSignals(False)
        self._render_table()

    def _render_table(self) -> None:
        entries = self._queues.get(self._current_dep) or []
        self.table.setRowCount(len(entries))
        for row, (name, qty) in enumerate(entries):
            c0 = QTableWidgetItem(f"#{row + 1}")
            c0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            c1 = QTableWidgetItem(name)
            c2 = QTableWidgetItem("无限循环 (-1)" if qty < 0 else f"{qty} 次")
            c2.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, c0)
            self.table.setItem(row, 1, c1)
            self.table.setItem(row, 2, c2)

    def _on_add_item(self) -> None:
        idx = self.item_combo.currentIndex()
        if idx < 0 or idx >= len(self._current_items):
            return
        name = str(self._current_items[idx].get("name") or "")
        if not name:
            return
        qty = int(self.spin_qty.value())
        self._queues.setdefault(self._current_dep, []).append((name, qty))
        self._render_table()
        self.error_lbl.setText("")

    def _move_selected(self, delta: int) -> None:
        row = self.table.currentRow()
        entries = self._queues.get(self._current_dep) or []
        target = row + delta
        if row < 0 or row >= len(entries) or target < 0 or target >= len(entries):
            return
        entries[row], entries[target] = entries[target], entries[row]
        self._render_table()
        self.table.selectRow(target)

    def _on_delete_selected(self) -> None:
        row = self.table.currentRow()
        entries = self._queues.get(self._current_dep) or []
        if 0 <= row < len(entries):
            entries.pop(row)
            self._render_table()

    def validate(self) -> bool:
        if self._is_queue_mode() and not any(self._queues.get(dep) for dep in DEPARTMENTS):
            self.error_lbl.setText("静态队列模式下至少需要给一个制造台添加物品")
            return False
        mode = "queue" if self._is_queue_mode() else "profit"
        queue = {
            dep: [[name, int(qty)] for name, qty in self._queues.get(dep) or []]
            for dep in DEPARTMENTS
        }
        self.result_data = (mode, queue, int(self.game_level_spin.value()))
        return True


class AccountBatchRunner(QObject):
    """按顺序对多个账号执行 run_cloud.py 收菜，避免多个云游戏会话互相抢占。"""

    running_changed = Signal(bool)
    loop_state_changed = Signal(bool, float)
    account_changed = Signal(str)
    log_received = Signal(str)
    batch_finished = Signal(dict)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._queue: list[str] = []
        self._current_id = ""
        self._current_name = ""
        self._buf = b""
        self._stopped = False
        self._active = False
        self._results: dict[str, str] = {}
        self._final_status = ""
        self._detected_levels: dict[str, int] = {}
        self._detected_plan_targets: dict[str, str] = {}
        self._mode = "run"
        self._current_plan_mode = "profit"
        self._current_queue_file: Path | None = None
        self._current_ammo_plan_path: Path | None = None
        self._ammo_exchange_markers: list[str] = []
        self._current_timers: dict[str, int] = {}
        self._current_benches: dict[str, dict[str, object]] = {}
        self._current_full = False
        self._loop_enabled = False
        self._loop_account_ids: list[str] = []
        self._due_map: dict[str, float] = {}
        self._loop_timer = QTimer(self)
        self._loop_timer.setSingleShot(True)
        self._loop_timer.timeout.connect(self._on_loop_timer)

    @property
    def is_running(self) -> bool:
        return (
            self._proc is not None
            or self._active
            or (self._loop_enabled and not self._stopped)
        )

    @property
    def is_looping(self) -> bool:
        return self._loop_enabled and not self._stopped

    @property
    def current_id(self) -> str:
        return self._current_id

    def start(
        self,
        account_ids: list[str],
        mode: str = "run",
        loop: bool = False,
        *,
        queue_ids: list[str] | None = None,
        initial_due_map: dict[str, float] | None = None,
    ) -> bool:
        if self.is_running or not account_ids:
            return False
        self._queue = list(account_ids if queue_ids is None else queue_ids)
        self._mode = str(mode or "run")
        self._stopped = False
        self._active = True
        self._results = {}
        self._loop_enabled = bool(loop)
        self._loop_account_ids = list(account_ids)
        self._due_map = {aid: 0.0 for aid in account_ids}
        if initial_due_map:
            for aid, due_ts in initial_due_map.items():
                if aid in self._due_map:
                    self._due_map[aid] = float(due_ts)
        self.running_changed.emit(True)
        if self._queue:
            self._start_next()
        else:
            # 没有到期的账号时直接进入等待态；若开启了自动监测，_finish_batch 会计算下一次触发时间。
            self._finish_batch()
        return True

    def stop(self) -> None:
        self._stopped = True
        self._loop_enabled = False
        self._loop_timer.stop()
        self._queue.clear()
        self._due_map.clear()
        proc = self._proc
        if proc is not None:
            self.log_received.emit("[账号] 正在停止当前收菜任务...")
            proc.terminate()
            QTimer.singleShot(2500, lambda p=proc: p.kill() if p.state() != QProcess.ProcessState.NotRunning else None)
        else:
            was_active = self._active
            self._active = False
            self._current_id = ""
            self.loop_state_changed.emit(False, 0.0)
            self.running_changed.emit(False)
            if was_active:
                self.batch_finished.emit(dict(self._results))

    def _write_account_queue(self, path: Path, queue: dict) -> None:
        data: dict[str, object] = {}
        for dep in DEPARTMENTS:
            rows: list[list[object]] = []
            for row in queue.get(dep) or []:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    name = str(row[0]).strip()
                    if not name:
                        continue
                    try:
                        qty = int(row[1])
                    except (TypeError, ValueError):
                        qty = -1
                    rows.append([name, qty])
            data[dep] = rows
        data.update(
            {
                "auto_exit_cloud_on_wait": True,
                "cloud_exit_min_wait": 600,
                "cloud_wake_lead_seconds": 150,
                "cloud_keepalive_interval": 180,
                "stash_full_retry_interval": 1800,
                "notify_webhook_url": "",
            }
        )
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def _start_next(self) -> None:
        while not self._stopped and self._queue:
            account_id = self._queue.pop(0)
            account = find_account(account_id)
            if account is None:
                continue
            name = str(account.get("name") or account_id)
            if not has_session(account_id):
                update_account(
                    account_id,
                    last_run=_now_text(),
                    last_status="failed",
                    last_message="未登录：请先点击「登录」扫码",
                )
                self._results[account_id] = "failed"
                self.account_changed.emit(account_id)
                continue

            out_dir = account_dir(account_id) / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S")
            out_dir.mkdir(parents=True, exist_ok=True)
            ammo_plan_path: Path | None = None
            ammo_exchange = account.get("ammo_exchange") or {}
            if self._mode == "run" and bool(ammo_exchange.get("pending")):
                try:
                    min_profit = int(ammo_exchange.get("min_profit") or 10000)
                    plan = fetch_ammo_exchange_plan(min_profit=min_profit)
                    targets = plan.get("targets") or []
                    if targets:
                        ammo_plan_path = out_dir / "ammo_exchange_plan.json"
                        ammo_plan_path.write_text(
                            json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
                        )
                        self.log_received.emit(
                            f"[{name}] 待兑换子弹状态：{plan_summary(plan)}"
                        )
                    else:
                        update_account(
                            account_id,
                            ammo_exchange={
                                "pending": False,
                                "last_done_date": datetime.now().strftime("%Y-%m-%d"),
                                "last_result": "API 暂无可兑换目标（净利润需超过 10000 哈夫币）",
                            },
                        )
                        self.log_received.emit(
                            f"[{name}] 待兑换子弹状态：API 暂无可兑换目标，已清除状态"
                        )
                except Exception as exc:
                    self.log_received.emit(f"[{name}] 拉取子弹兑换清单失败，保留待执行状态: {exc}")
            running_message = (
                "正在收菜并兑换子弹..." if ammo_plan_path is not None else "正在收菜..."
            )
            update_account(
                account_id,
                last_run=_now_text(),
                last_status="running",
                last_message=running_message,
                last_out_dir=str(out_dir),
            )
            self._current_id = account_id
            self._current_name = name
            self._buf = b""
            self._final_status = ""
            self._detected_levels = {}
            self._detected_plan_targets = {}
            self._current_timers = {}
            self._current_benches = {}
            self._current_full = False
            self._current_plan_mode = str(account.get("plan_mode") or "profit")
            self._current_queue_file = None
            self._current_ammo_plan_path = ammo_plan_path
            self._ammo_exchange_markers = []
            if isinstance(account.get("levels"), dict) and account.get("levels"):
                save_detected_bench_levels(account["levels"], source="account-cache")
            self.account_changed.emit(account_id)
            action_label = "收菜" if self._mode == "run" else "扫描"
            mode_label = "最高时薪" if self._current_plan_mode == "profit" else "独立静态队列"
            extra_label = " + 兑换子弹" if ammo_plan_path is not None else ""
            self.log_received.emit(
                f"[{name}] 开始{action_label}{extra_label}（{mode_label} · 独立会话 · 自动识别制造台等级）"
            )

            args = [
                "-X",
                "utf8",
                "-u",
                str(PROJECT_ROOT / "cloud" / "run_cloud.py"),
                "--mode",
                self._mode,
                "--plan-mode",
                self._current_plan_mode,
                "--session-in",
                str(session_path(account_id)),
                "--session-out",
                str(session_path(account_id)),
                "--account-name",
                name,
                "--out-dir",
                str(out_dir),
                "--task-timeout",
                "720",
            ]
            if self._current_plan_mode == "queue":
                queue_file = out_dir / "user_config.yaml"
                self._write_account_queue(queue_file, account.get("queue") or {})
                self._current_queue_file = queue_file
                args.extend(["--queue-file", str(queue_file)])
            if ammo_plan_path is not None:
                args.extend(["--ammo-plan", str(ammo_plan_path)])
            proc = QProcess(self)
            proc.setWorkingDirectory(str(PROJECT_ROOT))
            proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            proc.setProcessEnvironment(_child_env())
            proc.readyReadStandardOutput.connect(self._read_output)
            proc.finished.connect(self._on_finished)
            proc.errorOccurred.connect(self._on_error)
            self._proc = proc
            proc.start(sys.executable, args)
            return

        self._finish_batch()

    def _read_output(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._buf += bytes(proc.readAllStandardOutput())
        while b"\n" in self._buf:
            raw, self._buf = self._buf.split(b"\n", 1)
            line = raw.decode("utf-8", errors="replace").strip("\r")
            if not line:
                continue
            self.log_received.emit(f"[{self._current_name}] {line}")
            self._parse_line(line)

    def _parse_line(self, line: str) -> None:
        match = _RE_LEVELS.search(line)
        if match:
            levels: dict[str, int] = {}
            for label, lv in _RE_LEVELS.findall(line):
                dep = _LABEL_TO_DEP.get(label)
                if dep:
                    levels[dep] = max(1, min(3, int(lv)))
            if levels:
                self._detected_levels.update(levels)
                if self._current_id:
                    update_account(self._current_id, levels=levels)
                    self.account_changed.emit(self._current_id)
        bench = _RE_BENCH_LINE.match(line)
        if bench:
            dep = bench.group(1)
            rest = bench.group(2)
            previous_item = str((self._current_benches.get(dep) or {}).get("item") or "")
            started_match = _RE_STARTED_ITEM.search(rest)
            item_name = started_match.group(1).strip() if started_match else previous_item
            remain = _RE_REMAIN.search(rest)
            if remain:
                hh, mm, ss = int(remain.group(1)), int(remain.group(2)), int(remain.group(3))
                self._current_timers[dep] = hh * 3600 + mm * 60 + ss
                self._current_benches[dep] = {
                    "status": "crafting",
                    "remaining": self._current_timers[dep],
                    "note": rest,
                    "item": item_name,
                }
            elif "仓库满" in rest or "满仓" in rest:
                self._current_timers[dep] = 0
                self._current_full = True
                self._current_benches[dep] = {
                    "status": "stash_full",
                    "remaining": 0,
                    "note": rest,
                    "item": item_name,
                }
            elif "空闲中" in rest or "已完成" in rest:
                self._current_timers.setdefault(dep, 0)
                self._current_benches[dep] = {
                    "status": "completed" if "已完成" in rest else "idle",
                    "remaining": 0,
                    "note": rest,
                    "item": item_name,
                }
        plan_target = _RE_TOP1.search(line)
        if plan_target:
            dep = plan_target.group(1)
            self._detected_plan_targets[dep] = plan_target.group(2).strip()
        done = _RE_DONE.search(line)
        if done:
            self._final_status = done.group(1)
        if line.startswith("[AmmoExchange] "):
            self._ammo_exchange_markers.append(line.strip())
        if "login_required" in line and "页面登录态" in line:
            self._final_status = "login_required"

    def _on_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._proc
        if proc is None:
            return
        self._read_output()
        if self._buf.strip():
            line = self._buf.decode("utf-8", errors="replace").strip("\r")
            if line:
                self.log_received.emit(f"[{self._current_name}] {line}")
                self._parse_line(line)
        self._buf = b""
        proc.deleteLater()
        self._proc = None
        account_id = self._current_id
        self._current_id = ""
        current_plan_mode = self._current_plan_mode
        queue_file = self._current_queue_file
        self._current_queue_file = None

        if self._stopped:
            status = "stopped"
            message = "已手动停止"
        elif self._final_status == "login_required" or exit_code == 2:
            status = "login_required"
            message = "登录已失效，请点击「登录」重新扫码"
        elif exit_code == 0 and self._final_status in ("", "success"):
            status = "success"
            message = "收菜完成" if self._mode == "run" else "扫描完成"
        else:
            status = "failed"
            message = f"收菜失败（exit={exit_code}，status={self._final_status or 'unknown'}）"

        remove_from_loop = bool(
            account_id and self._loop_enabled and status == "login_required"
        )
        if remove_from_loop:
            self._loop_account_ids = [
                aid for aid in self._loop_account_ids if aid != account_id
            ]
            self._due_map.pop(account_id, None)
            message = "登录已失效，已从自动监测移除；请重新扫码登录后再启动"

        if account_id:
            updates: dict[str, object] = {
                "last_run": _now_text(),
                "last_status": status,
                "last_message": message,
            }
            if self._detected_levels:
                updates["levels"] = self._detected_levels
            if self._detected_plan_targets:
                updates["plan_targets"] = dict(self._detected_plan_targets)
            if self._ammo_exchange_markers:
                last_marker = self._ammo_exchange_markers[-1]
                if any(
                    marker.startswith("[AmmoExchange] OK")
                    for marker in self._ammo_exchange_markers
                ):
                    updates["ammo_exchange"] = {
                        "pending": False,
                        "last_done_date": datetime.now().strftime("%Y-%m-%d"),
                        "last_result": last_marker,
                    }
                elif any(
                    marker.startswith("[AmmoExchange] FAIL")
                    for marker in self._ammo_exchange_markers
                ):
                    updates["ammo_exchange"] = {"last_result": last_marker}
            if current_plan_mode == "queue" and queue_file is not None and queue_file.is_file():
                try:
                    queue_data = yaml.safe_load(queue_file.read_text(encoding="utf-8")) or {}
                    if isinstance(queue_data, dict):
                        new_queue: dict[str, list[list[object]]] = {}
                        for dep in DEPARTMENTS:
                            entries: list[list[object]] = []
                            for row in queue_data.get(dep) or []:
                                if isinstance(row, (list, tuple)) and len(row) >= 2:
                                    entries.append([str(row[0]), int(row[1])])
                            new_queue[dep] = entries
                        updates["queue"] = new_queue
                except Exception:
                    pass
            updates["timers"] = dict(self._current_timers)
            if self._current_benches:
                benches_payload: dict[str, dict[str, object]] = {}
                now_epoch = time.time()
                for dep in DEPARTMENTS:
                    item = self._current_benches.get(dep)
                    if not isinstance(item, dict):
                        continue
                    bench_status = str(item.get("status") or "")
                    remaining = int(item.get("remaining") or 0)
                    benches_payload[dep] = {
                        "status": bench_status,
                        "remaining": remaining if bench_status == "crafting" else 0,
                        "finish_ts": now_epoch + remaining if bench_status == "crafting" and remaining > 0 else 0.0,
                        "note": str(item.get("note") or ""),
                        "item": str(item.get("item") or ""),
                    }
                if benches_payload:
                    updates["benches"] = benches_payload
            if self._loop_enabled and not remove_from_loop:
                due_ts = self._compute_next_due(status, account_id)
                self._due_map[account_id] = due_ts
                updates["next_due"] = datetime.fromtimestamp(due_ts).astimezone().isoformat(timespec="seconds")
                message = f"{message}，下次监测 {datetime.fromtimestamp(due_ts).strftime('%H:%M:%S')}"
                updates["last_message"] = message
            else:
                updates["next_due"] = ""
            update_account(account_id, **updates)
            self._results[account_id] = status
            self.account_changed.emit(account_id)
            self.log_received.emit(f"[{self._current_name}] {message}")

        if self._stopped:
            self._finish_batch()
        else:
            QTimer.singleShot(400, self._start_next)

    def _on_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.state() == QProcess.ProcessState.NotRunning:
            self._on_finished(-1, QProcess.ExitStatus.CrashExit)

    def _compute_next_due(self, status: str, account_id: str = "") -> float:
        now = time.time()
        if status != "success":
            return now + 1800.0
        account = find_account(account_id) if account_id else None
        smart_enabled = bool((account or {}).get("save_cloud_time_mode", True))
        if smart_enabled and (self._current_benches or self._current_timers):
            benches: dict[str, dict[str, object]] = {}
            for dep, item in self._current_benches.items():
                if not isinstance(item, dict):
                    continue
                bench_status = str(item.get("status") or "")
                try:
                    remaining = int(item.get("remaining") or self._current_timers.get(dep) or 0)
                except (TypeError, ValueError):
                    remaining = 0
                if bench_status == "crafting" and remaining > 0:
                    benches[dep] = {
                        "status": "crafting",
                        "remaining": remaining,
                        "finish_ts": now + remaining,
                    }
                else:
                    benches[dep] = {
                        "status": bench_status or "idle",
                        "remaining": 0,
                        "finish_ts": 0.0,
                    }
            due_now, due_ts, reason = compute_smart_entry_due(
                benches,
                self._current_timers,
                now,
            )
            if due_now:
                print(f"[账号] 省云模式：{reason}，30 秒后进入")
                return now + 30.0
            delay = due_ts - now + 30.0
            print(
                f"[账号] 省云模式：{reason}，"
                f"下次进入 {datetime.fromtimestamp(due_ts).strftime('%H:%M:%S')}"
            )
            return now + max(30.0, min(delay, 24 * 3600.0))
        future = [sec for sec in self._current_timers.values() if sec > 0]
        if future:
            delay = min(future) + 30.0
        elif self._current_full:
            delay = 1800.0
        else:
            delay = 300.0
        return now + max(30.0, min(delay, 24 * 3600.0))

    def _schedule_loop_next(self) -> None:
        if not self._loop_enabled or self._stopped:
            return
        now = time.time()
        valid_ids: list[str] = []
        for aid in self._loop_account_ids:
            account = find_account(aid)
            if account is None or not account.get("enabled") or not has_session(aid):
                continue
            valid_ids.append(aid)
            self._due_map.setdefault(aid, now)
        if not valid_ids:
            self._loop_enabled = False
            self.loop_state_changed.emit(False, 0.0)
            self.running_changed.emit(False)
            return
        next_due = min(self._due_map.get(aid, now) for aid in valid_ids)
        delay_ms = int(max(1.0, next_due - time.time()) * 1000)
        self._loop_timer.start(min(delay_ms, 24 * 3600 * 1000))
        self.log_received.emit(
            f"[账号] 已开启实时监测：下次自动收菜 {datetime.fromtimestamp(next_due).strftime('%H:%M:%S')}"
        )
        self.loop_state_changed.emit(True, next_due)

    def recalculate_waiting_due(self) -> None:
        """省云时长模式开关变化时，重新计算等待中账号的下次进入时间。"""
        if not self._loop_enabled or self._stopped or self._proc is not None:
            return
        if self._active or self._queue:
            return
        now_ts = time.time()
        for account_id in self._loop_account_ids:
            account = find_account(account_id)
            if account is None or not account.get("enabled") or not has_session(account_id):
                continue
            due_now, due_ts, _reason = evaluate_account_due(account)
            if due_now:
                self._due_map[account_id] = now_ts
            elif due_ts is not None:
                self._due_map[account_id] = float(due_ts)
        self._schedule_loop_next()

    def _on_loop_timer(self) -> None:
        if not self._loop_enabled or self._stopped:
            return
        now = time.time()
        due_ids: list[str] = []
        for aid in self._loop_account_ids:
            account = find_account(aid)
            if account is None or not account.get("enabled") or not has_session(aid):
                continue
            if self._due_map.get(aid, 0.0) <= now + 5.0:
                due_ids.append(aid)
        if not due_ids:
            self._schedule_loop_next()
            return
        self._results = {}
        self._queue = list(due_ids)
        self._active = True
        self.log_received.emit("[账号] 到达制造完成时间，开始下一轮自动收菜...")
        self._start_next()

    def _finish_batch(self) -> None:
        if not self._active:
            return
        self._active = False
        self._current_id = ""
        summary = dict(self._results)
        self._results = {}
        self.batch_finished.emit(summary)
        if self._loop_enabled and not self._stopped:
            self._schedule_loop_next()
            return
        self.loop_state_changed.emit(False, 0.0)
        self.running_changed.emit(False)


class AccountLoginRunner(QObject):
    """为指定账号启动独立登录外壳并导出一个账号专用的 session.b64。"""

    running_changed = Signal(bool)
    account_changed = Signal(str)
    log_received = Signal(str)
    finished = Signal(str, int, bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._account_id = ""
        self._buf = b""
        self._login_started_ts = 0.0

    @property
    def is_running(self) -> bool:
        return self._proc is not None

    @property
    def current_id(self) -> str:
        return self._account_id

    def start(self, account_id: str) -> bool:
        if self._proc is not None:
            return False
        account = find_account(account_id)
        if account is None:
            return False
        name = str(account.get("name") or account_id)
        login_profile_root = account_dir(account_id) / "login-profile"
        shutil.rmtree(login_profile_root, ignore_errors=True)
        profile_dir = login_profile_root / "WebView2"
        profile_dir.mkdir(parents=True, exist_ok=True)

        update_account(account_id, last_status="logging_in", last_message="等待扫码登录...")
        self._account_id = account_id
        self._buf = b""
        self._login_started_ts = time.time()
        self.account_changed.emit(account_id)
        self.log_received.emit(f"[{name}] 正在打开扫码登录窗口，请使用该账号的 QQ/微信扫码...")

        args = [
            "-X",
            "utf8",
            "-u",
            str(PROJECT_ROOT / "cloud" / "session_cli.py"),
            "login",
            "--out",
            str(session_path(account_id)),
            "--profile",
            str(profile_dir),
            "--timeout",
            "600",
            "--port",
            "0",
        ]
        proc = QProcess(self)
        proc.setWorkingDirectory(str(PROJECT_ROOT))
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setProcessEnvironment(_child_env())
        proc.readyReadStandardOutput.connect(self._read_output)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_error)
        self._proc = proc
        self.running_changed.emit(True)
        proc.start(sys.executable, args)
        return True

    def stop(self) -> None:
        proc = self._proc
        if proc is not None:
            self.log_received.emit("[账号] 正在关闭登录窗口...")
            proc.terminate()
            QTimer.singleShot(2500, lambda p=proc: p.kill() if p.state() != QProcess.ProcessState.NotRunning else None)

    def _read_output(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._buf += bytes(proc.readAllStandardOutput())
        while b"\n" in self._buf:
            raw, self._buf = self._buf.split(b"\n", 1)
            line = raw.decode("utf-8", errors="replace").strip("\r")
            if line:
                account = find_account(self._account_id)
                name = str((account or {}).get("name") or self._account_id)
                self.log_received.emit(f"[{name}] {line}")

    def _on_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        proc = self._proc
        if proc is None:
            return
        self._read_output()
        proc.deleteLater()
        self._proc = None
        account_id = self._account_id
        self._account_id = ""
        shutil.rmtree(account_dir(account_id) / "login-profile", ignore_errors=True)

        recent_session = False
        sess_path = session_path(account_id)
        try:
            recent_session = (
                sess_path.is_file()
                and sess_path.stat().st_size > 0
                and sess_path.stat().st_mtime >= self._login_started_ts - 2.0
            )
        except OSError:
            recent_session = False
        ok = (exit_code == 0 and has_session(account_id)) or recent_session
        if ok:
            update_account(
                account_id,
                last_login=_now_text(),
                last_status="logged_in",
                last_message="登录成功，已保存独立会话",
            )
        else:
            update_account(
                account_id,
                last_status="login_failed",
                last_message="登录未完成或等待扫码超时",
            )
        self.account_changed.emit(account_id)
        self.running_changed.emit(False)
        self.finished.emit(account_id, exit_code, ok)

    def _on_error(self, _error: QProcess.ProcessError) -> None:
        proc = self._proc
        if proc is not None and proc.state() == QProcess.ProcessState.NotRunning:
            self._on_finished(-1, QProcess.ExitStatus.CrashExit)


class AccountsPage(ScrollArea):
    """多账号管理页面：独立登录会话、顺序批量收菜、单账号收菜。"""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.setObjectName("accountsPage")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self.batch_runner = AccountBatchRunner(self)
        self.login_runner = AccountLoginRunner(self)

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 18, 24, 22)
        layout.setSpacing(12)

        top = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(TitleLabel("多账号收菜管理", container))
        self.sub_lbl = CaptionLabel(
            "每个账号使用独立登录会话与独立临时 WebView2；按顺序执行，避免同一台电脑同时占用多个云游戏流。"
            "制造台等级在每次收菜时自动识别，并按等级选择可用配方。",
            container,
        )
        self.sub_lbl.setWordWrap(True)
        title_col.addWidget(self.sub_lbl)
        top.addLayout(title_col, 1)
        self.btn_refresh = PushButton(FluentIcon.SYNC, "刷新", container)
        top.addWidget(self.btn_refresh)
        layout.addLayout(top)

        toolbar = CardWidget(container)
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(16, 10, 16, 10)
        tb.setSpacing(10)
        self.btn_add = PrimaryPushButton(FluentIcon.ADD, "添加账号", toolbar)
        self.btn_run_all = PrimaryPushButton(FluentIcon.PLAY, "全部收菜（自动监测）", toolbar)
        self.btn_stop = PushButton(FluentIcon.CLOSE, "停止", toolbar)
        self.btn_stop.setEnabled(False)
        self.summary_lbl = CaptionLabel("", toolbar)
        tb.addWidget(self.btn_add)
        tb.addWidget(self.btn_run_all)
        tb.addWidget(self.btn_stop)
        tb.addSpacing(8)
        tb.addWidget(self.summary_lbl, 1)
        layout.addWidget(toolbar)

        self.rows_card = CardWidget(container)
        self.rows_layout = QVBoxLayout(self.rows_card)
        self.rows_layout.setContentsMargins(14, 12, 14, 14)
        self.rows_layout.setSpacing(10)
        self.empty_lbl = CaptionLabel("还没有账号，点击「添加账号」后扫码登录。", self.rows_card)
        self.rows_layout.addWidget(self.empty_lbl)
        layout.addWidget(self.rows_card)

        log_card = CardWidget(container)
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(14, 10, 14, 12)
        log_layout.setSpacing(8)
        log_layout.addWidget(StrongBodyLabel("账号运行日志", log_card))
        self.log_view = TextEdit(log_card)
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(170)
        self.log_view.setMaximumHeight(230)
        log_layout.addWidget(self.log_view)
        layout.addWidget(log_card)
        layout.addStretch(1)

        self._row_widgets: dict[str, QWidget] = {}
        self._countdown_labels: dict[str, CaptionLabel] = {}
        self._accounts_snapshot: dict[str, dict] = {}

        self.btn_add.clicked.connect(self._on_add_account)
        self.btn_run_all.clicked.connect(self._on_run_all)
        self.btn_stop.clicked.connect(self._on_stop)
        self.btn_refresh.clicked.connect(self.reload_accounts)

        self.batch_runner.running_changed.connect(self._on_running_changed)
        self.batch_runner.loop_state_changed.connect(lambda _on, _due: self.reload_accounts())
        self.batch_runner.account_changed.connect(lambda _id: self.reload_accounts())
        self.batch_runner.log_received.connect(self._append_log)
        self.batch_runner.batch_finished.connect(self._on_batch_finished)

        self.login_runner.running_changed.connect(self._on_running_changed)
        self.login_runner.account_changed.connect(lambda _id: self.reload_accounts())
        self.login_runner.log_received.connect(self._append_log)
        self.login_runner.finished.connect(self._on_login_finished)
        self.state.settings_updated.connect(self._on_settings_updated_for_loop)

        self.reload_accounts()
        self._accounts_mtime = 0.0
        self._daily_exchange_timer = QTimer(self)
        self._daily_exchange_timer.setInterval(30000)
        self._daily_exchange_timer.timeout.connect(self._check_daily_ammo_exchange)
        self._daily_exchange_timer.start()
        QTimer.singleShot(1500, self._check_daily_ammo_exchange)
        self._accounts_poll = QTimer(self)
        self._accounts_poll.setInterval(2000)
        self._accounts_poll.timeout.connect(self._poll_account_file)
        self._accounts_poll.start()
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._tick_countdowns)
        self._countdown_timer.start()

    def _tick_countdowns(self) -> None:
        if not self._countdown_labels:
            return
        looping = self.batch_runner.is_looping
        now = datetime.now().astimezone()
        for aid, label in self._countdown_labels.items():
            account = self._accounts_snapshot.get(aid) or {}
            if not looping or not account.get("enabled"):
                label.setText("")
                continue
            due_text = str(account.get("next_due") or "")
            if not due_text:
                label.setText("下次自动监测：等待当前轮次完成...")
                continue
            try:
                due = datetime.fromisoformat(due_text)
                delta = max(0.0, (due - now).total_seconds())
            except Exception:
                label.setText("")
                continue
            if delta <= 0:
                label.setText("下次自动监测：即将开始")
            else:
                sec = int(delta)
                label.setText(f"下次自动监测：{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d} 后")

    def _poll_account_file(self) -> None:
        if self.batch_runner.is_running or self.login_runner.is_running:
            return
        try:
            mtime = ACCOUNTS_CONFIG_PATH.stat().st_mtime
        except OSError:
            return
        if mtime != self._accounts_mtime:
            self.reload_accounts()

    def refresh_theme(self) -> None:
        pal = surface_palette()
        self.sub_lbl.setStyleSheet(f"color: {pal['muted']};")

    def _append_log(self, line: str) -> None:
        self.log_view.append(line)
        self.state.log_received.emit(line)

    def _on_settings_updated_for_loop(self, _settings: dict) -> None:
        self.batch_runner.recalculate_waiting_due()

    def _on_running_changed(self, _running: bool) -> None:
        busy = self.batch_runner.is_running or self.login_runner.is_running
        self.btn_add.setEnabled(not busy)
        self.btn_run_all.setEnabled(not busy)
        self.btn_stop.setEnabled(busy)
        self.reload_accounts()

    def _status_text(self, account: dict, *, looping: bool = False) -> tuple[str, tuple[str, str, str]]:
        status = str(account.get("last_status") or "")
        if status == "running":
            return "收菜中", ("rgba(59,130,246,0.20)", "#60A5FA", "rgba(59,130,246,0.45)")
        if looping and status in ("", "success", "stopped", "logged_in"):
            return "自动监测中", ("rgba(16,185,129,0.16)", "#34D399", "rgba(16,185,129,0.35)")
        if status == "logging_in":
            return "等待扫码", ("rgba(245,158,11,0.22)", "#FBBF24", "rgba(245,158,11,0.50)")
        if status == "success":
            return "收菜成功", ("rgba(16,185,129,0.16)", "#34D399", "rgba(16,185,129,0.35)")
        if status == "login_required":
            return "登录已失效", ("rgba(245,158,11,0.22)", "#FBBF24", "rgba(245,158,11,0.50)")
        if status == "login_failed":
            return "登录未完成", ("rgba(239,68,68,0.18)", "#F87171", "rgba(239,68,68,0.40)")
        if status == "failed":
            return "收菜失败", ("rgba(239,68,68,0.18)", "#F87171", "rgba(239,68,68,0.40)")
        if status == "stopped":
            return "已停止", ("rgba(148,163,184,0.16)", "#CBD5E1", "rgba(148,163,184,0.30)")
        if has_session(str(account.get("id") or "")):
            return "已保存登录", ("rgba(16,185,129,0.16)", "#34D399", "rgba(16,185,129,0.35)")
        return "未登录", ("rgba(148,163,184,0.16)", "#CBD5E1", "rgba(148,163,184,0.30)")

    def _status_badge(self, text: str, colors: tuple[str, str, str]) -> QLabel:
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bg, fg, border = colors
        label.setStyleSheet(
            badge_stylesheet(bg, fg, border)
        )
        return label

    def reload_accounts(self) -> None:
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._row_widgets = {}
        self._countdown_labels = {}
        try:
            self._accounts_mtime = ACCOUNTS_CONFIG_PATH.stat().st_mtime
        except OSError:
            self._accounts_mtime = 0.0
        accounts = load_accounts()
        self._accounts_snapshot = {str(a.get("id")): a for a in accounts}
        looping = self.batch_runner.is_looping
        summary = f"账号总数：{len(accounts)} · 已启用：{sum(1 for a in accounts if a.get('enabled'))}"
        if looping:
            summary += " · 自动监测中"
        self.summary_lbl.setText(summary)
        if not accounts:
            self.empty_lbl = CaptionLabel("还没有账号，点击「添加账号」后扫码登录。", self.rows_card)
            self.rows_layout.addWidget(self.empty_lbl)
            self.rows_layout.addStretch(1)
            return

        busy = self.batch_runner.is_running or self.login_runner.is_running
        for account in accounts:
            row = self._make_account_row(account, busy=busy)
            self.rows_layout.addWidget(row)
            self._row_widgets[str(account.get("id"))] = row
        self.rows_layout.addStretch(1)

    def _make_account_row(self, account: dict, *, busy: bool) -> QWidget:
        account_id = str(account.get("id") or "")
        card = CardWidget(self.rows_card)
        root = QHBoxLayout(card)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(12)

        chk = CheckBox(card)
        chk.setChecked(bool(account.get("enabled", True)))
        chk.setEnabled(not busy)
        chk.stateChanged.connect(
            lambda state, aid=account_id: update_account(aid, enabled=bool(state))
        )
        root.addWidget(chk)

        name_col = QVBoxLayout()
        name_col.setSpacing(2)
        name_lbl = StrongBodyLabel(str(account.get("name") or account_id), card)
        name_lbl.setMaximumWidth(150)
        name_lbl.setWordWrap(True)
        last_msg = str(account.get("last_message") or "尚未运行")
        msg_lbl = CaptionLabel(last_msg, card)
        msg_lbl.setMaximumWidth(150)
        msg_lbl.setWordWrap(True)
        name_col.addWidget(name_lbl)
        name_col.addWidget(msg_lbl)
        root.addLayout(name_col, 1)

        status_col = QVBoxLayout()
        status_col.setSpacing(3)
        badge_text, badge_colors = self._status_text(account, looping=self.batch_runner.is_looping)
        badge = self._status_badge(badge_text, badge_colors)
        status_col.addWidget(badge, 0, Qt.AlignmentFlag.AlignLeft)
        levels = account.get("levels") or {}
        if account.get("last_run"):
            lv_text = " · ".join(f"{DEPARTMENT_LABELS[dep]} Lv.{levels.get(dep, 1)}" for dep in DEPARTMENTS)
            lv_lbl = CaptionLabel(lv_text, card)
            lv_lbl.setMaximumWidth(330)
            lv_lbl.setWordWrap(True)
        else:
            lv_lbl = CaptionLabel("等级：首次收菜时自动识别", card)
            lv_lbl.setMaximumWidth(330)
            lv_lbl.setWordWrap(True)
        status_col.addWidget(lv_lbl)
        mode_text = "联机最高时薪" if str(account.get("plan_mode") or "profit") == "profit" else "独立静态队列"
        game_level = int(account.get("game_level") or 0)
        game_level_text = f"行动等级：Lv.{game_level}" if game_level > 0 else "行动等级：未设置（配置中填写）"
        status_col.addWidget(CaptionLabel(f"规划模式：{mode_text} · {game_level_text}", card))
        exchange_state = account.get("ammo_exchange") or {}
        if bool(exchange_state.get("pending")):
            targets = exchange_state.get("targets") or []
            target_names = "、".join(str(row.get("name") or "") for row in targets if isinstance(row, dict))
            pending_text = f"待兑换子弹：{target_names}" if target_names else "待兑换子弹：打开时从 API 获取"
            pending_lbl = CaptionLabel(pending_text, card)
            pending_lbl.setWordWrap(True)
            pending_lbl.setMaximumWidth(360)
            pending_lbl.setStyleSheet("color: #FBBF24;")
            status_col.addWidget(pending_lbl)
        last_run = _fmt_ts(str(account.get("last_run") or ""), fallback="从未运行")
        status_col.addWidget(CaptionLabel(f"上次运行：{last_run}", card))
        countdown_lbl = CaptionLabel("", card)
        status_col.addWidget(countdown_lbl)
        self._countdown_labels[account_id] = countdown_lbl
        root.addLayout(status_col, 2)

        btn_cfg = PushButton(FluentIcon.SETTING, "配置", card)
        btn_login = PushButton(FluentIcon.PEOPLE, "登录", card)
        btn_run = PushButton(FluentIcon.PLAY, "收菜", card)
        btn_del = PushButton(FluentIcon.DELETE, "删除", card)
        for btn in (btn_cfg, btn_login, btn_run, btn_del):
            btn.setFixedWidth(78)
        btn_cfg.setEnabled(not busy)
        btn_login.setEnabled(not busy)
        btn_run.setEnabled(not busy and has_session(account_id))
        btn_del.setEnabled(not busy)
        btn_cfg.clicked.connect(lambda _=False, aid=account_id: self._on_config(aid))
        btn_login.clicked.connect(lambda _=False, aid=account_id: self._on_login(aid))
        btn_run.clicked.connect(lambda _=False, aid=account_id: self._on_run_one(aid))
        btn_del.clicked.connect(lambda _=False, aid=account_id: self._on_delete(aid))
        root.addWidget(btn_cfg)
        root.addWidget(btn_login)
        root.addWidget(btn_run)
        root.addWidget(btn_del)
        return card

    def _check_daily_ammo_exchange(self) -> None:
        try:
            result = mark_daily_ammo_exchange()
        except Exception as exc:
            self._append_log(f"[定时] 检查每日子弹兑换状态失败: {exc}")
            return
        if result.get("changed"):
            self._append_log(
                f"[定时] 已为 {result.get('changed')} 个 24 级以上账号添加今日子弹兑换状态"
                f"（API 目标 {len((result.get('plan') or {}).get('targets') or [])} 项）"
            )
            self.reload_accounts()
        elif result.get("error"):
            self._append_log(f"[定时] 今日子弹兑换状态 API 拉取失败: {result.get('error')}")

    def _on_add_account(self) -> None:
        if self.batch_runner.is_running or self.login_runner.is_running:
            self.state.toast_requested.emit("warning", "有任务正在运行", "请先等待或停止当前任务")
            return
        accounts = load_accounts()
        default_name = f"账号 {len(accounts) + 1}"
        dlg = AccountNameDialog(default_name, self)
        if not dlg.exec():
            return
        account = new_account(dlg.account_name)
        self.reload_accounts()
        self._on_login(str(account["id"]))

    def _on_login(self, account_id: str) -> None:
        if self.batch_runner.is_running or self.login_runner.is_running:
            self.state.toast_requested.emit("warning", "有任务正在运行", "请先等待或停止当前任务")
            return
        if self.login_runner.start(account_id):
            self.log_view.append(f"[账号] 开始登录账号：{account_id}")
        else:
            self.state.toast_requested.emit("warning", "登录未启动", "无法启动登录进程")

    def _on_config(self, account_id: str) -> None:
        if self.batch_runner.is_running or self.login_runner.is_running:
            self.state.toast_requested.emit("warning", "有任务正在运行", "请先等待或停止当前任务")
            return
        account = find_account(account_id)
        if account is None:
            return
        dlg = AccountConfigDialog(account, self)
        if not dlg.exec() or dlg.result_data is None:
            return
        mode, queue, game_level = dlg.result_data
        update_account(account_id, plan_mode=mode, queue=queue, game_level=game_level)
        self.reload_accounts()
        text = "联机最高时薪（按本账号识别等级）" if mode == "profit" else "独立静态制造队列"
        self.state.toast_requested.emit("success", "账号配置已保存", f"{account.get('name')}：{text}")

    def _on_run_one(self, account_id: str) -> None:
        if self.batch_runner.is_running or self.login_runner.is_running:
            self.state.toast_requested.emit("warning", "有任务正在运行", "请先等待或停止当前任务")
            return
        if not has_session(account_id):
            self.state.toast_requested.emit("warning", "账号未登录", "请先点击「登录」扫码并保存会话")
            return
        self.log_view.clear()
        self.batch_runner.start([account_id])

    def start_all_accounts(self, mode: str = "run", loop: bool = False) -> bool:
        """点击「全部收菜」时按系统真实时间 + 各账号制造台状态筛选到期账号。

        - 现在到期的账号立即加入本轮队列；
        - 制造台仍在制造 / 未到失败重试时间的账号跳过，不打开云游戏；
        - 自动监测模式下，被跳过的账号仍保留在监测列表，并按其到期时间安排下一次运行；
        - 登录失效、停用、无会话的账号直接排除并记录原因。
        """
        if self.batch_runner.is_running or self.login_runner.is_running or self.state.is_running:
            self.state.toast_requested.emit("warning", "有任务正在运行", "请先等待或停止当前任务")
            return False
        accounts = load_accounts()
        now = datetime.now().astimezone()
        now_ts = now.timestamp()
        monitor_ids: list[str] = []
        due_ids: list[str] = []
        due_map: dict[str, float] = {}
        skipped: list[tuple[str, str]] = []
        for account in accounts:
            account_id = str(account.get("id") or "")
            name = str(account.get("name") or account_id)
            if not account_id:
                continue
            if not account.get("enabled") or not has_session(account_id):
                reason = "账号已停用" if not account.get("enabled") else "未保存登录会话"
                skipped.append((name, reason))
                continue
            should_run, due_ts, reason = evaluate_account_due(account, now)
            if str(account.get("last_status") or "") == "login_required":
                skipped.append((name, reason))
                continue
            monitor_ids.append(account_id)
            due_map[account_id] = now_ts if should_run else float(due_ts or now_ts)
            if should_run:
                due_ids.append(account_id)
                self._append_log(f"[账号] 到期执行 {name}：{reason}")
            else:
                skipped.append((name, reason))
                if loop and due_ts:
                    try:
                        update_account(
                            account_id,
                            next_due=datetime.fromtimestamp(due_ts).astimezone().isoformat(timespec="seconds"),
                        )
                    except Exception:
                        pass

        if not monitor_ids:
            self.state.toast_requested.emit(
                "warning",
                "没有可运行的账号",
                "账号均未启用、未登录或登录已失效",
            )
            return False

        self.log_view.clear()
        for name, reason in skipped:
            self._append_log(f"[账号] 跳过 {name}：{reason}")

        if loop:
            self._append_log(
                f"[账号] 系统时间 {now.strftime('%H:%M:%S')}：立即执行 {len(due_ids)} 个到期账号，"
                f"跳过 {len(skipped)} 个未到期/不可用账号；继续自动监测 {len(monitor_ids)} 个账号"
            )
            ok = self.batch_runner.start(
                monitor_ids,
                mode=mode,
                loop=True,
                queue_ids=due_ids,
                initial_due_map=due_map,
            )
            if ok:
                if due_ids:
                    self.state.toast_requested.emit(
                        "info",
                        "多账号自动监测已启动",
                        f"本轮执行 {len(due_ids)} 个到期账号，其余账号按各自制造时间自动跳过等待",
                    )
                else:
                    next_ts = min(due_map.values()) if due_map else now_ts
                    self.state.toast_requested.emit(
                        "info",
                        "自动监测已开启，本轮无需收菜",
                        f"没有到期账号，下次自动收菜 {datetime.fromtimestamp(next_ts).strftime('%H:%M:%S')}",
                    )
            return ok

        if not due_ids:
            self.state.toast_requested.emit(
                "info",
                "没有到期的账号",
                "已按系统时间和制造台状态跳过全部账号",
            )
            return False
        self._append_log(
            f"[账号] 系统时间 {now.strftime('%H:%M:%S')}：单次批量仅执行 {len(due_ids)} 个到期账号"
            f"（模式={mode}），跳过 {len(skipped)} 个账号"
        )
        return self.batch_runner.start(due_ids, mode=mode, loop=False)

    def _on_run_all(self) -> None:
        self.start_all_accounts("run", loop=True)

    def _on_stop(self) -> None:
        self.batch_runner.stop()
        self.login_runner.stop()

    def _on_login_finished(self, account_id: str, _exit_code: int, ok: bool) -> None:
        account = find_account(account_id)
        name = str((account or {}).get("name") or account_id)
        if ok:
            self.state.toast_requested.emit("success", "账号登录成功", f"{name} 的登录会话已保存")
        else:
            self.state.toast_requested.emit("warning", "账号登录未完成", f"{name} 未检测到有效登录，可重试登录")
        self.reload_accounts()

    def _on_batch_finished(self, results: dict) -> None:
        success = sum(1 for v in results.values() if v == "success")
        failed = sum(1 for v in results.values() if v != "success")
        self.append_batch_summary(success, failed)
        if self.batch_runner.is_looping:
            self._append_log("[账号] 实时监测中：等待各账号的下一个制造完成时间...")
            self.reload_accounts()
            return
        self.state.toast_requested.emit(
            "success" if failed == 0 else "warning",
            "全部账号收菜完成",
            f"成功 {success} 个，失败/跳过 {failed} 个",
        )
        self.reload_accounts()

    def append_batch_summary(self, success: int, failed: int) -> None:
        self._append_log(f"[账号] 批量收菜结束：成功 {success} 个，失败/跳过 {failed} 个")

    def _on_delete(self, account_id: str) -> None:
        if self.batch_runner.is_running or self.login_runner.is_running:
            self.state.toast_requested.emit("warning", "有任务正在运行", "请先停止当前任务再删除账号")
            return
        account = find_account(account_id)
        if account is None:
            return
        dlg = DeleteAccountDialog(str(account.get("name") or account_id), self)
        if not dlg.exec():
            return
        delete_account(account_id)
        self.reload_accounts()
        self.state.toast_requested.emit("info", "账号已删除", f"已删除 {account.get('name') or account_id}")
