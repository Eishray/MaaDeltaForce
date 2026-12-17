"""本地/云端登录会话工具。

用法：
    python cloud/session_cli.py login          # 启动开发外壳，手动扫码，登录成功后导出 cloud-session.b64
    python cloud/session_cli.py export         # 从已运行的调试外壳(默认 9229)导出会话
    python cloud/session_cli.py status         # 查看调试外壳当前登录状态
    python cloud/session_cli.py import --session cloud-session.b64  # 把会话注入已运行的调试外壳
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cloud.session_bridge import (  # noqa: E402
    BOOTSTRAP_PROFILE_DIR,
    DEV_SHELL_TITLE,
    START_URL,
    CdpConnection,
    apply_session,
    classify_page_state,
    connect_page,
    deserialize_session,
    export_session,
    focus_shell_window,
    launch_cloud_shell,
    load_session_blob,
    page_snapshot,
    pick_free_port,
    save_session_blob,
    serialize_session,
    session_summary,
    terminate_shell,
    wait_document_ready,
    wait_for_cdp,
    wait_page_state,
)


SECRET_LIMIT_BYTES = 48 * 1024


def _connect(port: int, attempts: int = 3) -> CdpConnection:
    return connect_page("127.0.0.1", int(port), timeout=20.0, attempts=attempts, retry_delay=1.2)


def _print_current_state(cdp: CdpConnection) -> tuple[str, dict[str, Any]]:
    try:
        wait_document_ready(cdp, timeout=15.0)
    except Exception:
        pass
    snap = page_snapshot(cdp)
    state = classify_page_state(snap.get("text", ""), snap.get("href", ""), snap.get("title", ""))
    print(f"[Cloud][Session] 当前页面: title={snap.get('title', '')!r} url={snap.get('href', '')}")
    print(f"[Cloud][Session] 登录态: {state}")
    return state, snap


def cmd_login(args: argparse.Namespace) -> int:
    out_path = Path(args.out).resolve()
    profile_dir = Path(args.profile).resolve() if args.profile else BOOTSTRAP_PROFILE_DIR
    port = pick_free_port(args.port)
    print(f"[Cloud][Login] 启动独立调试外壳：profile={profile_dir} port={port}")
    print("[Cloud][Login] 请在弹出的窗口内用 QQ/微信扫码登录腾讯 START 云游戏。")
    print(f"[Cloud][Login] 登录成功（页面出现「启动游戏 / 进入游戏」）后自动导出会话；最长等待 {args.timeout} 秒。")
    proc = launch_cloud_shell(
        url=args.url,
        title=DEV_SHELL_TITLE,
        profile_dir=profile_dir,
        port=port,
    )
    cdp: CdpConnection | None = None
    try:
        # 先等外壳从 about:blank 真正导航到网页，再连接 page target，避免导航替换 target 导致连接超时。
        wait_for_cdp("127.0.0.1", port, timeout=60.0, proc=proc, require_http=True)
        if focus_shell_window(DEV_SHELL_TITLE, timeout=15.0):
            print("[Cloud][Login] 已把外壳窗口置于前台；扫码窗口是独立桌面窗口，不在浏览器标签页中。")
        else:
            print("[Cloud][Login] 提示：请在桌面任务栏找到标题为 'DeltaForce CloudShell [DEV]' 的独立窗口。")
        last_exc: Exception | None = None
        deadline = time.monotonic() + 90.0
        attempt = 0
        while time.monotonic() < deadline:
            attempt += 1
            try:
                candidate = connect_page("127.0.0.1", port, timeout=12.0, attempts=1)
                if wait_document_ready(candidate, timeout=10.0):
                    cdp = candidate
                    break
                candidate.close()
                raise RuntimeError("页面尚未完成加载")
            except Exception as exc:
                last_exc = exc
                if attempt == 1 or attempt % 3 == 0:
                    print(f"[Cloud][Login] 页面连接重试 {attempt}: {exc}")
                time.sleep(2.0)
        if cdp is None:
            raise RuntimeError(f"连接登录页面失败（90 秒内未就绪）: {last_exc}")
        last_state = ""

        def _on_tick(snap: dict[str, Any], state: str) -> None:
            nonlocal last_state
            if state != last_state:
                last_state = state
                if state == "login_required":
                    print("[Cloud][Login] 检测到登录页，等待扫码...")
                elif state == "logged_in":
                    print("[Cloud][Login] 检测到已登录（页面出现游戏启动入口）。")
                else:
                    print(f"[Cloud][Login] 页面加载中... title={snap.get('title', '')!r}")

        state, _snap = wait_page_state(
            cdp,
            wanted=("logged_in",),
            timeout=float(args.timeout),
            poll=2.0,
            on_tick=_on_tick,
            consider_login_cookie=True,
        )
        if state != "logged_in":
            print("[Cloud][Login] 等待登录超时或未检测到游戏启动入口；请确认已扫码完成登录后重试。")
            return 2
        time.sleep(2.0)
        data = export_session(cdp)
        size = save_session_blob(out_path, data)
        print(f"[Cloud][Login] 会话已导出: {out_path} ({size} bytes; {session_summary(data)})")
        if size > SECRET_LIMIT_BYTES:
            print(
                f"[Cloud][Login] 注意：会话 Base64 超过 GitHub Secret 48KB 限制（当前 {size} bytes）。"
                "请改用自有部署的会话存储，或先在 Actions Cache 中维护会话。"
            )
        else:
            print("[Cloud][Login] 下一步：把该文件内容保存为仓库 Secret `DF_SESSION_B64`（整行文本，不要多行拆分）：")
            print("  gh secret set DF_SESSION_B64 < cloud-session.b64")
            print("  或网页：Settings → Secrets and variables → Actions → New repository secret")
        return 0
    finally:
        if cdp is not None:
            cdp.close()
        terminate_shell(proc)


def cmd_export(args: argparse.Namespace) -> int:
    out_path = Path(args.out).resolve()
    cdp = _connect(args.port)
    try:
        state, _snap = _print_current_state(cdp)
        if state != "logged_in" and not args.force:
            print("[Cloud][Session] 当前不是已登录页面，未导出。确认仍要导出可加 --force。")
            return 2
        data = export_session(cdp)
        size = save_session_blob(out_path, data)
        print(f"[Cloud][Session] 已导出 {out_path} ({size} bytes; {session_summary(data)})")
        if size > SECRET_LIMIT_BYTES:
            print(f"[Cloud][Session] 注意：超过 GitHub Secret 48KB 限制（当前 {size} bytes）。")
        return 0
    finally:
        cdp.close()


def cmd_status(args: argparse.Namespace) -> int:
    cdp = _connect(args.port)
    try:
        state, _snap = _print_current_state(cdp)
        if state == "logged_in":
            data = export_session(cdp)
            print(f"[Cloud][Session] 可导出会话摘要: {session_summary(data)}")
        return 0 if state == "logged_in" else 2
    finally:
        cdp.close()


def cmd_import(args: argparse.Namespace) -> int:
    session_path = Path(args.session).resolve()
    data = load_session_blob(session_path)
    cdp = _connect(args.port)
    try:
        summary = apply_session(cdp, data, url=args.url)
        print(
            "[Cloud][Session] 会话已注入: "
            f"cookies={summary['cookies_set']}/{summary['cookies_total']} "
            f"localStorage items={summary['storage_items_set']} "
            f"errors(cookie={summary['cookies_errors']}, storage={summary['storage_errors']})"
        )
        state, _snap = _print_current_state(cdp)
        return 0 if state == "logged_in" else 2
    finally:
        cdp.close()


def cmd_pack(args: argparse.Namespace) -> int:
    src = Path(args.input).resolve()
    data = deserialize_session(src.read_text(encoding="utf-8"))
    blob = serialize_session(data)
    out = Path(args.out).resolve()
    out.write_text(blob, encoding="ascii")
    print(f"[Cloud][Session] 已打包会话: {out} ({len(blob)} bytes; {session_summary(data)})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DeltaForceMaa 云游戏会话工具（CDP Cookie/localStorage 导入导出）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="本地启动调试外壳并扫码登录，自动导出 session.b64")
    p_login.add_argument("--out", default="cloud-session.b64", help="输出会话文件（默认 cloud-session.b64）")
    p_login.add_argument("--port", type=int, default=9229, help="调试端口（被占用时自动选空闲端口）")
    p_login.add_argument("--profile", default="", help="调试外壳 profile 目录（默认 cloud-shell/cache/cloud-bootstrap/WebView2）")
    p_login.add_argument("--url", default=START_URL, help="登录完成后停留的页面 URL")
    p_login.add_argument("--timeout", type=int, default=300, help="等待登录秒数（默认 300）")
    p_login.set_defaults(func=cmd_login)

    p_export = sub.add_parser("export", help="从已运行的调试外壳导出会话")
    p_export.add_argument("--port", type=int, default=9229)
    p_export.add_argument("--out", default="cloud-session.b64")
    p_export.add_argument("--force", action="store_true", help="即使未检测到已登录也导出")
    p_export.set_defaults(func=cmd_export)

    p_status = sub.add_parser("status", help="查看调试外壳当前状态")
    p_status.add_argument("--port", type=int, default=9229)
    p_status.set_defaults(func=cmd_status)

    p_import = sub.add_parser("import", help="把会话注入已运行的调试外壳并刷新页面")
    p_import.add_argument("--port", type=int, default=9229)
    p_import.add_argument("--session", default="cloud-session.b64")
    p_import.add_argument("--url", default=START_URL)
    p_import.set_defaults(func=cmd_import)

    p_pack = sub.add_parser("pack", help="把 JSON 会话重新打包为 gzip+Base64")
    p_pack.add_argument("--input", required=True)
    p_pack.add_argument("--out", default="cloud-session.b64")
    p_pack.set_defaults(func=cmd_pack)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\n[Cloud][Session] 已取消")
        return 130
    except Exception as exc:
        print(f"[Cloud][Session] 失败: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
