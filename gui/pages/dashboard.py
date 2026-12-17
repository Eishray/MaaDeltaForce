from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont, QImage, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon,
    IconWidget,
    IndeterminateProgressBar,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TextEdit,
    TitleLabel,
    TransparentToolButton,
)

from agent.accounts import evaluate_account_due, load_accounts, update_account
from agent.craft_service import DEPARTMENTS, DEPARTMENT_LABELS
from gui.log_formatter import LogEntry, render_log_html
from gui.state import AppState, BenchState, PREVIEW_REFRESH_PRESETS, normalize_preview_interval_ms
from gui.theme import DEPT_COLORS, DEPT_SUBTITLES, badge_stylesheet, format_seconds, surface_palette


class BenchCard(CardWidget):
    """单个特勤处制造台状态卡片。"""

    def __init__(self, dep: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dep = dep
        self.setFixedHeight(112)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        accent = DEPT_COLORS.get(dep, "#00C896")

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 11, 14, 11)
        root.setSpacing(6)

        # Header row: color bar + title + status badge
        top = QHBoxLayout()
        top.setSpacing(8)

        dot = QFrame(self)
        dot.setFixedSize(4, 20)
        dot.setStyleSheet(f"background-color: {accent}; border-radius: 2px;")
        top.addWidget(dot)

        title_col = QVBoxLayout()
        title_col.setSpacing(0)
        self.title_lbl = StrongBodyLabel(DEPARTMENT_LABELS[dep], self)
        self.sub_lbl = CaptionLabel(DEPT_SUBTITLES.get(dep, dep), self)
        title_col.addWidget(self.title_lbl)
        title_col.addWidget(self.sub_lbl)
        top.addLayout(title_col)
        top.addStretch(1)

        self.badge_lbl = QLabel("待扫描", self)
        self.badge_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.badge_lbl)
        root.addLayout(top)

        # Main metric row (countdown or status)
        self.timer_lbl = QLabel("--:--:--", self)
        font = QFont("Consolas", 19, QFont.Weight.Bold)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.timer_lbl.setFont(font)
        root.addWidget(self.timer_lbl)

        # Bottom recommendation row
        bot = QHBoxLayout()
        bot.setSpacing(4)
        self.rec_lbl = CaptionLabel("推荐: 未刷新", self)
        self.rec_lbl.setWordWrap(False)
        self.profit_lbl = CaptionLabel("", self)
        self.profit_lbl.setStyleSheet(f"color: {accent}; font-weight: 600;")
        bot.addWidget(self.rec_lbl, 1)
        bot.addWidget(self.profit_lbl)
        root.addLayout(bot)

    def update_state(
        self,
        state: BenchState,
        top_cand: dict | None,
        planned_name: str = "",
        account_mode: bool = False,
    ) -> None:
        pal = surface_palette()
        self.sub_lbl.setStyleSheet(f"color: {pal['muted']};")
        self.rec_lbl.setStyleSheet(f"color: {pal['muted']};")
        self.timer_lbl.setStyleSheet(f"color: {'#F8FAFC' if pal['log_bg'] == '#0D1117' else '#0F172A'};")

        if state.status == "crafting":
            self.badge_lbl.setText("制造中")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(16, 185, 129, 0.16)", "#34D399", "rgba(16, 185, 129, 0.35)")
            )
            self.timer_lbl.setText(format_seconds(state.remaining_sec))
        elif state.status == "claiming":
            self.badge_lbl.setText("领取中")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(245, 158, 11, 0.22)", "#FBBF24", "rgba(245, 158, 11, 0.50)")
            )
            self.timer_lbl.setText("CLAIM…")
        elif state.status == "starting":
            self.badge_lbl.setText("开造中")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(139, 92, 246, 0.20)", "#A78BFA", "rgba(139, 92, 246, 0.45)")
            )
            self.timer_lbl.setText("CRAFT…")
        elif state.status == "idle":
            self.badge_lbl.setText("空闲中")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(56, 189, 248, 0.16)", "#38BDF8", "rgba(56, 189, 248, 0.35)")
            )
            self.timer_lbl.setText("IDLE")
        elif state.status == "completed":
            self.badge_lbl.setText("待领取")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(245, 158, 11, 0.18)", "#FBBF24", "rgba(245, 158, 11, 0.40)")
            )
            self.timer_lbl.setText("READY")
        elif state.status == "stash_full":
            self.badge_lbl.setText("仓库满")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(239, 68, 68, 0.18)", "#F87171", "rgba(239, 68, 68, 0.45)")
            )
            self.timer_lbl.setText("FULL")
        else:
            self.badge_lbl.setText("待扫描")
            self.badge_lbl.setStyleSheet(
                badge_stylesheet("rgba(148, 163, 184, 0.14)", "#94A3B8", "rgba(148, 163, 184, 0.28)")
            )
            self.timer_lbl.setText("--:--:--")

        actual = str(getattr(state, "item_name", "") or "").strip()
        planned = str(planned_name or "").strip()
        if actual:
            short_name = actual if len(actual) <= 12 else (actual[:11] + "…")
            prefix = {
                "crafting": "制造中",
                "claiming": "领取中",
                "starting": "开造中",
            }.get(state.status, "物品")
            self.rec_lbl.setText(f"{prefix}: {short_name}")
            self.rec_lbl.setToolTip(f"当前物品: {actual}")
            self.profit_lbl.setText("")
        elif planned:
            short_name = planned if len(planned) <= 12 else (planned[:11] + "…")
            self.rec_lbl.setText(f"目标: {short_name}")
            self.rec_lbl.setToolTip(f"该账号当前规划目标: {planned}")
            self.profit_lbl.setText("")
        elif account_mode:
            self.rec_lbl.setText("未记录物品")
            self.rec_lbl.setToolTip("等待该账号下次运行后记录制造物品")
            self.profit_lbl.setText("")
        elif top_cand:
            name = str(top_cand.get("game_name", ""))
            short_name = name if len(name) <= 10 else (name[:9] + "…")
            pph = round(float(top_cand.get("profit_per_hour", 0)))
            self.rec_lbl.setText(short_name)
            self.rec_lbl.setToolTip(f"Top1 推荐: {name} (+{pph:,}/h)")
            self.profit_lbl.setText(f"+{pph:,}/h")
        else:
            self.rec_lbl.setText("未刷新行情")
            self.rec_lbl.setToolTip("")
            self.profit_lbl.setText("")


class DashboardPage(ScrollArea):
    """总览与控制主界面。"""

    jump_to_logs = Signal()
    craft_setup_requested = Signal()
    multi_account_run_requested = Signal(str)

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self.setObjectName("dashboardPage")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget(self)
        container.setStyleSheet("background: transparent;")
        self.setWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(20, 14, 20, 16)
        layout.setSpacing(10)

        # 1. Hero Header Card
        self.hero_card = CardWidget(container)
        hero_layout = QVBoxLayout(self.hero_card)
        hero_layout.setContentsMargins(18, 12, 18, 12)
        hero_layout.setSpacing(8)

        hero_top = QHBoxLayout()
        hero_top.setSpacing(12)

        hero_titles = QVBoxLayout()
        hero_titles.setSpacing(2)
        self.hero_title = SubtitleLabel("特勤处自动化控制台", self.hero_card)
        self.hero_sub = CaptionLabel(
            "MaaFramework + WebView2 后台云游戏自动化 · 实时联机最高时薪制造 · 满仓保护（方案 A）",
            self.hero_card,
        )
        hero_titles.addWidget(self.hero_title)
        hero_titles.addWidget(self.hero_sub)
        hero_top.addLayout(hero_titles, 1)

        badges_col = QHBoxLayout()
        badges_col.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        badges_col.setSpacing(8)
        self.run_badge = QLabel("● 待命", self.hero_card)
        self.run_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.env_badge = QLabel("PROD 生产后台", self.hero_card)
        self.env_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badges_col.addWidget(self.run_badge)
        badges_col.addWidget(self.env_badge)
        hero_top.addLayout(badges_col)
        hero_layout.addLayout(hero_top)

        # Running indicator bar
        self.progress_bar = IndeterminateProgressBar(self.hero_card)
        self.progress_bar.setVisible(False)
        hero_layout.addWidget(self.progress_bar)

        # Primary action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_loop = PrimaryPushButton(FluentIcon.PLAY, "启动无人值守循环", self.hero_card)
        self.btn_loop.setFixedHeight(34)
        self.btn_once = PushButton(FluentIcon.SYNC, "单次收菜并制造", self.hero_card)
        self.btn_once.setFixedHeight(34)
        self.btn_dry = PushButton(FluentIcon.VIEW, "仅扫描状态", self.hero_card)
        self.btn_dry.setFixedHeight(34)
        self.btn_stop = PushButton(FluentIcon.CLOSE, "停止任务", self.hero_card)
        self.btn_stop.setFixedHeight(34)
        self.btn_stop.setEnabled(False)
        self.btn_craft_setup = PushButton(FluentIcon.EDIT, "制造配置", self.hero_card)
        self.btn_craft_setup.setFixedHeight(34)
        self.btn_craft_setup.setToolTip("配置四个制造台等级，并按等级选择要制造的物品")

        btn_row.addWidget(self.btn_loop)
        btn_row.addWidget(self.btn_once)
        btn_row.addWidget(self.btn_dry)
        btn_row.addWidget(self.btn_stop)
        btn_row.addWidget(self.btn_craft_setup)
        btn_row.addStretch(1)
        hero_layout.addLayout(btn_row)
        layout.addWidget(self.hero_card)

        # 2. Stash Full Warning Banner (hidden when no alert)
        self.alert_card = CardWidget(container)
        self.alert_card.setVisible(False)
        alert_layout = QHBoxLayout(self.alert_card)
        alert_layout.setContentsMargins(18, 12, 18, 12)
        alert_layout.setSpacing(12)
        alert_icon = IconWidget(FluentIcon.INFO, self.alert_card)
        alert_icon.setFixedSize(20, 20)
        self.alert_text = BodyLabel("", self.alert_card)
        self.alert_text.setWordWrap(True)
        self.btn_clear_alert = PushButton("我已清仓，解除告警", self.alert_card)
        alert_layout.addWidget(alert_icon)
        alert_layout.addWidget(self.alert_text, 1)
        alert_layout.addWidget(self.btn_clear_alert)
        layout.addWidget(self.alert_card)

        # 3. Quick Environment & CloudShell Toolbar Card
        toolbar_card = CardWidget(container)
        tb_layout = QHBoxLayout(toolbar_card)
        tb_layout.setContentsMargins(16, 8, 16, 8)
        tb_layout.setSpacing(10)

        self.lbl_env = CaptionLabel("运行环境", toolbar_card)
        self.combo_env = ComboBox(toolbar_card)
        self.combo_env.addItems(["prod (生产后台)", "dev (调试 CDP 9229)"])
        self.combo_env.setFixedWidth(165)
        if not self.state.is_release_mode:
            tb_layout.addWidget(self.lbl_env)
            tb_layout.addWidget(self.combo_env)
        else:
            self.lbl_env.hide()
            self.combo_env.hide()

        tb_layout.addWidget(CaptionLabel("规划模式", toolbar_card))
        self.combo_mode = ComboBox(toolbar_card)
        self.combo_mode.addItems(["联机最高时薪", "静态队列 (user_config)"])
        self.combo_mode.setFixedWidth(180)
        tb_layout.addWidget(self.combo_mode)

        tb_layout.addStretch(1)

        self.btn_shell = PushButton(FluentIcon.GLOBE, "启动云游戏外壳", toolbar_card)
        self.btn_enter = PushButton(FluentIcon.HOME, "自动进特勤处", toolbar_card)
        self.btn_exit_cloud = PushButton(FluentIcon.POWER_BUTTON, "退出云游戏", toolbar_card)
        self.btn_snap = PushButton(FluentIcon.CAMERA, "刷新截图", toolbar_card)
        tb_layout.addWidget(self.btn_shell)
        tb_layout.addWidget(self.btn_enter)
        tb_layout.addWidget(self.btn_exit_cloud)
        tb_layout.addWidget(self.btn_snap)
        layout.addWidget(toolbar_card)

        # 4. 4-Bench Live Row (1x4 sleek KPI strip)
        self._account_combo_ids: list[str] = []
        self._account_combo_sig: list[tuple[str, str]] = []
        self._selected_account_id = ""
        self._account_manual_selection = False

        sec_hdr = QHBoxLayout()
        sec_hdr.addWidget(StrongBodyLabel("特勤处制造台状态", container))
        sec_hdr.addStretch(1)
        self.snapshot_hint = CaptionLabel("行情快照: --", container)
        sec_hdr.addWidget(self.snapshot_hint)
        layout.addLayout(sec_hdr)

        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        account_row.addWidget(CaptionLabel("当前账号", container))
        self.combo_account = ComboBox(container)
        self.combo_account.setMinimumWidth(190)
        self.combo_account.setMaximumWidth(320)
        account_row.addWidget(self.combo_account)
        self.chk_save_cloud_time = CheckBox("省钱模式", container)
        self.chk_save_cloud_time.setToolTip(
            "按当前账号单独设置：开启后技术中心/制药台完工不单独触发进入；"
            "工作台/防具台完工时间相差不超过 1 小时时等待合并进入。"
            "关闭后该账号恢复任一制造台完工即触发进入。"
        )
        account_row.addWidget(self.chk_save_cloud_time)
        self.account_hint = CaptionLabel("", container)
        self.account_hint.setWordWrap(False)
        account_row.addWidget(self.account_hint, 1)
        layout.addLayout(account_row)

        self.bench_row_widget = QWidget(container)
        self.bench_row_widget.setStyleSheet("background: transparent;")
        grid = QGridLayout(self.bench_row_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.bench_cards: dict[str, BenchCard] = {}
        for idx, dep in enumerate(DEPARTMENTS):
            card = BenchCard(dep, self.bench_row_widget)
            self.bench_cards[dep] = card
            grid.addWidget(card, 0, idx)
        layout.addWidget(self.bench_row_widget)

        # 5. Bottom Split: Live Screenshot Preview + Mini Log Stream
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        # Left: Screenshot Preview Card
        self.preview_card = CardWidget(container)
        preview_card = self.preview_card
        pv_layout = QVBoxLayout(preview_card)
        pv_layout.setContentsMargins(14, 10, 14, 12)
        pv_layout.setSpacing(8)

        pv_hdr = QHBoxLayout()
        pv_hdr.setSpacing(8)
        pv_hdr.addWidget(StrongBodyLabel("实时画面预览", preview_card))
        self.preview_meta = CaptionLabel("暂无截图", preview_card)
        pv_hdr.addWidget(self.preview_meta)
        pv_hdr.addStretch(1)

        self.chk_auto_preview = CheckBox("自动刷新", preview_card)
        self.combo_preview_interval = ComboBox(preview_card)
        for _ms, label in PREVIEW_REFRESH_PRESETS:
            self.combo_preview_interval.addItem(label)
        self.combo_preview_interval.setFixedWidth(156)
        self.combo_preview_interval.setToolTip("选择实时画面预览的自动刷新频率")

        self.btn_pv_refresh = TransparentToolButton(FluentIcon.SYNC, preview_card)
        self.btn_pv_refresh.setToolTip("立即抓取当前云游戏画面")

        pv_hdr.addWidget(self.chk_auto_preview)
        pv_hdr.addWidget(self.combo_preview_interval)
        pv_hdr.addWidget(self.btn_pv_refresh)
        pv_layout.addLayout(pv_hdr)

        self.preview_label = QLabel("点击「刷新截图」或运行任务后自动显示最新画面", preview_card)
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(360, 210)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pv_layout.addWidget(self.preview_label, 1)
        bottom_row.addWidget(preview_card, 11)

        # Right: Compact Live Log Card
        log_card = CardWidget(container)
        lg_layout = QVBoxLayout(log_card)
        lg_layout.setContentsMargins(14, 10, 14, 12)
        lg_layout.setSpacing(8)

        lg_hdr = QHBoxLayout()
        lg_hdr.addWidget(StrongBodyLabel("实时运行动态", log_card))
        lg_hdr.addStretch(1)
        self.btn_open_logs = PushButton("完整日志", log_card)
        self.btn_open_logs.setFixedHeight(26)
        lg_hdr.addWidget(self.btn_open_logs)
        lg_layout.addLayout(lg_hdr)

        self.mini_log = TextEdit(log_card)
        self.mini_log.setReadOnly(True)
        self.mini_log.setMinimumHeight(210)
        mini_font = QFont()
        mini_font.setFamilies(["Consolas", "Microsoft YaHei UI", "Segoe UI Emoji"])
        mini_font.setPointSize(9)
        self.mini_log.setFont(mini_font)
        self._mini_log_count = 0
        lg_layout.addWidget(self.mini_log, 1)
        bottom_row.addWidget(log_card, 9)

        layout.addLayout(bottom_row, 1)

        self._last_pixmap_path: str = ""
        self._last_pixmap: QPixmap | None = None

        self._connect_signals()
        self.refresh_theme()
        self._sync_controls_from_settings()
        self._refresh_benches()
        self._refresh_stash_alert(self.state.stash_alert)
        cap = self.state._latest_capture_path()
        if cap.is_file():
            self._update_preview(str(cap))

    def _connect_signals(self) -> None:
        self.btn_loop.clicked.connect(self._on_start_loop)
        self.btn_once.clicked.connect(self._on_start_once)
        self.btn_dry.clicked.connect(self._on_start_dry)
        self.btn_stop.clicked.connect(self.state.stop_maa_task)
        self.btn_shell.clicked.connect(lambda: self.state.launch_cloud_shell())
        self.btn_enter.clicked.connect(lambda: self.state.start_maa_task("EnterBlackSiteEntry", "自动进入特勤处"))
        self.btn_exit_cloud.clicked.connect(lambda: self.state.start_maa_task("ExitCloudGameEntry", "退出云游戏"))
        self.btn_snap.clicked.connect(self.state.capture_now)
        self.btn_pv_refresh.clicked.connect(self.state.capture_now)
        self.btn_clear_alert.clicked.connect(self.state.clear_stash_alert)
        self.btn_open_logs.clicked.connect(self.jump_to_logs.emit)
        self.btn_craft_setup.clicked.connect(self.craft_setup_requested.emit)

        self.combo_env.currentIndexChanged.connect(self._on_env_changed)
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)
        self.chk_auto_preview.stateChanged.connect(self._on_auto_preview_toggled)
        self.combo_preview_interval.currentIndexChanged.connect(self._on_preview_preset_changed)
        self.chk_save_cloud_time.stateChanged.connect(self._on_save_cloud_time_toggled)
        self.combo_account.activated.connect(self._on_account_combo_activated)
        self._account_refresh_timer = QTimer(self)
        self._account_refresh_timer.setInterval(1000)
        self._account_refresh_timer.timeout.connect(self._refresh_benches)
        self._account_refresh_timer.start()

        self.state.task_state_changed.connect(self._on_task_state_changed)
        self.state.benches_updated.connect(self._refresh_benches)
        self.state.profit_plan_updated.connect(lambda _: self._refresh_benches())
        self.state.stash_alert_updated.connect(self._refresh_stash_alert)
        self.state.screenshot_updated.connect(self._update_preview)
        self.state.screenshot_image_updated.connect(self._update_preview_image)
        self.state.log_entry_received.connect(self._append_mini_log)
        self.state.settings_updated.connect(lambda _: self._sync_controls_from_settings())

    def refresh_theme(self) -> None:
        pal = surface_palette()
        self.hero_sub.setStyleSheet(f"color: {pal['muted']};")
        self.snapshot_hint.setStyleSheet(f"color: {pal['muted']};")
        self.preview_meta.setStyleSheet(f"color: {pal['muted']};")
        self.preview_label.setStyleSheet(
            f"background-color: {pal['subtle_bg']};"
            f"border: 1px solid {pal['subtle_border']};"
            f"border-radius: 8px; color: {pal['muted']};"
        )
        self.mini_log.setStyleSheet(
            f"QTextEdit {{ background-color: {pal['log_bg']}; color: {pal['log_fg']}; "
            f"border: 1px solid {pal['subtle_border']}; border-radius: 8px; padding: 8px; line-height: 1.45; }}"
        )
        self.alert_card.setStyleSheet(
            f"CardWidget {{ background-color: {pal['warn_bg']}; border: 1px solid {pal['warn_border']}; border-radius: 10px; }}"
        )
        self.alert_text.setStyleSheet(f"color: {pal['warn_fg']}; font-weight: 600;")
        self._on_task_state_changed(self.state.is_running, self.state._current_task_label)
        self._refresh_benches()

    def _sync_controls_from_settings(self) -> None:
        env = str(self.state.gui_settings.get("env", "prod"))
        mode = str(self.state.gui_settings.get("plan_mode", "profit"))

        self.combo_env.blockSignals(True)
        self.combo_env.setCurrentIndex(1 if env == "dev" else 0)
        self.combo_env.blockSignals(False)

        self.combo_mode.blockSignals(True)
        self.combo_mode.setCurrentIndex(0 if mode == "profit" else 1)
        self.combo_mode.blockSignals(False)
        self._sync_mode_control()

        auto_pv = bool(self.state.gui_settings.get("preview_auto_refresh", False))
        pv_ms = normalize_preview_interval_ms(self.state.gui_settings)
        preset_idx = next(
            (i for i, (ms, _) in enumerate(PREVIEW_REFRESH_PRESETS) if ms == pv_ms),
            2,
        )
        self.chk_auto_preview.blockSignals(True)
        self.chk_auto_preview.setChecked(auto_pv)
        self.chk_auto_preview.blockSignals(False)
        self.combo_preview_interval.blockSignals(True)
        self.combo_preview_interval.setCurrentIndex(preset_idx)
        self.combo_preview_interval.setEnabled(auto_pv)
        self.combo_preview_interval.blockSignals(False)

        if self._has_saved_accounts():
            self.btn_loop.setText("全部账号自动收菜")
            self.btn_loop.setToolTip("首次按顺序运行所有账号，之后按各账号制造完成时间自动监测并继续收菜")
            self.btn_once.setText("全部账号单次收菜")
            self.btn_dry.setText("全部账号仅扫描")
        else:
            self.btn_loop.setText("启动无人值守循环")
            self.btn_once.setText("单次收菜并制造")
            self.btn_dry.setText("仅扫描状态")

        if self.state.is_release_mode:
            ctrl = str(self.state.gui_settings.get("controller", "auto"))
            badge_txt = f"v{self.state.app_version} · 本地客户端" if ctrl == "native" else f"v{self.state.app_version} · 后台云游戏"
            self.env_badge.setText(badge_txt)
            self.env_badge.setStyleSheet(
                badge_stylesheet("rgba(16, 185, 129, 0.16)", "#34D399", "rgba(16, 185, 129, 0.35)")
            )
        elif env == "dev":
            self.env_badge.setText("DEV · CDP 9229")
            self.env_badge.setStyleSheet(
                badge_stylesheet("rgba(167, 139, 250, 0.16)", "#C4B5FD", "rgba(167, 139, 250, 0.35)")
            )
        else:
            self.env_badge.setText("PROD · 后台模式")
            self.env_badge.setStyleSheet(
                badge_stylesheet("rgba(16, 185, 129, 0.16)", "#34D399", "rgba(16, 185, 129, 0.35)")
            )

    def _on_env_changed(self, idx: int) -> None:
        self.state.save_gui_settings({"env": "dev" if idx == 1 else "prod"})

    def _on_mode_changed(self, idx: int) -> None:
        if self._has_saved_accounts():
            return
        self.state.save_gui_settings({"plan_mode": "profit" if idx == 0 else "queue"})

    def _on_save_cloud_time_toggled(self, _state: int) -> None:
        if not self._selected_account_id:
            return
        enabled = self.chk_save_cloud_time.isChecked()
        account = update_account(self._selected_account_id, save_cloud_time_mode=enabled)
        if account is None:
            return
        # 通知账号页重新计算等待中的下次进入时间（如果有自动监测在运行）
        self.state.settings_updated.emit(dict(self.state.gui_settings))
        self.state.toast_requested.emit(
            "info",
            f"{account.get('name') or self._selected_account_id} · 省钱模式已"
            + ("开启" if enabled else "关闭"),
            (
                "技术中心/制药台不单独触发；工作台/防具台相差 1 小时内合并进入"
                if enabled
                else "恢复任一制造台完工即触发进入"
            ),
        )
        self._refresh_benches()

    def _on_auto_preview_toggled(self, _state: int) -> None:
        enabled = self.chk_auto_preview.isChecked()
        self.combo_preview_interval.setEnabled(enabled)
        self.state.save_gui_settings({"preview_auto_refresh": enabled})
        if enabled:
            self.state.capture_preview_frame()

    def _on_preview_preset_changed(self, idx: int) -> None:
        if 0 <= idx < len(PREVIEW_REFRESH_PRESETS):
            ms = PREVIEW_REFRESH_PRESETS[idx][0]
            self.state.save_gui_settings({"preview_refresh_interval_ms": ms})

    def _has_saved_accounts(self) -> bool:
        try:
            return bool(load_accounts())
        except Exception:
            return False

    def _on_start_loop(self) -> None:
        if self._has_saved_accounts():
            self.multi_account_run_requested.emit("loop")
            return
        is_profit = self.state.gui_settings.get("plan_mode", "profit") == "profit"
        task = "BlackSiteProfitLoopEntry" if is_profit else "BlackSiteCraftLoopEntry"
        label = "联机最高时薪循环挂机" if is_profit else "静态队列循环挂机"
        self.state.start_maa_task(task, label)

    def _on_start_once(self) -> None:
        if self._has_saved_accounts():
            self.multi_account_run_requested.emit("run")
            return
        is_profit = self.state.gui_settings.get("plan_mode", "profit") == "profit"
        task = "BlackSiteProfitCraftEntry" if is_profit else "BlackSiteAutoCraftEntry"
        label = "单次联机收菜与制造" if is_profit else "单次静态队列制造"
        self.state.start_maa_task(task, label)

    def _on_start_dry(self) -> None:
        if self._has_saved_accounts():
            self.multi_account_run_requested.emit("dry-run")
            return
        is_profit = self.state.gui_settings.get("plan_mode", "profit") == "profit"
        task = "BlackSiteProfitCraftEntry" if is_profit else "BlackSiteAutoCraftEntry"
        self.state.start_maa_task(task, "仅识别状态 (Dry-Run)", dry_run=True)

    def _on_task_state_changed(self, running: bool, label: str) -> None:
        self.progress_bar.setVisible(running)
        self.btn_loop.setEnabled(not running)
        self.btn_once.setEnabled(not running)
        self.btn_dry.setEnabled(not running)
        self.btn_enter.setEnabled(not running)
        self.btn_exit_cloud.setEnabled(not running)
        self.btn_stop.setEnabled(running)

        if running:
            self.run_badge.setText(f"● 运行中 · {label}")
            self.run_badge.setStyleSheet(
                badge_stylesheet("rgba(0, 200, 150, 0.20)", "#34D399", "rgba(0, 200, 150, 0.45)")
            )
        else:
            self.run_badge.setText("● 待命")
            self.run_badge.setStyleSheet(
                badge_stylesheet("rgba(148, 163, 184, 0.16)", "#CBD5E1", "rgba(148, 163, 184, 0.30)")
            )

    @staticmethod
    def _parse_account_ts(value: object) -> float | None:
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

    def _pick_nearest_account(self, accounts: list[dict]) -> str:
        """默认选择预计收菜时间最近的账号；无有效时间时退回第一个账号。"""
        now = datetime.now().astimezone()
        best_id = ""
        best_ts: float | None = None
        for account in accounts:
            audit_id = str(account.get("id") or "")
            if not audit_id:
                continue
            due_now, due_ts, _reason = evaluate_account_due(account, now)
            if due_now:
                candidate = now.timestamp()
            elif due_ts is not None:
                candidate = float(due_ts)
            else:
                continue
            if best_ts is None or candidate < best_ts:
                best_ts = candidate
                best_id = audit_id
        if best_id:
            return best_id
        for account in accounts:
            if account.get("enabled") and str(account.get("id") or ""):
                return str(account.get("id"))
        return str((accounts[0] if accounts else {}).get("id") or "")

    def _refresh_account_selector(self, accounts: list[dict]) -> None:
        signature = [
            (str(account.get("id") or ""), str(account.get("name") or account.get("id") or ""))
            for account in accounts
        ]
        if signature != self._account_combo_sig:
            self.combo_account.blockSignals(True)
            self.combo_account.clear()
            for _account_id, name in signature:
                self.combo_account.addItem(name)
            self.combo_account.blockSignals(False)
            self._account_combo_sig = signature
            self._account_combo_ids = [item[0] for item in signature]

        if not accounts:
            self._selected_account_id = ""
            self._account_manual_selection = False
            self.combo_account.blockSignals(True)
            self.combo_account.setCurrentIndex(-1)
            self.combo_account.blockSignals(False)
            return

        if self._selected_account_id not in self._account_combo_ids:
            self._account_manual_selection = False
        if self._account_manual_selection and self._selected_account_id in self._account_combo_ids:
            chosen = self._selected_account_id
        else:
            chosen = self._pick_nearest_account(accounts)
        try:
            index = self._account_combo_ids.index(chosen)
        except ValueError:
            index = 0
            chosen = self._account_combo_ids[0] if self._account_combo_ids else ""
        self._selected_account_id = chosen
        self.combo_account.blockSignals(True)
        self.combo_account.setCurrentIndex(index)
        self.combo_account.blockSignals(False)

    def _on_account_combo_activated(self, index: int) -> None:
        if 0 <= index < len(self._account_combo_ids):
            self._selected_account_id = self._account_combo_ids[index]
            self._account_manual_selection = True
            self._refresh_benches()

    def _bench_states_for_account(self, account: dict) -> dict[str, BenchState]:
        raw = account.get("benches") if isinstance(account.get("benches"), dict) else {}
        timers = account.get("timers") if isinstance(account.get("timers"), dict) else {}
        status = str(account.get("last_status") or "")
        last_run_ts = self._parse_account_ts(account.get("last_run"))
        now_ts = datetime.now().astimezone().timestamp()
        result: dict[str, BenchState] = {}
        for dep in DEPARTMENTS:
            bench = BenchState(dep=dep)
            item = raw.get(dep) if isinstance(raw.get(dep), dict) else None
            if item:
                bench.item_name = str(item.get("item") or "")
            item_status = str((item or {}).get("status") or "")
            if item and item_status in ("crafting", "completed", "idle", "stash_full"):
                bench.status = item_status
                bench.note = str(item.get("note") or "")
                remaining = int(item.get("remaining") or 0)
                finish_ts = float(item.get("finish_ts") or 0.0)
                if item_status == "crafting":
                    rem = int(round(finish_ts - now_ts)) if finish_ts > 0 else remaining
                    if rem <= 0 and (finish_ts > 0 or remaining > 0):
                        bench.status = "completed"
                        bench.note = "预计已完工，待领取"
                        bench.remaining_sec = 0
                        bench.finish_ts = 0.0
                    else:
                        bench.remaining_sec = max(0, rem)
                        bench.finish_ts = finish_ts
                else:
                    bench.remaining_sec = 0
                    bench.finish_ts = 0.0
                result[dep] = bench
                continue

            timer = 0
            try:
                timer = max(0, int(timers.get(dep) or 0))
            except (TypeError, ValueError):
                timer = 0
            if status == "success":
                if timer > 0:
                    finish_ts = (last_run_ts + timer) if last_run_ts is not None else 0.0
                    rem = int(round(finish_ts - now_ts)) if finish_ts > 0 else timer
                    if rem > 0:
                        bench.status = "crafting"
                        bench.remaining_sec = rem
                        bench.finish_ts = finish_ts
                    else:
                        bench.status = "completed"
                        bench.note = "预计已完工，待领取"
                else:
                    bench.status = "idle"
                    bench.note = "当前空闲"
            elif status == "login_required":
                bench.note = "登录已失效，待重新登录"
            elif status == "failed":
                bench.note = "最近一次运行失败，等待重试"
            else:
                bench.note = "等待运行扫描"
            result[dep] = bench
        return result

    def _sync_mode_control(self, accounts: list[dict] | None = None, selected: dict | None = None) -> None:
        """多账号模式下显示当前所选账号的规划模式；无账号时仍控制旧的全局设置。"""
        if accounts is None:
            accounts = load_accounts()
        if accounts:
            if selected is None:
                selected = next(
                    (a for a in accounts if str(a.get("id") or "") == self._selected_account_id),
                    None,
                )
            if selected is None:
                wanted = self._pick_nearest_account(accounts)
                selected = next(
                    (a for a in accounts if str(a.get("id") or "") == wanted),
                    accounts[0],
                )
            mode = str((selected or {}).get("plan_mode") or "profit")
            enabled = False
            tooltip = "各账号独立配置规划模式；这里只显示当前所选账号的模式，请在「账号」页面修改。"
        else:
            mode = str(self.state.gui_settings.get("plan_mode", "profit"))
            enabled = True
            tooltip = "单账号模式的规划策略。"
        self.combo_mode.blockSignals(True)
        self.combo_mode.setCurrentIndex(0 if mode == "profit" else 1)
        self.combo_mode.setEnabled(enabled)
        self.combo_mode.setToolTip(tooltip)
        self.combo_mode.blockSignals(False)

    def _refresh_benches(self) -> None:
        accounts = load_accounts()
        self._refresh_account_selector(accounts)
        deps_plan = (self.state.profit_plan or {}).get("departments") or {}
        ts = (self.state.profit_plan or {}).get("generated_at_text", "--")
        self.snapshot_hint.setText(f"行情快照: {ts}")

        selected: dict | None = None
        for account in accounts:
            if str(account.get("id") or "") == self._selected_account_id:
                selected = account
                break

        if selected is None:
            self.chk_save_cloud_time.blockSignals(True)
            self.chk_save_cloud_time.setChecked(True)
            self.chk_save_cloud_time.setEnabled(False)
            self.chk_save_cloud_time.blockSignals(False)
            self._sync_mode_control(accounts, None)
            self.account_hint.setText(
                "尚未添加账号，当前显示全局最近一次扫描状态" if not accounts else ""
            )
            self.account_hint.setToolTip("")
            for dep in DEPARTMENTS:
                cands = deps_plan.get(dep) or []
                top_cand = cands[0] if cands else None
                self.bench_cards[dep].update_state(self.state.benches[dep], top_cand)
            return

        self.chk_save_cloud_time.blockSignals(True)
        self.chk_save_cloud_time.setChecked(bool(selected.get("save_cloud_time_mode", True)))
        self.chk_save_cloud_time.setEnabled(True)
        self.chk_save_cloud_time.blockSignals(False)

        now = datetime.now().astimezone()
        due_now, due_ts, reason = evaluate_account_due(selected, now)
        status_map = {
            "success": "收菜成功",
            "failed": "收菜失败",
            "login_required": "登录已失效",
            "running": "正在运行",
            "stopped": "已停止",
            "": "尚未运行",
        }
        status_text = status_map.get(str(selected.get("last_status") or ""), "未知")
        plan_text = (
            "联机最高时薪"
            if str(selected.get("plan_mode") or "profit") == "profit"
            else "独立静态队列"
        )
        hint_parts = [
            str(selected.get("name") or selected.get("id") or ""),
            status_text,
            plan_text,
        ]
        if reason:
            hint_parts.append(reason)
        if due_now:
            hint_parts.append("当前到期")
        elif due_ts is not None:
            hint_parts.append(f"下次收菜 {datetime.fromtimestamp(due_ts).strftime('%H:%M:%S')}")
        self.account_hint.setText(" · ".join(hint_parts))
        self.account_hint.setToolTip(" · ".join(hint_parts))

        bench_states = self._bench_states_for_account(selected)
        plan_targets = selected.get("plan_targets") if isinstance(selected.get("plan_targets"), dict) else {}
        for dep in DEPARTMENTS:
            self.bench_cards[dep].update_state(
                bench_states[dep],
                None,
                str(plan_targets.get(dep) or ""),
                account_mode=True,
            )
        self._sync_mode_control(accounts, selected)

    def _refresh_stash_alert(self, alert: dict) -> None:
        blocked = (alert or {}).get("blocked_departments") or {}
        if not blocked:
            self.alert_card.setVisible(False)
            return
        names = "、".join(
            f"{info.get('label', dep)}({info.get('reason', '仓库空间不足')})"
            for dep, info in blocked.items()
        )
        self.alert_text.setText(f"仓库空间不足告警：{names} —— 已安全跳过该部门，其余部门继续运行，请上线清仓。")
        self.alert_card.setVisible(True)

    def _render_pixmap(self, pix: QPixmap, timestamp_text: str) -> None:
        if pix.isNull():
            return
        self._last_pixmap = pix
        target_size = self.preview_label.size()
        if target_size.width() < 200:
            target_size.setWidth(480)
            target_size.setHeight(270)
        scaled = pix.scaled(
            target_size.width() - 8,
            target_size.height() - 8,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation
            if self.state._preview_timer.isActive() and self.state._preview_timer.interval() <= 500
            else Qt.TransformationMode.SmoothTransformation,
        )
        self.preview_label.setPixmap(scaled)
        self.preview_meta.setText(timestamp_text)

    def _update_preview(self, image_path: str) -> None:
        p = Path(image_path)
        if not p.is_file():
            return
        self._last_pixmap_path = image_path
        pix = QPixmap(image_path)
        if pix.isNull():
            return
        mtime = datetime.fromtimestamp(p.stat().st_mtime).strftime("%H:%M:%S")
        self._render_pixmap(pix, f"更新于 {mtime}")

    def _update_preview_image(self, image: QImage) -> None:
        if image is None or image.isNull():
            return
        pix = QPixmap.fromImage(image)
        now_txt = datetime.now().strftime("%H:%M:%S")
        self._render_pixmap(pix, f"实时 {now_txt}")

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._last_pixmap is not None:
            QTimer.singleShot(50, lambda: self._render_pixmap(self._last_pixmap, self.preview_meta.text()))
        elif self._last_pixmap_path:
            QTimer.singleShot(50, lambda: self._update_preview(self._last_pixmap_path))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._last_pixmap is not None:
            self._render_pixmap(self._last_pixmap, self.preview_meta.text())
        elif self._last_pixmap_path:
            self._update_preview(self._last_pixmap_path)

    def _append_mini_log(self, entry: LogEntry) -> None:
        if entry.user_text is None:
            return
        self._mini_log_count += 1
        if self._mini_log_count > 160:
            self.mini_log.clear()
            self._mini_log_count = 1
        self.mini_log.append(render_log_html(entry, use_raw=False))
        bar = self.mini_log.verticalScrollBar()
        bar.setValue(bar.maximum())
