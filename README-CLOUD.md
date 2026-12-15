# GitHub Actions 云端运行（MaaDeltaForce Cloud）

本项目新增了基于 **GitHub-hosted Windows runner** 的云端运行模式，把桌面端原本的「长驻 GUI + 无人值守循环」拆成 GitHub Actions 的**单次调度任务**：

```text
GitHub Actions cron / 手动触发
        │
        ▼
windows-latest（临时 Windows 桌面会话）
        │  checkout + Python 3.11 + requirements-cloud.txt
        │  restore Actions Cache（制造排除清单、上次刷新后的登录会话）
        ▼
cloud/run_cloud.py
        │  1. 启动 cloud-shell/maaend-cloud.exe（独立临时 WebView2 profile + CDP）
        │  2. 通过 CDP 注入登录会话（Cookie + localStorage）
        │  3. 调用 maa_runner.py 执行一次 BlackSiteProfitCraftEntry
        │  4. 成功后 ExitCloudGameEntry 退出云游戏
        │  5. 刷新登录会话、写回 Actions Cache
        │  6. 生成脱敏报告/截图 → artifact + Job Summary
        ▼
结束（不常驻、不进入 --loop、不占用 6 小时上限）
```

核心改动：

| 文件 | 作用 |
| --- | --- |
| `.github/workflows/cloud-run.yml` | 定时/手动工作流：安装最小依赖、恢复缓存、注入会话、运行、上传脱敏产物、保存缓存 |
| `cloud/session_bridge.py` | 启动调试外壳、CDP 连接、Cookie/localStorage 会话导入导出、登录态判断 |
| `cloud/session_cli.py` | 本机登录助手：打开独立调试外壳扫码登录，导出 `cloud-session.b64` |
| `cloud/run_cloud.py` | 云端编排：恢复/保存状态、注入会话、调用 `maa_runner.py`、优雅退游、刷新会话、生成报告 |
| `requirements-cloud.txt` | 云端最小依赖（不含 PySide6 / Fluent GUI / pywin32） |
| `tests/test_cloud_runner.py` | 云端会话、命令、脱敏、状态缓存与报告单元测试 |

原有桌面 GUI、本地 `gui_app.py` 与 `--loop` 行为保持不变。

---

## 快速开始

### 0. 准备工作流权限

在 GitHub 仓库页面进入 **Settings → Actions → General → Workflow permissions**，选择 **Read and write permissions**（工作流自身声明了 `actions: write` 用于读写 Actions Cache）。Fork 仓库首次使用时，进入 **Actions** 页面点击启用工作流。

### 1. 本机导出登录会话

云游戏账号登录需要扫码，无法在临时 runner 上无人值守完成；因此先在本机完成一次扫码，把登录会话导出成一个小文件：

```powershell
# 在项目根目录执行
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-cloud.txt
.venv\Scripts\python.exe -X utf8 cloud\session_cli.py login
```

脚本会：

1. 打开独立调试外壳并自动置于前台（标题 `DeltaForce CloudShell [DEV]`，独立 WebView2 profile，不会与桌面 GUI 的 prod/dev 缓存冲突；这是独立桌面窗口，不在浏览器标签页中）；
2. 等待你扫码登录 START 云游戏；
3. 检测到页面出现「启动游戏 / 继续游戏」等入口后，自动导出 **`cloud-session.b64`**，并关闭外壳。

如果本机已经安装依赖，也可以直接 `python -X utf8 cloud\session_cli.py login`。默认最长等待 300 秒，可用 `--timeout` 调整。

### 2. 把会话写入仓库 Secret

把 `cloud-session.b64` 的**整行内容**保存为仓库 Secret，名称为 **`DF_SESSION_B64`**：

```powershell
# 使用 GitHub CLI
gh secret set DF_SESSION_B64 < cloud-session.b64
```

或手动操作：

1. GitHub 仓库 → **Settings → Secrets and variables → Actions**；
2. **New repository secret**；
3. Name 填 `DF_SESSION_B64`，Secret 粘贴 `cloud-session.b64` 文件内容（单行文本）；
4. **Add secret**。

> 该 Secret 等价于云游戏登录凭证，只保存在 GitHub 加密 Secret 中；`cloud-session.b64` 已加入 `.gitignore`，不要提交到仓库，也不要作为 artifact 上传。

### 3. 手动验证云端链路

进入 **Actions → Cloud Run (GitHub-hosted) → Run workflow**：

| 输入 | 说明 |
| --- | --- |
| `mode` | 先选 `probe` 验证登录与 START 页面；再选 `run` 执行一次收菜并制造；`dry-run` 只识别不点击 |
| `level` | 制造台等级折算，默认 `all` |
| `refresh_session` | 更新了 `DF_SESSION_B64` 后再次手动运行时勾选，忽略 Actions Cache 里的旧会话 |
| `runner` | 留空使用 `windows-latest`；填写自建 Windows runner 标签可使用国内/固定出口机器 |

`probe` 成功时 Job Summary 会显示「✅ 成功」与 `logged_in`，artifact 里有脱敏后的 START 页面截图。

### 4. 自动定时运行

`cloud-run.yml` 默认每 3 小时调度一次：

```yaml
on:
  schedule:
    - cron: "23 */3 * * *"   # UTC；北京时间 08:23 / 11:23 / 14:23 / 17:23 / 20:23 / 23:23 / 02:23 / 05:23
```

GitHub 的定时任务可能延迟数分钟到数十分钟；每个任务只跑一次「收菜并制造」后退出。需要调整频率直接改 `cron` 即可（GitHub 最短间隔约 5 分钟，公开仓库的 standard runner 分钟数不计费；私有仓库按账户额度计费）。

> 正常进入并完成一轮游戏只需约 1-3 分钟。工作流把单步任务超时设为 12 分钟、job 超时设为 35 分钟；任务执行期间每 15 秒通过独立 CDP 连接抓一张 `live-*.jpg`（同时写入 `cloud-out`），若流程在 12 分钟内卡住，超时后会连同这些周期截图一起上传，便于直接定位停在哪一屏。若云游戏流媒体在海外 runner 上持续报「连接断开，游戏已退出: -1」，建议改用中国大陆的自建 Windows runner。

### 5. 登录过期后如何更新

云游戏登录态会过期；Start 页面要求重新登录时，工作流以退出码 `2` 结束，报告状态为 **`🔐 需要更新登录会话`**，artifact 中有一张已遮盖二维码的登录页截图。

处理步骤：

1. 本机重新运行 `python -X utf8 cloud\session_cli.py login` 生成新的 `cloud-session.b64`；
2. 用新内容更新 Secret `DF_SESSION_B64`；
3. 手动运行工作流，勾选 **`refresh_session`**（否则会优先使用 Actions Cache 里的旧会话）；
4. 本次成功后，刷新后的会话会再次写入缓存，后续定时任务继续使用缓存。

如果缓存因 7 天未访问被回收，工作流会自动回退到 Secret 播种；如果 Secret 也已过期，需要按上面步骤重新导出。

---

## 实现细节

### 会话为什么是 Cookie + localStorage，而不是复制 profile

GitHub-hosted runner 每台都是新机器，WebView2 / Chromium 在 Windows 上用 DPAPI 加密 Cookie，跨机器复制 `EBWebView` 目录后 Cookie 无法解密。因此云端流程使用全新临时 profile，并通过 CDP 恢复可移植的登录态：

- `Network.getAllCookies` 导出全部 Cookie（过滤 `size/session` 等只读字段后保存）；
- 对所有 frame 的 origin 用隔离世界读取 `localStorage`；
- 云端启动全新 profile 后，先 `Network.setCookies`，再用 `DOMStorage.setDOMStorageItem` 恢复 localStorage，然后导航到 START 页面并检测登录态。

已通过两类实测：合成站点验证了完整闭环（写入 Cookie+localStorage → 全新 profile 导入 → 恢复已登录页面）；真实 START 页面验证了外壳启动、CDP 截图与登录态识别（未登录时正确判定 `login_required`）。若腾讯后续把登录态迁移到 IndexedDB，需要扩展桥接逻辑。

### 为什么云端要强制 1280x720 视口

GitHub-hosted Windows runner 的虚拟桌面默认只有 1024x768，`maaend-cloud.exe` 请求 1280x720 窗口时会被系统压窄成约 1028x720，导致 720p Pipeline 的 ROI/坐标大量越界（MaaFramework 日志会出现 `roi is out of range [image.size()=[1028,720]]`），识别不到「生涯 / 启动」等按钮而无法进入游戏。

云端流程因此通过 CDP `Emulation.setDeviceMetricsOverride` 把页面 CSS 视口与截图固定为 **1280x720**：

- `cloud/run_cloud.py` 启动后立即调用 `force_viewport(cdp, 1280, 720)`；
- 调用 `maa_runner.py` 时注入环境变量 `DF_CLOUD_VIEWPORT=1280x720`，`CdpCloudController` 在 `connect()` 时再次应用覆盖；
- 桌面本地开发/`--controller cloud` 不设置该变量时行为不变。

### 工作流参数与退出码

`cloud/run_cloud.py` 退出码：

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功（`run` / `dry-run` / `probe` 已达到目标） |
| `2` | 登录会话失效，页面要求重新扫码 |
| `1` | 其他失败（超时、安全验证、启动失败等） |

运行结束后写入 `cloud-out/`：

- `report.md`：Job Summary 内容；
- `report.json`：结构化结果（不含任何 Cookie/Token）；
- `task.log`：项目运行日志的脱敏副本；
- `maafw-digest.log`：MaaFramework 识别/节点流转日志的脱敏摘要（有生成日志时）；
- `01-start.jpg` / `02-after-task.jpg` / `03-final.jpg`：脱敏截图（左上角 CN-UID 水印区、左下角聊天区涂黑；登录失效时保存的 `01-login-required.jpg` 会额外遮盖二维码）；
- `live-01-*.jpg`：主任务执行期间每 15 秒（可用环境变量 `DF_CLOUD_SCREENSHOT_INTERVAL` 调整）抓取的实时脱敏截图，用于定位卡在哪一屏。

`cloud-out` 随工作流 artifact 上传（保留 14 天）。

### 状态持久化

- **收菜排除清单** `config/profit_exclude.json`、**制造台状态** `config/bench_state.json` 通过 `actions/cache` 跨运行保存：运行前恢复到仓库目录，运行后写回缓存；
- **登录会话**每次成功运行后刷新写入缓存 `cloud-cache/session.b64`，键前缀 `df-cloud-session-`；
- 不保存 WebView2 profile，不保存 `debug/` 全量日志。

### 可选配置

| 类型 | 名称 | 作用 |
| --- | --- | --- |
| Secret | `DF_SESSION_B64` | 初始登录会话（必需） |
| Secret | `DF_HTTPS_PROXY` | 可选：让 WebView2 与行情/反馈请求走代理，例如 `http://host:port`；同时作为 `HTTPS_PROXY` 提供给 `maa_runner.py` |
| Variable | `DF_WEBVIEW_ARGS` | 可选：覆盖 WebView2 额外参数；留空时默认 `--disable-gpu`（无 GPU 的 runner 上避免首帧白屏） |

`DF_WEBVIEW_ARGS` 可设为 `--use-angle=swiftshader --disable-gpu-sandbox` 等。未手动指定 `--proxy-server` 且配置了 `DF_HTTPS_PROXY` 时，会自动追加 `--proxy-server=<DF_HTTPS_PROXY>`。不要在公开仓库的 Variable 里放代理凭证，凭证请通过 `DF_HTTPS_PROXY` 这个 Secret 传入。

### 区域与延迟

GitHub-hosted `windows-latest` 位于 GitHub/Azure 的海外区域，访问腾讯 START 云游戏时可能遇到地区限制、流媒体连接不稳定或直接报错「连接断开，游戏已退出: -1」。已实测的典型表现是：

- 登录态注入与 START 页面正常，云游戏流媒体在海外 runner 上偶发「连接断开，游戏已退出: -1」；
- 相同会话与同一套 Pipeline 在中国大陆本机网络上可以完成完整一轮「进入游戏 → 点击顶部「特勤处」标签 → 收菜/制造」，并正确识别四个制造台；
- 工作流已对加载、断开弹窗、模式选择卡片、3D 特勤处大厅返回大厅等界面做了处理，并在任务执行期间每 15 秒抓一次实时截图写入 artifact，卡住时可直接看 `live-*.jpg` 判断停在哪一屏。

如果实测云游戏串流在海外 runner 上不可用：

1. 在一台位于中国大陆的 Windows 机器上安装 GitHub Actions self-hosted runner；
2. 手动触发工作流时在 `runner` 输入里填写该 runner 的标签；
3. 想让定时任务也走自建 runner，把 `cloud-run.yml` 的 `runs-on` 改成该标签（例如 `runs-on: self-hosted`）。

自建 runner 同样要求已安装 Microsoft Edge WebView2 Runtime（工作流里的 `Ensure Microsoft Edge WebView2 Runtime` 步骤会自动检查并安装）。

---

## 本机调试

不经过 GitHub Actions，也可以直接在本机模拟云端单次流程：

```powershell
# 1) 只探测登录态与 START 页面
python -X utf8 cloud\run_cloud.py --mode probe --session-in cloud-session.b64 --session-out cloud-session.b64 --out-dir cloud-out

# 2) 只识别不点击
python -X utf8 cloud\run_cloud.py --mode dry-run --session-in cloud-session.b64 --session-out cloud-session.b64 --out-dir cloud-out

# 3) 执行一次收菜并制造
python -X utf8 cloud\run_cloud.py --mode run --session-in cloud-session.b64 --session-out cloud-session.b64 --out-dir cloud-out
```

其他会话工具：

```powershell
python -X utf8 cloud\session_cli.py status --port 9229
python -X utf8 cloud\session_cli.py export --port 9229 --out cloud-session.b64
python -X utf8 cloud\session_cli.py import --port 9229 --session cloud-session.b64
```

`run_cloud.py` 会自行启动独立外壳，请先关闭通过 `session_cli.py login` 打开的外壳，避免抢占窗口；端口默认自动选择空闲端口。

运行云端相关单元测试：

```powershell
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_cloud_runner -v
```

---

## 目录与忽略项

```text
cloud/
  __init__.py
  session_bridge.py     # 会话桥接 + 外壳启动
  session_cli.py        # 本机扫码登录/导出/导入
  run_cloud.py          # 云端单次运行编排
.github/workflows/
  cloud-run.yml         # GitHub Actions 工作流
README-CLOUD.md
requirements-cloud.txt
cloud-session.b64       # 本地生成，已忽略，绝不提交
cloud-cache/            # Actions 缓存工作目录（本地运行时生成），已忽略
cloud-out/              # 报告/截图/日志输出，已忽略
```
