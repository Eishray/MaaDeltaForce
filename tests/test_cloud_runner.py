from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from cloud import run_cloud
from cloud.session_bridge import (
    _browser_args,
    _cookie_for_export,
    apply_session,
    build_shell_command,
    classify_page_state,
    deserialize_session,
    export_local_storage,
    serialize_session,
    session_summary,
    validate_session,
)


class CloudSessionTests(unittest.TestCase):
    def test_session_blob_roundtrip_and_strips_metadata(self) -> None:
        data = {
            "version": 1,
            "exported_at": "2026-12-15T12:00:00+08:00",
            "final_url": "https://start.qq.com/#/game/600185?pass=1",
            "cookies": [
                {
                    "name": "session",
                    "value": "abc",
                    "domain": ".qq.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "expires": 1900000000,
                    "size": 99,
                    "session": False,
                    "sameSite": "Lax",
                }
            ],
            "local_storage": {"https://start.qq.com": {"token": "t1"}},
        }
        blob = serialize_session(data)
        self.assertNotIn("{", blob)
        restored = deserialize_session(blob)
        self.assertEqual(restored["cookies"][0]["name"], "session")
        self.assertEqual(restored["local_storage"]["https://start.qq.com"]["token"], "t1")
        self.assertNotIn("final_url", restored)
        self.assertEqual(restored["cookies"][0]["size"], 99)  # 会话文件保留原字段，注入时再过滤
        summary = session_summary(restored)
        self.assertIn("cookies=1", summary)
        self.assertIn("origins=1", summary)

    def test_plain_json_session_is_accepted(self) -> None:
        raw = json.dumps({"version": 1, "cookies": [], "local_storage": {}})
        data = deserialize_session(raw)
        self.assertEqual(data["version"], 1)

    def test_validate_session_rejects_wrong_version(self) -> None:
        with self.assertRaises(ValueError):
            validate_session({"version": 2, "cookies": []})
        with self.assertRaises(ValueError):
            validate_session([])

    def test_cookie_import_whitelist_drops_readonly_fields(self) -> None:
        cookie = _cookie_for_export(
            {
                "name": "a",
                "value": "b",
                "domain": ".qq.com",
                "path": "/",
                "expires": -1,
                "size": 10,
                "session": True,
                "httpOnly": True,
                "secure": True,
                "sameSite": "None",
            }
        )
        self.assertNotIn("size", cookie)
        self.assertNotIn("session", cookie)
        self.assertNotIn("expires", cookie)
        self.assertEqual(cookie["sameSite"], "None")

    def test_apply_session_sets_cookies_and_dom_storage(self) -> None:
        calls: list[tuple[str, dict]] = []

        class FakeCdp:
            def call(self, method: str, params: dict | None = None) -> dict:
                calls.append((method, params or {}))
                return {}

            def evaluate(self, expression: str, **kwargs: object) -> str:
                if "readyState" in expression:
                    return "complete"
                if "location.href" in expression:
                    return "https://start.qq.com/test"
                return ""

        data = {
            "version": 1,
            "cookies": [
                {
                    "name": "sid",
                    "value": "v",
                    "domain": ".qq.com",
                    "path": "/",
                    "secure": True,
                    "size": 3,
                    "session": True,
                }
            ],
            "local_storage": {"https://start.qq.com": {"k": "v"}},
        }
        with patch("cloud.session_bridge.time.sleep", lambda *_: None):
            summary = apply_session(FakeCdp(), data, url="https://start.qq.com/test")
        self.assertEqual(summary["cookies_set"], 1)
        self.assertEqual(summary["storage_items_set"], 1)  # 计数为首次注入；导航后还有一次静默补偿写入
        self.assertEqual(sum(1 for m, _ in calls if m == "DOMStorage.setDOMStorageItem"), 2)
        methods = [m for m, _ in calls]
        self.assertIn("Network.setCookies", methods)
        self.assertIn("DOMStorage.setDOMStorageItem", methods)
        self.assertIn("Page.navigate", methods)
        cookie_param = next(p for m, p in calls if m == "Network.setCookies")["cookies"][0]
        self.assertNotIn("size", cookie_param)
        storage_call = next(p for m, p in calls if m == "DOMStorage.setDOMStorageItem")
        self.assertEqual(storage_call["storageId"], {"securityOrigin": "https://start.qq.com", "isLocalStorage": True})

    def test_export_local_storage_merges_frames_and_ignores_bad_origins(self) -> None:
        class FakeCdp:
            def call(self, method: str, params: dict | None = None) -> dict:
                if method == "Page.getFrameTree":
                    return {
                        "frameTree": {
                            "frame": {"id": "f1", "url": "https://start.qq.com/game"},
                            "childFrames": [
                                {"frame": {"id": "f2", "url": "https://start.qq.com/embed"}},
                                {"frame": {"id": "f3", "url": "about:blank"}},
                            ],
                        }
                    }
                if method == "Page.createIsolatedWorld":
                    return {"executionContextId": 11 if params.get("frameId") == "f1" else 12}
                return {}

            def evaluate(self, expression: str, *, context_id: int | None = None, await_promise: bool = False):
                if "localStorage" in expression:
                    return json.dumps({"a": "1"}) if context_id == 11 else json.dumps({"b": "2"})
                if "location.origin" in expression:
                    return "https://start.qq.com"
                return ""

        out = export_local_storage(FakeCdp())
        self.assertEqual(out, {"https://start.qq.com": {"a": "1", "b": "2"}})

    def test_classify_page_state(self) -> None:
        self.assertEqual(classify_page_state("QQ登录 微信登录 扫码登录"), "login_required")
        self.assertEqual(classify_page_state("开始游戏 启动游戏 继续游戏"), "logged_in")
        self.assertEqual(classify_page_state("QQ登录 启动游戏"), "login_required")
        # 登录后 START 启动器/游戏内菜单的真实文案：没有「启动游戏」也必须是 logged_in。
        launcher_text = "菜单栏在这里（Shift+Tab可快速唤起） 剩余时长：9小时57分钟 启用全屏 退出游戏"
        self.assertEqual(classify_page_state(launcher_text), "logged_in")
        self.assertEqual(classify_page_state(""), "unknown")
        self.assertEqual(classify_page_state("加载中..."), "unknown")


class ShellCommandTests(unittest.TestCase):
    def test_shell_command_uses_dev_profile_and_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "maaend-cloud.exe"
            inject = root / "inject.js"
            exe.write_bytes(b"stub")
            inject.write_text("//", encoding="utf-8")
            cmd = build_shell_command(
                url="https://start.qq.com/game",
                title="DeltaForce CloudShell [DEV]",
                profile_dir=root / "profile",
                port=9555,
                exe=exe,
                inject=inject,
            )
            self.assertEqual(cmd[0], str(exe))
            self.assertIn("--debug-port", cmd)
            self.assertEqual(cmd[cmd.index("--debug-port") + 1], "9555")
            self.assertEqual(cmd[cmd.index("--user-data-dir") + 1], str((root / "profile").resolve()))
            self.assertEqual(cmd[cmd.index("--inject") + 1], str(inject.resolve()))

    def test_browser_args_default_gpu_off_and_optional_proxy(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            args = _browser_args()
            self.assertIn("--disable-gpu", args)
        with patch.dict(os.environ, {"DF_WEBVIEW_ARGS": "", "DF_HTTPS_PROXY": "http://127.0.0.1:7890"}, clear=True):
            args = _browser_args()
            self.assertIn("--disable-gpu", args)
            self.assertIn("--proxy-server=http://127.0.0.1:7890", args)
        with patch.dict(os.environ, {"DF_WEBVIEW_ARGS": "--use-angle=swiftshader"}, clear=True):
            args = _browser_args()
            self.assertIn("--use-angle=swiftshader", args)
            self.assertNotIn("--disable-gpu", args)


class CloudRunnerUnitTests(unittest.TestCase):
    def test_build_task_steps(self) -> None:
        run_steps = run_cloud.build_task_steps("run", "all")
        self.assertEqual(len(run_steps), 1)
        self.assertEqual(run_steps[0].task, "BlackSiteProfitCraftEntry")
        self.assertIn("--profit", run_steps[0].extra_args)

        dry_steps = run_cloud.build_task_steps("dry-run", "2")
        self.assertEqual([s.task for s in dry_steps], ["EnterBlackSiteEntry", "BlackSiteProfitCraftEntry"])
        self.assertIn("--dry-run", dry_steps[-1].extra_args)
        self.assertEqual(dry_steps[-1].extra_args[-4:], ["--profit", "--level", "2", "--dry-run"])

        self.assertEqual(run_cloud.build_task_steps("probe", "all"), [])

    def test_build_maa_command_has_cloud_flags(self) -> None:
        step = run_cloud.build_task_steps("run", "all")[0]
        cmd = run_cloud.build_maa_command("python", 9333, step)
        self.assertEqual(cmd[0], "python")
        self.assertIn("maa_runner.py", " ".join(cmd))
        for expected in ("--env", "dev", "--controller", "cdp", "--cdp-port", "9333", "--no-auto-launch", "--no-save-draw", "--profit", "--level", "all"):
            self.assertIn(expected, cmd)

    def test_classify_task_failure(self) -> None:
        self.assertEqual(run_cloud.classify_task_failure("CloudStartLoginRequired 扫码登录"), "login_required")
        self.assertEqual(run_cloud.classify_task_failure("G.T.I. SECURITY 安全验证"), "security_verify")
        self.assertEqual(run_cloud.classify_task_failure("执行超过 1500s"), "timeout")
        self.assertEqual(run_cloud.classify_task_failure("Recognition failed"), "failed")

    def test_extract_summary_lines_filters_noise(self) -> None:
        log = "\n".join(
            [
                "[Runner][DEV] 开始执行任务: BlackSiteProfitCraftEntry (override={'x': 1})",
                "[ProfitPlan] 快照时间: 2026-12-15 | 等级: all",
                "  - 技术中心(tech   ): Top1=A (+100/h) | 顺延备选: B",
                "[MaaCraft] 本轮结束状态：",
                "  - 工作台(work   ): 剩余 1:02:03",
                "random noise",
                "[MaaCraft] 任务失败: boom",
            ]
        )
        out = run_cloud.extract_summary_lines(log)
        text = "\n".join(out)
        self.assertNotIn("override=", text)
        self.assertNotIn("random noise", text)
        self.assertIn("[ProfitPlan] 快照时间", text)
        self.assertIn("Top1=A", text)
        self.assertIn("任务失败: boom", text)

    def test_sanitized_screenshot_masks_uid_chat_and_qr(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (1280, 720), (255, 255, 255)).save(buf, format="PNG")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "shot.jpg"
            self.assertTrue(run_cloud.save_sanitized_screenshot(buf.getvalue(), dest, mask_login_qr=True))
            with Image.open(dest) as im:
                self.assertEqual(im.size, (1280, 720))
                self.assertLess(im.getpixel((10, 10))[0], 10)  # CN-UID 水印区
                self.assertLess(im.getpixel((10, 700))[0], 10)  # 聊天区
                self.assertLess(im.getpixel((512, 340))[0], 10)  # 登录二维码区
                self.assertGreater(im.getpixel((700, 360))[0], 240)  # 其余画面保留

    def test_write_reports_redacts_secrets_and_contains_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            result = run_cloud.RunResult(mode="run", status="success", exit_code=0, login_state="logged_in")
            log = "[MaaCraft] token=supersecret123 CN-UID:12345678\n[ProfitPlan] 快照时间: now\n"
            with patch.dict(os.environ, {"GITHUB_SERVER_URL": "", "GITHUB_REPOSITORY": "", "GITHUB_RUN_ID": ""}, clear=False):
                run_cloud.write_reports(out, result, log, restored=[], saved=[], state_restored=False)
            report = (out / "report.md").read_text(encoding="utf-8")
            saved_log = (out / "task.log").read_text(encoding="utf-8")
            self.assertIn("✅ 成功", report)
            self.assertIn("[ProfitPlan] 快照时间", report)
            self.assertNotIn("supersecret123", report)
            self.assertNotIn("12345678", report)
            self.assertNotIn("supersecret123", saved_log)
            payload = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "success")

    def test_state_restore_and_save_skip_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_dir = root / "config"
            state_dir = root / "state"
            config_dir.mkdir()
            state_dir.mkdir()
            (state_dir / "profit_exclude.json").write_text('{"items":{"A":{}}}', encoding="utf-8")
            (state_dir / "bench_state.json").write_text("{broken", encoding="utf-8")
            with patch.object(run_cloud, "CONFIG_DIR", config_dir):
                restored = run_cloud.restore_cloud_state(state_dir)
                self.assertEqual(restored, ["profit_exclude.json"])
                self.assertIn('"A"', (config_dir / "profit_exclude.json").read_text(encoding="utf-8"))
                (config_dir / "bench_state.json").write_text('{"ok": true}', encoding="utf-8")
                out_dir = root / "state-out"
                saved = run_cloud.save_cloud_state(out_dir)
                self.assertIn("profit_exclude.json", saved)
                self.assertIn("bench_state.json", saved)
                self.assertTrue((out_dir / "bench_state.json").is_file())


if __name__ == "__main__":
    unittest.main()
