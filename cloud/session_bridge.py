"""WebView2 云游戏外壳会话桥接：启动外壳、CDP 连接、会话导入/导出、登录态探测。

会话文件只包含：
- Network.getAllCookies 读取到的 Cookie；
- 各 frame 对应 origin 的 localStorage（键值对）。
导出后以 gzip + Base64 保存为 `session.b64`，用于 GitHub Secret / Actions Cache。

注意：不导出 IndexedDB，也不复制整个 WebView2 profile，避免把包含 DPAPI 加密 Cookie 的
profile 跨机器搬运（Windows DPAPI 密文无法在另一台 runner 上解密）。
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import websocket


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHELL_DIR = PROJECT_ROOT / "cloud-shell"
SHELL_EXE = SHELL_DIR / "maaend-cloud.exe"
START_INJECT = SHELL_DIR / "start_inject.js"

START_URL = "https://start.qq.com/game/special-all/?ADTAG=10000000#/game/600185?pass=1"
START_ORIGIN = "https://start.qq.com"
DEV_SHELL_TITLE = "DeltaForce CloudShell [DEV]"

SESSION_VERSION = 1
# 本机开发 shell 登录时使用的独立 profile，与 GUI 的 prod/dev 缓存隔离，避免互相锁文件。
BOOTSTRAP_PROFILE_DIR = SHELL_DIR / "cache" / "cloud-bootstrap" / "WebView2"

LOGIN_TEXT_MARKERS = (
    "扫码登录",
    "快捷登录",
    "QQ登录",
    "微信登录",
    "请使用QQ手机版",
    "下次自动登录",
    "密码登录",
)
LOGGED_IN_TEXT_MARKERS = (
    "启动游戏",
    "立即启动",
    "进入游戏",
    "秒玩",
    "继续游戏",
    # 已登录后的 START 云游戏启动器/游戏内菜单特征（登录页与未登录首页不会出现这些文案）
    "菜单栏在这里",
    "剩余时长",
    "Shift+Tab可快速唤起",
    "启用全屏",
)
# Network.setCookies 接受的字段白名单（去掉 size/session 等只读字段，避免跨 Chrome 版本报错）。
_COOKIE_FIELDS = (
    "name",
    "value",
    "domain",
    "path",
    "secure",
    "httpOnly",
    "sameSite",
    "expires",
    "priority",
    "sameParty",
    "sourceScheme",
    "sourcePort",
    "partitionKey",
)


class CdpError(RuntimeError):
    """CDP 调用返回 error。"""


class CdpConnection:
    """同步 CDP WebSocket 客户端（只依赖 websocket-client）。"""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        self.ws_url = ws_url
        self.timeout = float(timeout)
        self._ws = websocket.create_connection(
            ws_url,
            timeout=self.timeout,
            http_proxy_host=None,
            suppress_origin=True,
        )
        self._msg_id = 0

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass

    def __enter__(self) -> "CdpConnection":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        payload: dict[str, Any] = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        self._ws.send(json.dumps(payload, ensure_ascii=False))

        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                raw = self._ws.recv()
            except Exception as exc:
                raise TimeoutError(f"CDP {method} 等待响应超时或被关闭: {exc}") from exc
            if not raw:
                continue
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("id") != req_id:
                continue
            if "error" in msg:
                raise CdpError(f"CDP {method} 失败: {msg['error']}")
            return msg.get("result") or {}
        raise TimeoutError(f"CDP {method} 响应超时 ({self.timeout}s)")

    def evaluate(
        self,
        expression: str,
        *,
        context_id: int | None = None,
        await_promise: bool = False,
    ) -> Any:
        params: dict[str, Any] = {
            "expression": expression,
            "returnByValue": True,
            "awaitPromise": await_promise,
        }
        if context_id is not None:
            params["contextId"] = int(context_id)
        res = self.call("Runtime.evaluate", params)
        if res.get("exceptionDetails"):
            detail = res["exceptionDetails"].get("text") or ""
            exc_obj = (res["exceptionDetails"].get("exception") or {}).get("description") or ""
            raise CdpError(f"JS 执行异常: {detail} {exc_obj}".strip())
        return (res.get("result") or {}).get("value")


# ---------------------------------------------------------------------------
# HTTP / CDP 发现
# ---------------------------------------------------------------------------


def _http_json(host: str, port: int, path: str, timeout: float = 2.0) -> Any:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://{host}:{int(port)}{path}"
    with opener.open(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def list_page_targets(host: str = "127.0.0.1", port: int = 9229) -> list[dict[str, Any]]:
    targets = _http_json(host, port, "/json/list")
    if not isinstance(targets, list):
        return []
    return [t for t in targets if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")]


def wait_for_cdp(
    host: str = "127.0.0.1",
    port: int = 9229,
    timeout: float = 60.0,
    proc: subprocess.Popen[Any] | None = None,
    poll: float = 0.5,
    require_http: bool = False,
) -> list[dict[str, Any]]:
    """等待 page target 出现；require_http=True 时同时等待外壳从 about:blank 导航到网页，避免连接到即将被替换的 target。"""
    deadline = time.monotonic() + float(timeout)
    last_error = ""
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"云游戏外壳在 CDP 就绪前退出（exit={proc.returncode}），请检查 WebView2 Runtime")
        try:
            pages = list_page_targets(host, port)
            if pages and (
                not require_http
                or any(str(p.get("url") or "").startswith(("http://", "https://")) for p in pages)
            ):
                return pages
        except Exception as exc:
            last_error = str(exc)
        time.sleep(poll)
    raise TimeoutError(f"等待 CDP 127.0.0.1:{port} 超时 ({timeout}s) {last_error}")


def connect_page(
    host: str = "127.0.0.1",
    port: int = 9229,
    timeout: float = 15.0,
    attempts: int = 1,
    retry_delay: float = 1.0,
) -> CdpConnection:
    pages: list[dict[str, Any]] = []
    last_exc: Exception | None = None
    for attempt in range(max(1, int(attempts))):
        try:
            pages = list_page_targets(host, port)
            if not pages:
                raise RuntimeError(f"127.0.0.1:{port} 没有可连接的 page target")
            http_pages = [p for p in pages if str(p.get("url") or "").startswith(("http://", "https://"))]
            candidates = http_pages or pages
            chosen = next((p for p in candidates if "start.qq.com" in (p.get("url") or "")), candidates[0])
            return CdpConnection(chosen["webSocketDebuggerUrl"], timeout=timeout)
        except Exception as exc:
            last_exc = exc
            if attempt + 1 >= max(1, int(attempts)):
                break
            time.sleep(retry_delay)
    raise RuntimeError(f"连接 CDP 127.0.0.1:{port} 失败（重试 {attempts} 次）: {last_exc}")


def pick_free_port(preferred: int = 0) -> int:
    """优先使用 preferred（若可用），否则让系统分配一个空闲本地端口。"""
    def _available(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", int(port)))
                return True
            except OSError:
                return False

    if preferred and _available(preferred):
        return int(preferred)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# 页面状态与登录态
# ---------------------------------------------------------------------------


def page_snapshot(cdp: CdpConnection) -> dict[str, Any]:
    expr = r"""
    JSON.stringify({
      href: String(location.href),
      title: String(document.title),
      readyState: String(document.readyState),
      text: String((document.body && document.body.innerText) || "").slice(0, 30000),
      frames: Array.from(document.querySelectorAll("iframe")).map(f => String(f.src || "")).slice(0, 20)
    })
    """
    raw = cdp.evaluate(expr)
    try:
        data = json.loads(raw) if isinstance(raw, str) else {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("href", "")
    data.setdefault("title", "")
    data.setdefault("readyState", "")
    data.setdefault("text", "")
    data.setdefault("frames", [])
    return data


def classify_page_state(text: str, href: str = "", title: str = "") -> str:
    """返回 login_required / logged_in / unknown。"""
    del href, title  # 只按可见文本判断，避免 URL 中 hash 变化造成误判
    compact = "".join(str(text or "").split())
    if not compact:
        return "unknown"
    if any(marker in compact for marker in LOGIN_TEXT_MARKERS):
        return "login_required"
    if any(marker in compact for marker in LOGGED_IN_TEXT_MARKERS):
        return "logged_in"
    return "unknown"


def wait_document_ready(cdp: CdpConnection, timeout: float = 30.0, poll: float = 0.5) -> bool:
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        try:
            state = (cdp.evaluate("String(document.readyState || '')") or "").strip()
            href = (cdp.evaluate("String(location.href || '')") or "").strip()
            if state in ("interactive", "complete") and href and href != "about:blank":
                return True
        except Exception:
            pass
        time.sleep(poll)
    return False


def has_login_cookie(cdp: CdpConnection) -> bool:
    """检测 START 域名下是否已经有账号级 Cookie；扫码成功后页面可能直接进游戏流，导致正文为空。"""
    try:
        result = cdp.call("Network.getAllCookies")
    except Exception:
        return False
    for cookie in result.get("cookies") or []:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        domain = str(cookie.get("domain") or "")
        value = str(cookie.get("value") or "")
        if name == "start_uid" and "start.qq.com" in domain and value:
            return True
    return False


def wait_page_state(
    cdp: CdpConnection,
    *,
    wanted: Iterable[str] = ("logged_in",),
    timeout: float = 90.0,
    poll: float = 2.0,
    on_tick: Callable[[dict[str, Any], str], None] | None = None,
    consider_login_cookie: bool = False,
) -> tuple[str, dict[str, Any]]:
    wanted_set = set(wanted)
    deadline = time.monotonic() + float(timeout)
    snap: dict[str, Any] = {}
    state = "unknown"
    while time.monotonic() < deadline:
        try:
            snap = page_snapshot(cdp)
            state = classify_page_state(snap.get("text", ""), snap.get("href", ""), snap.get("title", ""))
            if (
                consider_login_cookie
                and "logged_in" in wanted_set
                and state not in wanted_set
                and has_login_cookie(cdp)
            ):
                state = "logged_in"
        except Exception:
            state = "unknown"
        if on_tick is not None:
            on_tick(snap, state)
        if state in wanted_set:
            return state, snap
        time.sleep(poll)
    return state, snap


def navigate(cdp: CdpConnection, url: str, *, wait_ready: float = 30.0, settle: float = 2.0) -> None:
    cdp.call("Page.navigate", {"url": url})
    wait_document_ready(cdp, timeout=wait_ready)
    if settle > 0:
        time.sleep(settle)


def capture_screenshot_png(cdp: CdpConnection) -> bytes:
    res = cdp.call("Page.captureScreenshot", {"format": "png"})
    data = res.get("data") or ""
    if not data:
        raise RuntimeError("CDP 截图结果为空")
    return base64.b64decode(data)


def force_viewport(cdp: CdpConnection, width: int = 1280, height: int = 720) -> bool:
    """固定云端页面 CSS 视口与 CDP 截图尺寸，规避 1024x768 runner 桌面把 WebView2 压窄的问题。"""
    try:
        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": int(width), "height": int(height), "deviceScaleFactor": 1, "mobile": False},
        )
        return True
    except Exception as exc:
        print(f"[Cloud][Session] 设置页面视口 {width}x{height} 失败（忽略）: {exc}")
        return False


# ---------------------------------------------------------------------------
# localStorage / Cookie 会话导入导出
# ---------------------------------------------------------------------------


def _iter_frame_tree(node: dict[str, Any]) -> Iterable[dict[str, Any]]:
    frame = node.get("frame") if isinstance(node, dict) else None
    if isinstance(frame, dict):
        yield frame
    for child in node.get("childFrames") or []:
        yield from _iter_frame_tree(child)


def _frame_origin(frame: dict[str, Any]) -> str:
    url = str(frame.get("url") or "")
    if not url.startswith(("http://", "https://")):
        return ""
    parsed = urllib.parse.urlsplit(url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def export_local_storage(cdp: CdpConnection) -> dict[str, dict[str, str]]:
    """枚举当前所有 frame 的 origin，并通过隔离世界读取其 localStorage。"""
    result: dict[str, dict[str, str]] = {}
    try:
        tree = cdp.call("Page.getFrameTree").get("frameTree") or {}
    except Exception:
        tree = {}
    frames = list(_iter_frame_tree(tree))
    origins: set[str] = {START_ORIGIN}
    for frame in frames:
        origin = _frame_origin(frame)
        if origin:
            origins.add(origin)

    for frame in frames:
        frame_id = str(frame.get("id") or "")
        origin = _frame_origin(frame)
        if not frame_id or not origin:
            continue
        try:
            created = cdp.call(
                "Page.createIsolatedWorld",
                {"frameId": frame_id, "worldName": "deltaforce-cloud-export", "grantUniveralAccess": True},
            )
            ctx_id = created.get("executionContextId")
            if not ctx_id:
                continue
            raw = cdp.evaluate(
                "JSON.stringify(Object.assign({}, window.localStorage))",
                context_id=int(ctx_id),
            )
            parsed = json.loads(raw) if isinstance(raw, str) and raw else {}
            if isinstance(parsed, dict):
                bucket = result.setdefault(origin, {})
                for k, v in parsed.items():
                    bucket[str(k)] = str(v)
        except Exception:
            continue

    # 当前主页面即使 Page.getFrameTree 暂不可用，也兜底读一次。
    try:
        main_origin = cdp.evaluate("String(location.origin || '')")
        if isinstance(main_origin, str) and main_origin.startswith(("http://", "https://")):
            raw = cdp.evaluate("JSON.stringify(Object.assign({}, window.localStorage))")
            parsed = json.loads(raw) if isinstance(raw, str) and raw else {}
            if isinstance(parsed, dict):
                bucket = result.setdefault(main_origin, {})
                for k, v in parsed.items():
                    bucket[str(k)] = str(v)
                origins.add(main_origin)
    except Exception:
        pass

    # 不保留空 origin，避免会话文件膨胀。
    return {origin: items for origin, items in result.items() if items and origin in origins}


def _cookie_for_export(cookie: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _COOKIE_FIELDS:
        if key not in cookie:
            continue
        val = cookie[key]
        if key == "expires" and (not isinstance(val, (int, float)) or float(val) <= 0):
            continue
        if val is None:
            continue
        out[key] = val
    return out


def _cookie_for_import(cookie: dict[str, Any]) -> dict[str, Any]:
    out = _cookie_for_export(cookie)
    name = str(out.get("name") or "")
    if not name:
        raise ValueError("Cookie 缺少 name")
    out["name"] = name
    out["value"] = str(out.get("value") or "")
    if not out.get("domain") and not out.get("url"):
        raise ValueError(f"Cookie {name} 缺少 domain/url")
    out["path"] = str(out.get("path") or "/")
    return out


def export_session(cdp: CdpConnection) -> dict[str, Any]:
    cookies_res = cdp.call("Network.getAllCookies")
    cookies = [_cookie_for_export(c) for c in (cookies_res.get("cookies") or []) if isinstance(c, dict)]
    cookies = [c for c in cookies if c.get("name") and c.get("domain")]
    cookies.sort(key=lambda c: (str(c.get("domain", "")), str(c.get("path", "")), str(c.get("name", ""))))
    local_storage = export_local_storage(cdp)
    try:
        final_url = str(cdp.evaluate("String(location.href || '')") or "")
    except Exception:
        final_url = ""
    return {
        "version": SESSION_VERSION,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cookies": cookies,
        "local_storage": local_storage,
        # final_url 仅供排查（不含查询参数中的敏感值由调用方决定不使用）；序列化时会剔除。
        "final_url": final_url,
    }


def validate_session(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("会话格式错误：根节点必须是对象")
    version = int(data.get("version") or 0)
    if version != SESSION_VERSION:
        raise ValueError(f"不支持的会话版本: {version}")
    cookies = data.get("cookies")
    if not isinstance(cookies, list):
        raise ValueError("会话格式错误：cookies 必须是数组")
    local_storage = data.get("local_storage") or {}
    if not isinstance(local_storage, dict):
        raise ValueError("会话格式错误：local_storage 必须是对象")
    return data


def apply_session(cdp: CdpConnection, data: dict[str, Any], *, url: str = START_URL) -> dict[str, Any]:
    validate_session(data)
    cookies = [_cookie_for_import(c) for c in (data.get("cookies") or []) if isinstance(c, dict)]
    set_cookie_errors = 0
    if cookies:
        try:
            cdp.call("Network.setCookies", {"cookies": cookies})
        except Exception as exc:
            print(f"[Cloud][Session] 批量注入 Cookie 失败，逐条重试: {exc}")
            for cookie in cookies:
                try:
                    cdp.call("Network.setCookies", {"cookies": [cookie]})
                except Exception as one_exc:
                    set_cookie_errors += 1
                    print(f"[Cloud][Session] 跳过无法注入的 Cookie {cookie.get('name')}: {one_exc}")

    storage = data.get("local_storage") or {}
    storage_items = 0
    storage_errors = 0
    origins_to_restore: list[tuple[str, dict[str, Any]]] = []
    for origin, items in storage.items():
        if isinstance(items, dict) and items:
            origins_to_restore.append((str(origin), items))

    if origins_to_restore:
        try:
            cdp.call("DOMStorage.enable")
        except Exception:
            pass
        for origin, items in origins_to_restore:
            if not origin.startswith(("http://", "https://")):
                continue
            for key, value in items.items():
                try:
                    cdp.call(
                        "DOMStorage.setDOMStorageItem",
                        {
                            "storageId": {"securityOrigin": origin, "isLocalStorage": True},
                            "key": str(key),
                            "value": str(value),
                        },
                    )
                    storage_items += 1
                except Exception as exc:
                    storage_errors += 1
                    print(f"[Cloud][Session] 跳过无法注入的 localStorage {origin}::{key}: {exc}")

    navigate(cdp, url, wait_ready=30.0, settle=2.5)
    # 某些站点在首次导航后才建立存储分区；再补一次即可覆盖。
    if origins_to_restore:
        for origin, items in origins_to_restore:
            for key, value in items.items():
                try:
                    cdp.call(
                        "DOMStorage.setDOMStorageItem",
                        {
                            "storageId": {"securityOrigin": origin, "isLocalStorage": True},
                            "key": str(key),
                            "value": str(value),
                        },
                    )
                except Exception:
                    pass
    return {
        "cookies_total": len(cookies),
        "cookies_set": len(cookies) - set_cookie_errors,
        "cookies_errors": set_cookie_errors,
        "storage_items_set": storage_items,
        "storage_errors": storage_errors,
    }


# ---------------------------------------------------------------------------
# 会话序列化（gzip + Base64）
# ---------------------------------------------------------------------------


def serialize_session(data: dict[str, Any]) -> str:
    validate_session(data)
    payload = {
        "version": SESSION_VERSION,
        "exported_at": data.get("exported_at") or datetime.now().astimezone().isoformat(timespec="seconds"),
        "cookies": data.get("cookies") or [],
        "local_storage": data.get("local_storage") or {},
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=False).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=9, mtime=0)
    return base64.b64encode(compressed).decode("ascii")


def deserialize_session(blob: str | bytes) -> dict[str, Any]:
    if isinstance(blob, bytes):
        text = blob.decode("utf-8", errors="strict")
    else:
        text = str(blob)
    text = text.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("会话内容为空")
    if text.startswith("{"):
        data = json.loads(text)
        return validate_session(data)
    cleaned = "".join(text.split())
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except Exception:
        raw = base64.b64decode(cleaned + "=" * (-len(cleaned) % 4))
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    return validate_session(data)


def save_session_blob(path: Path, data: dict[str, Any]) -> int:
    blob = serialize_session(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(blob, encoding="ascii")
    os.replace(tmp, path)
    return len(blob)


def load_session_blob(path: Path) -> dict[str, Any]:
    return deserialize_session(path.read_text(encoding="utf-8", errors="strict"))


def session_summary(data: dict[str, Any]) -> str:
    cookies = data.get("cookies") or []
    storage = data.get("local_storage") or {}
    item_count = sum(len(v) for v in storage.values() if isinstance(v, dict))
    return f"cookies={len(cookies)}, localStorage origins={len(storage)}, items={item_count}"


# ---------------------------------------------------------------------------
# 外壳进程管理
# ---------------------------------------------------------------------------


def build_shell_command(
    *,
    url: str,
    title: str,
    profile_dir: Path,
    port: int,
    width: int = 1280,
    height: int = 720,
    exe: Path = SHELL_EXE,
    inject: Path = START_INJECT,
) -> list[str]:
    if not exe.is_file():
        raise FileNotFoundError(f"未找到云游戏外壳: {exe}")
    cmd = [
        str(exe),
        "--url",
        url,
        "--title",
        title,
        "--width",
        str(int(width)),
        "--height",
        str(int(height)),
        "--user-data-dir",
        str(Path(profile_dir).resolve()),
    ]
    if inject.is_file():
        cmd.extend(["--inject", str(Path(inject).resolve())])
    if port:
        cmd.extend(["--debug-port", str(int(port))])
    return cmd


def _browser_args() -> str:
    args: list[str] = []
    existing = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    if existing:
        args.append(existing)
    extra = (os.environ.get("DF_WEBVIEW_ARGS") or "").strip()
    if not extra:
        # GitHub-hosted / 无 GPU 的 Windows 会话里禁用 GPU 可避免 WebView2 首帧白屏。
        extra = "--disable-gpu"
    if extra:
        args.append(extra)
    proxy = (os.environ.get("DF_HTTPS_PROXY") or "").strip()
    if proxy and "--proxy-server" not in " ".join(args):
        args.append(f"--proxy-server={proxy}")
    # 去重后拼接，避免重复参数。
    seen: set[str] = set()
    parts: list[str] = []
    for chunk in args:
        for token in chunk.split():
            if token in seen:
                continue
            seen.add(token)
            parts.append(token)
    return " ".join(parts)


def launch_cloud_shell(
    *,
    url: str = START_URL,
    title: str = DEV_SHELL_TITLE,
    profile_dir: Path,
    port: int,
    exe: Path = SHELL_EXE,
    inject: Path = START_INJECT,
    width: int = 1280,
    height: int = 720,
) -> subprocess.Popen[Any]:
    profile_dir = Path(profile_dir)
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = build_shell_command(
        url=url,
        title=title,
        profile_dir=profile_dir,
        port=port,
        width=width,
        height=height,
        exe=exe,
        inject=inject,
    )
    env = os.environ.copy()
    compat = env.get("__COMPAT_LAYER", "").strip()
    if "HIGHDPIAWARE" not in compat.upper():
        env["__COMPAT_LAYER"] = f"{compat} HIGHDPIAWARE".strip()
    browser_args = _browser_args()
    if browser_args:
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = browser_args
    print(f"[Cloud][Shell] 启动云游戏外壳: profile={profile_dir} port={port} browser_args={browser_args!r}")
    return subprocess.Popen(
        cmd,
        cwd=str(exe.parent),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def focus_shell_window(title: str = DEV_SHELL_TITLE, timeout: float = 15.0) -> bool:
    """把云游戏外壳窗口恢复并置于前台（扫码登录时避免窗口藏在 IDE/浏览器后面）。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.FlashWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.FlashWindow.restype = wintypes.BOOL
        user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]

        deadline = time.monotonic() + float(timeout)
        hwnd = 0
        while time.monotonic() < deadline:
            hwnd = int(user32.FindWindowW("MaaEnd.CloudShell", title) or 0)
            if hwnd:
                break
            time.sleep(0.25)
        if not hwnd:
            return False
        SW_RESTORE = 9
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        HWND_TOPMOST = -1
        HWND_NOTOPMOST = -2
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.2)
        # 模拟一次 Alt 按键，绕过 Windows 的前台窗口抢占限制。
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 2, 0)
        user32.BringWindowToTop(hwnd)
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE)
        user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE)
        user32.SetForegroundWindow(hwnd)
        user32.FlashWindow(hwnd, True)
        return bool(user32.IsWindowVisible(hwnd))
    except Exception as exc:
        print(f"[Cloud][Shell] 前台窗口切换失败（忽略）: {exc}")
        return False


def terminate_shell(proc: subprocess.Popen[Any] | None, timeout: float = 5.0) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass


def remove_tree_quietly(path: Path) -> None:
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass
