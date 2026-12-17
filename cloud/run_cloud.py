"""MaaDeltaForce GitHub Actions / 云端单次运行编排器。

职责：
1. 恢复 Actions Cache 中的制造排除清单等状态；
2. 用全新 WebView2 profile 启动云游戏外壳，通过 CDP 注入登录会话（Cookie + localStorage）；
3. 调用现有 maa_runner.py 执行一次“收菜并制造 / 仅识别 / 仅探测”；
4. 成功时优雅退出云游戏，刷新并保存会话，生成脱敏后的报告与截图。

设计为单次运行而非 --loop：GitHub-hosted runner 是临时机器，调度交给 GitHub Actions cron。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from cloud.session_bridge import (  # noqa: E402
    DEV_SHELL_TITLE,
    START_URL,
    apply_session,
    capture_screenshot_png,
    classify_page_state,
    connect_page,
    export_session,
    force_viewport,
    launch_cloud_shell,
    load_session_blob,
    page_snapshot,
    pick_free_port,
    remove_tree_quietly,
    save_session_blob,
    session_summary,
    terminate_shell,
    wait_for_cdp,
)


CONFIG_DIR = PROJECT_ROOT / "config"
STATE_FILES = ("profit_exclude.json", "bench_state.json")
DEFAULT_OUT_DIR = PROJECT_ROOT / "cloud-out"
STATUS_LABELS = {
    "success": "✅ 成功",
    "login_required": "🔐 需要更新登录会话",
    "security_verify": "🛡️ 触发安全验证，需人工处理",
    "timeout": "⏱️ 执行超时",
    "failed": "❌ 执行失败",
    "error": "❌ 运行异常",
}


@dataclass
class TaskStep:
    name: str
    task: str
    extra_args: list[str] = field(default_factory=list)
    required: bool = True


@dataclass
class RunResult:
    mode: str
    status: str = "error"
    login_state: str = "unknown"
    exit_code: int = 1
    duration_sec: float = 0.0
    started_at: str = ""
    finished_at: str = ""
    errors: list[str] = field(default_factory=list)
    step_results: list[dict[str, Any]] = field(default_factory=list)
    session_summary: str = ""
    session_refreshed: bool = False
    session_exported: bool = False
    screenshots: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 状态文件同步
# ---------------------------------------------------------------------------


def restore_cloud_state(state_in: Path | None) -> list[str]:
    restored: list[str] = []
    if state_in is None or not state_in.is_dir():
        return restored
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    for name in STATE_FILES:
        src = state_in / name
        dst = CONFIG_DIR / name
        if not src.is_file():
            continue
        try:
            raw = src.read_text(encoding="utf-8")
            json.loads(raw)
        except Exception as exc:
            print(f"[Cloud][State] 跳过无效缓存状态 {name}: {exc}")
            continue
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        tmp.write_text(raw, encoding="utf-8")
        os.replace(tmp, dst)
        restored.append(name)
        print(f"[Cloud][State] 已恢复 {name}")
    return restored


def save_cloud_state(state_out: Path | None) -> list[str]:
    saved: list[str] = []
    if state_out is None:
        return saved
    state_out.mkdir(parents=True, exist_ok=True)
    for name in STATE_FILES:
        src = CONFIG_DIR / name
        if not src.is_file():
            continue
        try:
            json.loads(src.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[Cloud][State] 跳过保存无效状态 {name}: {exc}")
            continue
        shutil.copy2(src, state_out / name)
        saved.append(name)
    if saved:
        print(f"[Cloud][State] 已保存状态: {', '.join(saved)}")
    return saved


# ---------------------------------------------------------------------------
# 文本与截图脱敏
# ---------------------------------------------------------------------------


_RE_FALLBACK_CNUID = re.compile(r"(?i)\bCN[-\s]?UID\s*[:=：]?\s*\d+(?:_\d+)?")
_RE_FALLBACK_USER = re.compile(r"(?i)([A-Za-z]:[\\/]Users[\\/])([^\\/\s\"'<>|]+)")
_RE_FALLBACK_WEBHOOK = re.compile(r"https?://[^\s\"'<>]*(?:open\.feishu\.cn|oapi\.dingtalk\.com|qyapi\.weixin\.qq\.com|discord(?:app)?\.com/api/webhooks|hooks\.slack\.com)[^\s\"'<>]*", re.IGNORECASE)
_RE_FALLBACK_QUERY_SECRET = re.compile(r"(?i)\b(access_token|token|secret|apikey|api_key|password|passwd|cookie|authorization|sig|key)=([^&\s\"'<>]+)")


def sanitize_text(text: str) -> str:
    """优先复用项目自带的脱敏规则；失败时退回本地正则，保证产物不泄露常见敏感信息。"""
    if not text:
        return ""
    try:
        from agent.feedback import sanitize_text as _project_sanitize

        return str(_project_sanitize(text, app_root=PROJECT_ROOT))
    except Exception:
        out = text
        root_str = str(PROJECT_ROOT.resolve())
        for variant in (root_str.replace("\\", "\\\\"), root_str, root_str.replace("\\", "/")):
            if variant:
                out = out.replace(variant, "<APP_DIR>")
        out = _RE_FALLBACK_USER.sub(r"\1<USER>", out)
        out = _RE_FALLBACK_CNUID.sub("CNUID:<REDACTED>", out)
        out = _RE_FALLBACK_WEBHOOK.sub("<WEBHOOK_REDACTED>", out)
        out = _RE_FALLBACK_QUERY_SECRET.sub(r"\1=<REDACTED>", out)
        return out


def save_sanitized_screenshot(
    png_bytes: bytes,
    dest: Path,
    *,
    max_width: int = 1280,
    quality: int = 82,
    mask_login_qr: bool = False,
) -> bool:
    """把云游戏画面存为 JPEG，并涂黑左上角 CN-UID 水印区与左下角聊天区。

    mask_login_qr=True 时额外涂黑 1280x720 下 START 登录弹窗的二维码区域，避免登录二维码进入 artifact。
    """
    try:
        with Image.open(io.BytesIO(png_bytes)) as src:
            im = src.convert("RGB")
        w, h = im.size
        if w <= 0 or h <= 0:
            return False
        if w > max_width:
            new_h = max(1, int(round(h * max_width / float(w))))
            im = im.resize((max_width, new_h), Image.Resampling.LANCZOS)
            w, h = im.size
        draw = ImageDraw.Draw(im)
        draw.rectangle((0, 0, min(w, max(280, int(w * 0.34))), min(h, max(26, int(h * 0.05)))), fill=(0, 0, 0))
        draw.rectangle((0, max(0, int(h * 0.82)), min(w, int(w * 0.32)), h), fill=(0, 0, 0))
        if mask_login_qr:
            sx = w / 1280.0
            sy = h / 720.0
            draw.rectangle((int(440 * sx), int(275 * sy), int(585 * sx), int(410 * sy)), fill=(0, 0, 0))
        dest.parent.mkdir(parents=True, exist_ok=True)
        im.save(dest, format="JPEG", quality=int(quality), optimize=True)
        return True
    except Exception as exc:
        print(f"[Cloud] 截图脱敏保存失败: {exc}")
        return False


def _capture_to(cdp: Any, out_dir: Path, name: str, result: RunResult, *, mask_login_qr: bool = False) -> None:
    try:
        raw = capture_screenshot_png(cdp)
        dest = out_dir / name
        if save_sanitized_screenshot(raw, dest, mask_login_qr=mask_login_qr):
            rel = name
            if rel not in result.screenshots:
                result.screenshots.append(rel)
            print(f"[Cloud] 已保存脱敏截图: {dest}")
    except Exception as exc:
        print(f"[Cloud] 捕获截图失败（忽略）: {exc}")


# ---------------------------------------------------------------------------
# 页面状态与任务执行
# ---------------------------------------------------------------------------


def wait_initial_login_state(cdp: Any, *, timeout: float = 45.0, poll: float = 2.0) -> tuple[str, dict[str, Any]]:
    """等待 START 页面渲染并判定登录态。login_required 需连续两次命中，避免页面初始化闪烁误判。"""
    deadline = time.monotonic() + float(timeout)
    snap: dict[str, Any] = {}
    state = "unknown"
    login_streak = 0
    while time.monotonic() < deadline:
        try:
            snap = page_snapshot(cdp)
            state = classify_page_state(snap.get("text", ""), snap.get("href", ""), snap.get("title", ""))
        except Exception:
            state = "unknown"
        if state == "logged_in":
            return state, snap
        if state == "login_required":
            login_streak += 1
            if login_streak >= 2:
                return state, snap
        else:
            login_streak = 0
        time.sleep(poll)
    return state, snap


def build_task_steps(
    mode: str, level: str, plan_mode: str = "profit", ammo_plan: str = ""
) -> list[TaskStep]:
    steps: list[TaskStep]
    if plan_mode == "queue":
        if mode == "run":
            steps = [TaskStep(name="queue-craft", task="BlackSiteAutoCraftEntry")]
        elif mode == "dry-run":
            steps = [
                TaskStep(name="enter-blacksite", task="EnterBlackSiteEntry"),
                TaskStep(name="queue-dry-run", task="BlackSiteAutoCraftEntry", extra_args=["--dry-run"]),
            ]
        else:
            steps = []
    else:
        profit_args = ["--profit", "--level", str(level)]
        if mode == "run":
            steps = [TaskStep(name="profit-craft", task="BlackSiteProfitCraftEntry", extra_args=profit_args)]
        elif mode == "dry-run":
            steps = [
                TaskStep(name="enter-blacksite", task="EnterBlackSiteEntry"),
                TaskStep(name="profit-dry-run", task="BlackSiteProfitCraftEntry", extra_args=profit_args + ["--dry-run"]),
            ]
        else:
            steps = []
    if mode == "run" and ammo_plan and steps:
        steps.append(
            TaskStep(
                name="ammo-exchange",
                task="AmmoExchangeEntry",
                extra_args=["--ammo-plan", str(ammo_plan)],
            )
        )
    return steps


def build_maa_command(python: str, port: int, step: TaskStep) -> list[str]:
    return [
        python,
        "-X",
        "utf8",
        str(PROJECT_ROOT / "maa_runner.py"),
        "--env",
        "dev",
        "--controller",
        "cdp",
        "--cdp-port",
        str(int(port)),
        "--no-auto-launch",
        "--no-save-draw",
        "--task",
        step.task,
        *step.extra_args,
    ]


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # GitHub-hosted Windows runner 默认桌面仅 1024x768，固定 CSS 视口/截图为 1280x720，
    # 与 Pipeline 的 720p 坐标体系保持一致。
    env.setdefault("DF_CLOUD_VIEWPORT", "1280x720")
    proxy = (env.get("DF_HTTPS_PROXY") or "").strip()
    if proxy:
        env.setdefault("HTTPS_PROXY", proxy)
        env.setdefault("HTTP_PROXY", proxy)
        env.setdefault("https_proxy", proxy)
        env.setdefault("http_proxy", proxy)
    return env


class LiveScreenshotSampler(threading.Thread):
    """任务执行期间每 N 秒通过独立 CDP 连接抓一帧脱敏截图，便于卡住时定位游戏画面。"""

    def __init__(
        self,
        port: int,
        out_dir: Path,
        result: RunResult | None,
        *,
        step_index: int = 1,
        interval: float = 15.0,
        max_frames: int = 60,
    ) -> None:
        super().__init__(daemon=True)
        self.port = int(port)
        self.out_dir = out_dir
        self.result = result
        self.step_index = int(step_index)
        self.interval = max(3.0, float(interval))
        self.max_frames = max(1, int(max_frames))
        self.count = 0
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.is_set() and self.count < self.max_frames:
            cdp = None
            try:
                cdp = connect_page("127.0.0.1", self.port, timeout=8.0, attempts=1)
                raw = capture_screenshot_png(cdp)
                name = f"live-{self.step_index:02d}-{self.count:02d}.jpg"
                if save_sanitized_screenshot(raw, self.out_dir / name):
                    self.count += 1
                    if self.result is not None and name not in self.result.screenshots:
                        self.result.screenshots.append(name)
                    print(f"[Cloud] 实时截图: {name}", flush=True)
            except Exception as exc:
                print(f"[Cloud] 实时截图失败（忽略）: {exc}", flush=True)
            finally:
                if cdp is not None:
                    try:
                        cdp.close()
                    except Exception:
                        pass
            self._stop_event.wait(self.interval)


def run_task_step(
    python: str,
    port: int,
    step: TaskStep,
    log_path: Path,
    timeout_sec: int,
    *,
    out_dir: Path | None = None,
    result: RunResult | None = None,
    step_index: int = 1,
) -> int:
    cmd = build_maa_command(python, port, step)
    print(f"[Cloud][Task] 开始 {step.name}: maa_runner --task {step.task} {' '.join(step.extra_args)}", flush=True)
    env = _child_env()
    timed_out = threading.Event()
    sampler: LiveScreenshotSampler | None = None
    if out_dir is not None:
        try:
            interval = float(os.environ.get("DF_CLOUD_SCREENSHOT_INTERVAL") or 15.0)
        except ValueError:
            interval = 15.0
        sampler = LiveScreenshotSampler(port, out_dir, result, step_index=step_index, interval=interval)
        sampler.start()

    def _kill() -> None:
        timed_out.set()
        try:
            proc.kill()
        except Exception:
            pass

    try:
        with log_path.open("a", encoding="utf-8", errors="replace") as log_file:
            log_file.write(f"\n===== [{datetime.now().astimezone().isoformat(timespec='seconds')}] {step.name}: {step.task} =====\n")
            log_file.flush()
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            timer = threading.Timer(max(10, int(timeout_sec)), _kill)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                    log_file.write(line)
                    log_file.flush()
                rc = proc.wait()
            finally:
                timer.cancel()
    finally:
        if sampler is not None:
            sampler.stop()
            sampler.join(timeout=2.0)
    if timed_out.is_set():
        msg = f"[Cloud][Task] {step.name} 执行超过 {timeout_sec}s，已终止"
        print(msg)
        with log_path.open("a", encoding="utf-8", errors="replace") as log_file:
            log_file.write(msg + "\n")
        return 124
    print(f"[Cloud][Task] {step.name} 结束，exit={rc}", flush=True)
    return int(rc)


RE_LOGIN_HINTS = (
    "扫码登录",
    "CloudStartLoginRequired",
    "CloudLoginExpiredStop",
    "尚未登录",
    "请先扫码",
    "登录已失效",
    "登录失效",
    "登录态失效",
)
RE_SECURITY_HINTS = ("安全验证", "G.T.I.", "SECURITY", "请回到游戏内再次尝试")
RE_TIMEOUT_HINTS = ("执行超过", "超时")


def classify_task_failure(log_text: str) -> str:
    if any(hint in log_text for hint in RE_LOGIN_HINTS):
        return "login_required"
    if any(hint in log_text for hint in RE_SECURITY_HINTS):
        return "security_verify"
    if any(hint in log_text for hint in RE_TIMEOUT_HINTS):
        return "timeout"
    return "failed"


def extract_summary_lines(log_text: str, *, max_lines: int = 80) -> list[str]:
    picked: list[str] = []
    for raw in log_text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.startswith(("[ProfitPlan]", "[MaaCraft]", "[Runner]")):
            if "override=" in line:
                continue
            picked.append(line)
        elif re.match(r"^\s+-\s", line) and any(k in line for k in ("Top1=", "剩余", "已完成", "空闲", "目标=", "制造中")):
            picked.append(line)
        elif "Traceback" in line or "Error:" in line or "Exception" in line or "任务失败" in line:
            picked.append(line)
    if len(picked) > max_lines:
        picked = picked[-max_lines:]
    return picked


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def write_reports(out_dir: Path, result: RunResult, log_text: str, *, restored: list[str], saved: list[str], state_restored: bool) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    sanitized_log = sanitize_text(log_text)
    (out_dir / "task.log").write_text(sanitized_log, encoding="utf-8")

    status_label = STATUS_LABELS.get(result.status, result.status)
    run_url = ""
    server = os.environ.get("GITHUB_SERVER_URL", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    if server and repo and run_id:
        run_url = f"{server}/{repo}/actions/runs/{run_id}"

    lines: list[str] = []
    lines.append("# DeltaForceMaa 云端运行报告")
    lines.append("")
    lines.append(f"- **结果**：{status_label}")
    lines.append(f"- **模式**：`{result.mode}`")
    lines.append(f"- **登录态**：`{result.login_state}`")
    lines.append(f"- **开始时间**：{result.started_at}")
    lines.append(f"- **结束时间**：{result.finished_at}")
    lines.append(f"- **耗时**：{result.duration_sec:.1f}s")
    if run_url:
        lines.append(f"- **工作流运行**：[{run_id}]({run_url})")
    if result.session_summary:
        lines.append(f"- **会话**：{result.session_summary}；运行后刷新={'是' if result.session_refreshed else '否'}")
    if restored:
        lines.append(f"- **已恢复缓存状态**：{', '.join(restored)}")
    if saved:
        lines.append(f"- **已写回缓存状态**：{', '.join(saved)}")
    if result.screenshots:
        lines.append(f"- **截图**：{', '.join(result.screenshots)}（已对 CN-UID 水印与聊天区打码）")
    lines.append("")
    if result.status == "login_required":
        lines.append("## 处理办法")
        lines.append("")
        lines.append("1. 在本机运行 `python cloud/session_cli.py login`，重新扫码登录并生成新的 `cloud-session.b64`；")
        lines.append("2. 用新内容更新仓库 Secret `DF_SESSION_B64`；")
        lines.append("3. 手动运行本工作流时勾选 `refresh_session`，忽略 Actions Cache 中的旧会话；")
        lines.append("4. 若一直无法保持登录，请确认 START 账号登录态有效期与 runner 网络环境。")
        lines.append("")
    if result.errors:
        lines.append("## 错误信息")
        lines.append("")
        for err in result.errors:
            lines.append(f"- `{sanitize_text(str(err))[:1000]}`")
        lines.append("")

    lines.append("## 任务摘要")
    lines.append("")
    summary = extract_summary_lines(sanitized_log)
    if summary:
        lines.append("```text")
        lines.extend(summary)
        lines.append("```")
    else:
        lines.append("（无任务日志输出）")
    lines.append("")

    report_md = "\n".join(lines) + "\n"
    (out_dir / "report.md").write_text(report_md, encoding="utf-8")

    payload = {
        "mode": result.mode,
        "status": result.status,
        "status_label": status_label,
        "login_state": result.login_state,
        "exit_code": result.exit_code,
        "duration_sec": round(result.duration_sec, 2),
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "errors": [sanitize_text(str(e))[:1000] for e in result.errors],
        "step_results": result.step_results,
        "session_summary": result.session_summary,
        "session_refreshed": result.session_refreshed,
        "session_exported": result.session_exported,
        "screenshots": result.screenshots,
        "restored_state": restored,
        "saved_state": saved,
        "state_restored": state_restored,
    }
    (out_dir / "report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[Cloud] 报告已写入: {out_dir / 'report.md'}")


def write_maafw_digest(out_dir: Path) -> None:
    """把 MaaFramework 日志压缩为脱敏摘要，失败排查时比 raw debug 目录更适合上传。"""
    try:
        from agent.feedback import build_maafw_digest, find_maafw_log_series

        logs = find_maafw_log_series(PROJECT_ROOT, env_name="dev")
        if not logs:
            return
        digest = sanitize_text(build_maafw_digest(logs, max_output_bytes=1024 * 1024))
        (out_dir / "maafw-digest.log").write_text(digest, encoding="utf-8")
        print(f"[Cloud] 已写入 MaaFramework 摘要: {out_dir / 'maafw-digest.log'}")
    except Exception as exc:
        print(f"[Cloud] 生成 MaaFramework 摘要失败（忽略）: {exc}")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _refresh_session(cdp: Any, args: argparse.Namespace, result: RunResult) -> str:
    """在页面未退回登录态时刷新并保存会话，避免覆盖掉原本可用的旧会话；返回当前页面登录态。"""
    state = "unknown"
    try:
        snap = page_snapshot(cdp)
        state = classify_page_state(snap.get("text", ""), snap.get("href", ""), snap.get("title", ""))
        if state == "login_required":
            print("[Cloud] 页面已退回登录态，跳过会话回写（保留旧会话）")
            return state
        fresh = export_session(cdp)
        if args.session_out:
            size = save_session_blob(Path(args.session_out).resolve(), fresh)
            result.session_exported = True
            result.session_refreshed = True
            print(f"[Cloud] 已刷新并保存会话: {args.session_out} ({size} bytes; {session_summary(fresh)})")
    except Exception as exc:
        print(f"[Cloud] 刷新会话失败（保留旧会话）: {exc}")
    return state


def _run_core(
    args: argparse.Namespace,
    out_dir: Path,
    result: RunResult,
    log_path: Path,
) -> None:
    session_in = Path(args.session_in).resolve()
    if not session_in.is_file():
        raise RuntimeError(
            f"缺少登录会话文件 {session_in}；请先在本机运行 python cloud/session_cli.py login 并把内容写入 Secret DF_SESSION_B64"
        )
    session_data = load_session_blob(session_in)
    result.session_summary = session_summary(session_data)
    print(f"[Cloud] 已加载登录会话: {result.session_summary}")

    runtime_base = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    runtime_dir = Path(tempfile.mkdtemp(prefix="df-cloud-", dir=str(runtime_base)))
    profile_dir = runtime_dir / "WebView2"
    port = pick_free_port(int(args.port))
    shell_proc: subprocess.Popen[Any] | None = None
    cdp: Any = None
    try:
        shell_proc = launch_cloud_shell(
            url=args.url,
            title=DEV_SHELL_TITLE,
            profile_dir=profile_dir,
            port=port,
        )
        wait_for_cdp("127.0.0.1", port, timeout=60.0, proc=shell_proc, require_http=True)
        cdp = connect_page("127.0.0.1", port, timeout=20.0, attempts=5, retry_delay=1.2)
        force_viewport(cdp, 1280, 720)
        summary = apply_session(cdp, session_data, url=args.url)
        print(
            "[Cloud] 会话注入完成: "
            f"cookies={summary['cookies_set']}/{summary['cookies_total']} "
            f"localStorage items={summary['storage_items_set']} "
            f"errors(cookie={summary['cookies_errors']}, storage={summary['storage_errors']})"
        )

        login_state, _snap = wait_initial_login_state(cdp, timeout=45.0)
        result.login_state = login_state
        print(f"[Cloud] 页面登录态: {login_state}")
        if login_state == "login_required":
            _capture_to(cdp, out_dir, "01-login-required.jpg", result, mask_login_qr=True)
            result.status = "login_required"
            result.exit_code = 2
            result.errors.append("START 页面要求重新登录：会话已失效或 Cookie/localStorage 不完整")
            return
        _capture_to(cdp, out_dir, "01-start.jpg", result)

        if args.mode == "probe":
            if login_state == "logged_in":
                _refresh_session(cdp, args, result)
                result.status = "success"
                result.exit_code = 0
            else:
                result.status = "failed"
                result.exit_code = 1
                result.errors.append(f"无法确认登录态（当前 {login_state}），请查看 01-start.jpg")
            return

        steps = build_task_steps(
            args.mode,
            args.level,
            getattr(args, "plan_mode", "profit"),
            getattr(args, "ammo_plan", ""),
        )
        all_ok = True
        for step_index, step in enumerate(steps, start=1):
            rc = run_task_step(
                sys.executable,
                port,
                step,
                log_path,
                int(args.task_timeout),
                out_dir=out_dir,
                result=result,
                step_index=step_index,
            )
            result_index = len(result.step_results)
            result.step_results.append({"name": step.name, "task": step.task, "exit_code": rc})

            if step.required and rc != 0 and step.task == "AmmoExchangeEntry":
                # 兑换页异常时重新打开三角洲窗口（退出游戏 → 重新启动并等待任一游戏页恢复）后重试，
                # 不直接中断整个账号任务。最多重试 2 次。
                for retry_idx in range(1, 3):
                    print(
                        f"[Cloud][Recovery] 子弹兑换步骤失败（rc={rc}），"
                        f"尝试重新打开三角洲窗口并重试（第 {retry_idx}/2 次）...",
                        flush=True,
                    )
                    recovery_exit = TaskStep(
                        name=f"ammo-recovery-exit-{retry_idx}",
                        task="ExitCloudGameEntry",
                        required=False,
                    )
                    run_task_step(
                        sys.executable,
                        port,
                        recovery_exit,
                        log_path,
                        90,
                        out_dir=out_dir,
                        result=result,
                        step_index=90 + retry_idx * 3,
                    )
                    recovery_reopen = TaskStep(
                        name=f"ammo-recovery-reopen-{retry_idx}",
                        task="ReopenDeltaForceEntry",
                        required=False,
                    )
                    reopen_rc = run_task_step(
                        sys.executable,
                        port,
                        recovery_reopen,
                        log_path,
                        min(480, max(300, int(args.task_timeout))),
                        out_dir=out_dir,
                        result=result,
                        step_index=91 + retry_idx * 3,
                    )
                    if reopen_rc != 0:
                        print(
                            f"[Cloud][Recovery] 重新打开三角洲失败（rc={reopen_rc}），继续尝试下一次恢复",
                            flush=True,
                        )
                        continue
                    retry_step = TaskStep(
                        name=f"ammo-exchange-retry-{retry_idx}",
                        task="AmmoExchangeEntry",
                        extra_args=list(step.extra_args),
                    )
                    retry_rc = run_task_step(
                        sys.executable,
                        port,
                        retry_step,
                        log_path,
                        min(420, max(180, int(args.task_timeout))),
                        out_dir=out_dir,
                        result=result,
                        step_index=92 + retry_idx * 3,
                    )
                    result.step_results.append(
                        {
                            "name": retry_step.name,
                            "task": retry_step.task,
                            "exit_code": retry_rc,
                        }
                    )
                    if retry_rc == 0:
                        rc = 0
                        result.step_results[result_index]["exit_code"] = 0
                        print(
                            f"[Cloud][Recovery] 重新打开三角洲后子弹兑换重试成功（第 {retry_idx} 次）",
                            flush=True,
                        )
                        break

            if step.required and rc != 0:
                all_ok = False
                break

        _capture_to(cdp, out_dir, "02-after-task.jpg", result)
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""

        if all_ok and args.mode == "run":
            exit_step = TaskStep(name="exit-cloud-game", task="ExitCloudGameEntry", required=False)
            exit_rc = run_task_step(
                sys.executable,
                port,
                exit_step,
                log_path,
                90,
                out_dir=out_dir,
                result=result,
                step_index=99,
            )
            result.step_results.append({"name": exit_step.name, "task": exit_step.task, "exit_code": exit_rc})
            if exit_rc != 0:
                print("[Cloud] 提示：优雅退出云游戏未成功（不影响本次收菜/制造结果），关闭外壳后会由平台回收会话。")
            _capture_to(cdp, out_dir, "03-final.jpg", result)
            log_text = log_path.read_text(encoding="utf-8", errors="replace")

        post_state = _refresh_session(cdp, args, result)

        if all_ok:
            result.status = "success"
            result.exit_code = 0
        else:
            failure_status = "login_required" if post_state == "login_required" else classify_task_failure(log_text)
            result.status = failure_status
            result.exit_code = 2 if failure_status == "login_required" else 1
            result.errors.append(f"任务步骤失败，状态分类: {failure_status}")
    finally:
        if cdp is not None:
            try:
                cdp.close()
            except Exception:
                pass
        terminate_shell(shell_proc)
        if not args.keep_runtime:
            remove_tree_quietly(runtime_dir)
        else:
            print(f"[Cloud] 保留运行目录: {runtime_dir}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DeltaForceMaa GitHub Actions 云端运行编排器")
    parser.add_argument("--mode", choices=["run", "dry-run", "probe"], default="run", help="run=一次收菜并制造；dry-run=只识别；probe=只检查登录")
    parser.add_argument("--plan-mode", choices=["profit", "queue"], default="profit", help="profit=按该账号识别等级计算最高时薪；queue=使用该账号独立静态队列")
    parser.add_argument("--queue-file", default="", help="queue 模式下使用的账号独立 user_config YAML 路径")
    parser.add_argument("--ammo-plan", default="", help="待执行的军需处子弹兑换清单 JSON 路径")
    parser.add_argument("--account-name", default="", help="当前运行账号名称，用于满仓通知等信息")
    parser.add_argument("--level", default="all", choices=["all", "1", "2", "3"], help="联机收益折算的制造台等级")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="报告与截图输出目录")
    parser.add_argument("--session-in", default=str(PROJECT_ROOT / "cloud-session.b64"), help="输入会话文件（gzip+Base64 或 JSON）")
    parser.add_argument("--session-out", default="", help="刷新后的会话输出文件（默认不写回）")
    parser.add_argument("--state-in", default="", help="Actions Cache 恢复的状态目录（含 profit_exclude.json / bench_state.json）")
    parser.add_argument("--state-out", default="", help="运行后保存状态的目录")
    parser.add_argument("--task-timeout", type=int, default=1500, help="每个 maa_runner 步骤超时秒数（默认 1500）")
    parser.add_argument("--port", type=int, default=0, help="CDP 端口（默认自动选择空闲端口）")
    parser.add_argument("--url", default=START_URL, help="START 页面 URL（调试/自测可覆盖）")
    parser.add_argument("--keep-runtime", action="store_true", help="保留临时 WebView2 profile 目录用于排查")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass
    args = build_parser().parse_args(argv)
    os.environ["DF_ACCOUNT_NAME"] = str(getattr(args, "account_name", "") or "").strip()
    if getattr(args, "queue_file", ""):
        queue_path = Path(args.queue_file).resolve()
        if not queue_path.is_file():
            print(f"[Cloud] 队列文件不存在: {queue_path}")
            return 1
        os.environ["DF_USER_CONFIG"] = str(queue_path)
        print(f"[Cloud] 使用账号独立制造队列: {queue_path}")
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    # 清理上次运行产物，避免旧日志/旧截图混入本次 artifact。
    for pattern in ("report.md", "report.json", "task.log", "maafw-digest.log", "*.jpg"):
        for old in out_dir.glob(pattern):
            try:
                if old.is_file():
                    old.unlink()
            except Exception:
                pass

    log_path = out_dir / "task.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("", encoding="utf-8")

    result = RunResult(mode=args.mode, started_at=_now_iso())
    started = time.monotonic()
    state_in = Path(args.state_in).resolve() if args.state_in else None
    state_out = Path(args.state_out).resolve() if args.state_out else None
    restored = restore_cloud_state(state_in)
    saved: list[str] = []
    try:
        _run_core(args, out_dir, result, log_path)
    except Exception as exc:
        if result.status != "login_required":
            result.status = "error"
            result.exit_code = 1
        result.errors.append(str(exc))
        print(f"[Cloud] 运行异常: {exc}")
        traceback.print_exc()
    finally:
        result.finished_at = _now_iso()
        result.duration_sec = time.monotonic() - started
        try:
            saved = save_cloud_state(state_out)
        except Exception as exc:
            print(f"[Cloud][State] 保存状态失败: {exc}")
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        write_reports(out_dir, result, log_text, restored=restored, saved=saved, state_restored=bool(restored))
        write_maafw_digest(out_dir)
        print(
            f"[Cloud] 完成: status={result.status} exit_code={result.exit_code} "
            f"duration={result.duration_sec:.1f}s login_state={result.login_state}"
        )
    return int(result.exit_code)


if __name__ == "__main__":
    sys.exit(main())
