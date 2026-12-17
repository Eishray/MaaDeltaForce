<!-- markdownlint-disable MD028 MD029 MD033 MD041 -->
<div align="center">
  <img alt="MaaDeltaForce LOGO" src="./resource/image/brand/maadf-logo-512.png" width="240" height="240" />

# MaaDeltaForce

  <p align="center">
    <em>✨《三角洲行动》特勤处后台自动化小助手 ✨</em>
    <br />
    <br />
    <a href="https://github.com/quensol/MaaDeltaForce/releases/latest"><strong>下载最新版</strong></a>
    ·
    <a href="./CHANGELOG.md">更新日志</a>
    ·
    <a href="https://github.com/quensol/MaaDeltaForce/issues">反馈 Bug / 提建议</a>
  </p>

  <p align="center">
    <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D7?style=flat-square&logo=windows" />
    <img alt="Language" src="https://img.shields.io/badge/Language-Python%203.11%20%2F%20Pipeline-3776AB?style=flat-square&logo=python&logoColor=white" />
    <a href="https://github.com/quensol/MaaDeltaForce/blob/main/LICENSE"><img alt="License" src="https://img.shields.io/github/license/quensol/MaaDeltaForce?style=flat-square" /></a>
    <br />
    <a href="https://maafw.com/" target="_blank"><img alt="MaaFramework" src="https://raw.githubusercontent.com/MaaXYZ/MaaFramework/refs/heads/main/docs/static/maafw.svg" /></a>
    <a href="https://github.com/quensol/MaaDeltaForce/releases/latest"><img alt="Release" src="https://img.shields.io/github/v/release/quensol/MaaDeltaForce?style=flat-square&label=release&color=0B8A68" /></a>
    <a href="https://github.com/quensol/MaaDeltaForce/releases"><img alt="Downloads" src="https://img.shields.io/github/downloads/quensol/MaaDeltaForce/total?style=flat-square&color=0B8A68" /></a>
    <br />
    <img alt="Commit Activity" src="https://img.shields.io/github/commit-activity/m/quensol/MaaDeltaForce?style=flat-square&color=darkgreen" />
    <a href="https://github.com/quensol/MaaDeltaForce/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/quensol/MaaDeltaForce?style=flat-square&logo=github&color=darkgreen" /></a>
  </p>

基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 强力驱动！  
免装游戏本体 · 720p 后台云游戏收菜 · 实时最高时薪制造 · 开源免费 🎉

</div>

> [!Caution]
> 本项目**完全免费开源**，请务必仅从 [GitHub Releases](https://github.com/quensol/MaaDeltaForce/releases) 等官方渠道下载（每个版本均提供 `SHA256SUMS.txt` 校验文件）。切勿轻信任何二次打包、收费代售或第三方网盘来源，谨防捆绑木马或使用过期版本。

> [!Tip]
> 本项目正处于持续迭代中，内置**一键增量自动更新**与**软件内脱敏反馈**功能：
>
> - 遇到识别异常或功能建议，可直接在软件侧边栏点击「反馈」一键提交（自动脱敏、国内直连、无需 GitHub 账号），也可以前往 [GitHub Issues](https://github.com/quensol/MaaDeltaForce/issues) 反馈；
> - 欢迎各路大佬提交 PR，一起把 MaaDeltaForce 做得更稳、更好用！

---

## ✨ 功能一览

- ☁️ **免装本体 · 真后台运行不抢键鼠**
  - 内置轻量 720p 腾讯 START 云游戏外壳（Edge WebView2），通过 Win32 `PrintWindow` 后台抓帧 + `PostMessage` 后台交互运行；
  - 无需安装几十 GB 的游戏本体，公司电脑或轻薄本也能直接收菜，挂机时正常办公、刷剧、打别的游戏互不干扰；
  - 严格隔离 `DeltaForce CloudShell` 窗口标题，与 MaaEnd 等其他云游戏助手同时运行时互不冲突。
- 🚀 **全流程自动进特勤处**
  - 启动任务时自动拉起/连接 START 云游戏窗口，自动处理启动、加载、排队、进入烽火地带、跳过活动弹窗与 3D 备战室，直达特勤处制造页面。
- 📈 **联机实时最高时薪 & 自动顺延**
  - 接入 [moligod.com](https://moligod.com/) 实时特勤处制造行情，自动计算 **技术中心 / 工作台 / 制药台 / 防具台** 每小时净利最高的产品，完整适配新版「一键补齐清单」自动开造；
  - 遇到未解锁、等级不足或市场买不到的条目时自动持久化排除并顺延下一个备选；同时支持自定义静态制造队列。
- ⏱️ **无人值守循环 & 自动退游省时长**
  - 开启「无人值守循环」后，4 个工作台造完只要距离下次收菜超过设定阈值（默认 `10 分钟`），自动通过 `Shift+Tab` 安全退出云游戏释放云游戏时长；
  - 快完工前（默认提前 `2.5 分钟`）自动重连上线收菜，轻松实现一天三收且不心疼云游戏时长；倒计时按绝对时间戳持久化，重启或休眠恢复后依旧准确。
- 🛡️ **零仓库售卖 & 满仓安全保护**
  - 软件**不包含任何进入仓库和售卖物品的逻辑**；
  - 领取产物时实时监测瞬时「仓库空间不足」提示，遇到爆仓只会自动跳过满仓工作台并继续其余部门，同时支持本地告警与飞书 / 钉钉 / 通用 Webhook 推送提醒手动清仓。
- 🖥️ **Windows 11 Fluent 桌面控制台**
  - 基于 `PySide6-Fluent-Widgets` 构建，提供总览仪表盘、4 制造台实时倒计时、4 档实时画面预览（最高 `每 1/3 秒` 进程内毫秒级抓帧，零写盘）、实时收益榜、可视化队列编辑器、面向普通用户的可读中文日志与系统托盘驻留。
  - 收益榜支持为技术中心、工作台、制药台、防具台分别选择「全部等级 / Lv.1 / Lv.2 / Lv.3」；修改后自动重新拉取行情，并按对应制造台等级计算制作耗时与每小时利润。
- 🧭 **新手引导 · 秒级增量热更 · 一键脱敏反馈**
  - 首次启动自带 6 步聚光灯新手引导（设置页可随时重看）；
  - 内置自动更新，便携版优先下载约 **500 KB** 增量热更包原地热替换并保留全部配置与云游戏登录态，强制 SHA-256 校验，自动适配本机代理与国内加速镜像；
  - 内置一键问题反馈，上传或导出前自动抹除游戏 `CNUID` 水印、Windows 用户名、本机路径、Webhook/Token 密钥与聊天文本，绝不打包登录态缓存。

---

## 🚀 食用指南（快速开始）

### 方式一：直接使用发布版（推荐普通用户）

无需安装 Python，无需配置任何环境，解压即用：

1. 前往 [GitHub Releases](https://github.com/quensol/MaaDeltaForce/releases/latest) 下载最新版本：
   - **便携版（推荐）**：`DeltaForceMaa-vX.Y.Z-win64-portable.zip`，解压到任意无中文/权限限制目录后双击 **`DeltaForceMaa.exe`**；
   - **安装版**：`DeltaForceMaa-Setup-vX.Y.Z.exe`，按向导安装即可。
2. 启动后会先弹出「**制造台等级自动识别与物品选择**」窗口：进入游戏并到达特勤处主页面后，Pipeline 会通过 OCR 自动识别技术中心 / 工作台 / 制药台 / 防具台的当前等级（Lv.1 / Lv.2 / Lv.3），写入 `config/bench_levels.json`，窗口会定时刷新识别结果；物品下拉框只显示识别等级已解锁的配方，保存后会写入 `user_config.yaml` 并把规划模式切换为静态队列（如果队列旧物品高于当前等级，运行时会自动改用该等级可用候选）。首次尚未识别时可以先点「稍后再说」运行一次，进入特勤处后会自动更新；后续可在总览页顶部的「制造配置」按钮重新打开。配置完成后，首次使用还会弹出 6 步新手引导，按提示点击「启动云游戏外壳」，在弹出的 720p 腾讯 START 云游戏窗口中登录你的游戏账号（登录态会自动保存在本地）。
3. 回到控制台点击「**启动无人值守循环**」或「**单次收菜并制造**」即可全自动运行。
4. 多账号：左侧导航新增「**账号**」页面。点击「添加账号」输入备注名后，会弹出独立登录外壳供该账号扫码；登录成功后每个账号保存独立的 `session.b64` 与识别等级。每个账号点「**配置**」可独立选择规划模式：
   - **联机最高时薪**：按该账号自动识别的四个制造台等级分别折算耗时与每小时利润，拉取该账号自己的最优方案（不同等级账号得到不同方案）；
   - **独立静态制造队列**：为该账号单独配置各部门的物品顺序与数量（-1 表示无限循环）。
   
   可对单个账号点击「收菜」；点击「**全部收菜（自动监测）**」或总览页「**全部账号自动收菜**」时，会先按系统真实时间与每个账号上次记录的制造台剩余时间/重试时间判断：已到期的账号立即按顺序执行，仍在制造或未到重试时间的账号直接跳过、不打开云游戏，自动监测模式下保留在队列中按各自到期时间等待；随后继续自动监测直到点击「停止」。总览页「全部账号单次收菜」只执行当前到期的账号。账号行单个「收菜」是手动强制运行，不受跳过筛选影响。每个账号收菜时都会重新自动识别四个制造台等级。若游戏内出现「登录态失效」弹窗或关闭云游戏导致 CDP 连接断开，当前任务会立即终止；登录失效的账号会从自动监测列表移除，不会继续循环重试，重新扫码登录后再手动启动即可。总览页的「特勤处制造台状态」区域新增账号选择框：默认自动显示预计收菜时间最近的账号，也可以手动切换查看任意账号的四个制造台状态；卡片每秒刷新倒计时，分别显示制造中、待领取、空闲中、仓库满或待扫描状态。多账号模式下总览顶部的「规划模式」改为只读展示当前所选账号的模式（与账号页配置一致）；没有账号时才由该下拉框控制旧的单账号全局模式。总览「当前账号」右侧新增每个账号独立的「**省钱模式**」勾选框，默认开启：制药台和技术中心单独完工不会触发进入；工作台和防具台其中一个完工、另一个距离完成不超过 1 小时时，会等待两者完成后再合并进入，自动监测和手动点击「全部收菜」都遵守对应账号的开关；关闭后该账号恢复任一制造台完成即触发进入。切换首页账号时勾选框会显示该账号自己的设置。
    - 在账号「配置」里可填写「**行动等级（烽火地带）**」。每天 17:00 后，软件会为行动等级 ≥24 的已启用账号添加一次「待兑换子弹」状态；账号下次运行时，会从 moligod 交易行 API 拉取 13% 手续费口径下预计净利润超过 10,000 哈夫币的战术部门子弹，并自动前往「部门 → 军需处 → 战术部门 → 子弹」兑换。若一键补齐材料的实时价格过高、净利润不足 10,000 或卡片显示「行动等级24级解锁」，会自动跳过该目标并把状态标记为已执行。行动等级未填写的账号不会触发。

### 方式二：GitHub Actions 云端运行（无需常开电脑）

仓库已内置 GitHub-hosted Windows runner 工作流 [`.github/workflows/cloud-run.yml`](.github/workflows/cloud-run.yml)：通过 Actions 定时触发，自动启动 WebView2 云游戏外壳、注入已登录会话、执行一次「收菜并制造」、退出云游戏，并把脱敏报告上传为 artifact。无需在本地常开 GUI。

1. 本机执行 `python -X utf8 cloud\session_cli.py login` 扫码登录，生成 `cloud-session.b64`；
2. 把整行内容保存为仓库 Secret **`DF_SESSION_B64`**；
3. 在 Actions 页面手动运行工作流（先选 `probe` 验证登录，再选 `run`），之后按 cron 自动调度。

完整配置、缓存机制、登录过期处理与自建 runner 说明见 **[README-CLOUD.md](./README-CLOUD.md)**。

### 💡 运行环境要求

- **操作系统**：Windows 10 / Windows 11（64 位）
- **运行组件**：系统自带 Microsoft Edge WebView2 Runtime（Win10/11 默认已安装）
- **账号要求**：拥有腾讯 START 云游戏《三角洲行动》国服登录资格

---

## ❓ 常见问题

<details>
<summary><strong>🤔 找不到怎么启动 / 可以直接 git clone 跑吗？</strong></summary>

普通用户请直接前往 [Releases](https://github.com/quensol/MaaDeltaForce/releases/latest) 下载打包好的便携版 `.zip` 或安装包 `.exe`，解压后双击 `DeltaForceMaa.exe` 即可；仅在需要参与开发或自行构建时再克隆源码仓库。

</details>

<details>
<summary><strong>🛡️ 软件会动我的仓库或者卖东西吗？</strong></summary>

**不会。** 本项目只操作特勤处制造页面，代码中不包含任何进入仓库、整理或售卖物品的逻辑。若仓库已满，程序会自动识别提示、跳过满仓的工作台并发送提醒，由你本人上线手动清仓。

</details>

<details>
<summary><strong>⏱️ 为什么制造完后云游戏自己退出了？</strong></summary>

这是「无人值守循环」的**省时长保护机制**。当 4 个工作台都在制造中且距离最早完工超过 10 分钟时，软件会自动通过 `Shift+Tab` 安全退出云游戏释放时长，并在快完工前提前 2.5 分钟自动重连上线收菜。触发阈值和提前量均可在设置页按需调整。

</details>

<details>
<summary><strong>🐛 遇到卡住、识别不准或 Bug 怎么反馈？</strong></summary>

请直接点击软件侧边栏底部的「**反馈**」（或日志页右上角的「**反馈问题**」），简述现象后点击提交即可：
- 支持直传云端反馈服务（国内直连，无需注册 GitHub 账号）；
- 也可选择本地导出脱敏诊断 `.zip` 后附在 [GitHub Issues](https://github.com/quensol/MaaDeltaForce/issues) 中；
- 提交前会自动对截图 `CNUID` 水印、本机路径、用户名与 Webhook 密钥进行脱敏处理。

</details>

---

## ⚠️ 免责声明与风险提示

> [!Note]
> 本软件为第三方自动化工具，仅通过视觉识别与窗口消息模拟常规点击交互，用于简化《三角洲行动》特勤处的重复性收菜与制造操作。本软件**不会**读取或修改游戏内存、文件与网络封包，亦不包含任何局内战斗辅助功能。
>
> 本项目遵循 [MIT License](./LICENSE) 完全开源、免费，仅供个人学习与技术交流使用，请勿用于任何商业或营利性用途。

> [!Caution]
> 使用任何第三方自动化脚本工具均可能触发游戏运营商用户协议中的相关限制条款。**请在充分了解潜在风险的前提下自行决定是否使用，因使用本软件所产生的任何账号异常、收益损失或其他后果均由使用者自行承担，与本项目及开发者无关。**

---

## 💻 开发者指南

如果你想从源码运行、二次开发或自行构建 Windows 便携包，可以展开下方说明：

<details>
<summary><strong>展开：源码运行、打包构建与目录结构</strong></summary>

### 1. 源码开发环境运行

需要 Python 3.11（推荐使用 [uv](https://github.com/astral-sh/uv) 管理虚拟环境）：

```powershell
# 创建 Python 3.11 虚拟环境并安装依赖
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

# 启动桌面 GUI
.\.venv\Scripts\python.exe gui_app.py
# 或直接双击根目录 start_gui.bat
```

### 2. 一键构建 Windows 免依赖便携包 & 增量热更包

需要已安装 `uv` 与 MinGW-w64（`gcc` / `windres`）：

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_release.py --version 1.0.2
```

产物输出至 `release\` 目录，包含完整便携包 `DeltaForceMaa-vX.Y.Z-win64-portable.zip` 与轻量增量热更包 `DeltaForceMaa-vX.Y.Z-app-update.zip`。如需构建标准安装包，可使用 Inno Setup 6 编译 [DeltaForceMaa.iss](tools/installer/DeltaForceMaa.iss)。

### 3. 项目目录结构

```text
├── gui_app.py                  # Windows 11 Fluent GUI 主入口
├── maa_runner.py               # MaaFramework 命令行任务运行器
├── launch_cloud_shell.py       # WebView2 云游戏外壳启动器（支持 prod/dev 隔离）
├── capture_screen.py           # 后台截图与 PP-OCRv6 坐标诊断工具
├── cdp_controller.py           # CDP 远程调试控制器（dev 环境使用）
├── fetch_crafting_profits.py   # moligod.com 特勤处实时行情拉取模块
├── interface.json              # MaaFramework ProjectInterface V2 清单
├── config.yaml                 # 特勤处物品词典、基础坐标与匹配阈值
├── user_config.yaml            # 静态制造队列、保活/退游与满仓通知配置
├── CHANGELOG.md                # 语义化版本更新日志（自动联动 Release Notes）
├── agent/                      # MaaFramework CustomAction、自动更新与脱敏反馈模块
├── gui/                        # PySide6-Fluent-Widgets 桌面界面、新手引导与弹窗
├── resource/                   # Pipeline JSON、PP-OCRv6 模型、模板与品牌图标
├── cloud-shell/                # WebView2 云游戏外壳程序与注入脚本
├── cloudflare/                 # Cloudflare Worker + R2 脱敏反馈服务端
├── config/                     # MaaFramework 全局选项与排除清单
├── scripts/                    # 开发调试用辅助脚本
└── tools/                      # 便携包构建、Release Notes 生成与 Inno Setup 脚本
```

</details>

---

## ❤️ 致谢

### 开源项目与数据源

- [**MaaFramework**](https://github.com/MaaXYZ/MaaFramework) — 基于图像识别的跨平台自动化黑盒测试框架
- [**DeltaForceSS**](https://github.com/yi-zelin/DeltaForceSS) — 让我萌生了做一个更方便的特勤处自动化项目的念头，基础物品清单设计也深受启发（本项目已基于 MaaFramework 独立重写全部代码）
- [**MaaEnd**](https://github.com/MaaEnd/MaaEnd) — 使用云游戏进行后台自动化的思路来源于此
- [**PySide6-Fluent-Widgets**](https://github.com/zhiyiYo/PySide6-Fluent-Widgets) — 精美的 Windows 11 Fluent Design Qt 组件库
- [**PaddleOCR**](https://github.com/PaddlePaddle/PaddleOCR) — 高精度 PP-OCRv6 文字识别模型
- [**moligod.com**](https://moligod.com/) — 提供《三角洲行动》特勤处制造实时行情快照数据

### 贡献者

感谢所有参与开发、测试与反馈问题的朋友们！

[![Contributors](https://contrib.rocks/image?repo=quensol/MaaDeltaForce)](https://github.com/quensol/MaaDeltaForce/graphs/contributors)

---

## 🧾 开源协议

本项目基于 [MIT License](./LICENSE) 开源。

---

## ⭐ Star History

如果 MaaDeltaForce 帮你彻底告别了定闹钟收菜的折磨，不妨点个右上角的 **Star** 支持一下！⭐

<a href="https://www.star-history.com/?repos=quensol%2FMaaDeltaForce&type=date&legend=top-left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=quensol/MaaDeltaForce&type=date&theme=dark&legend=top-left" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=quensol/MaaDeltaForce&type=date&legend=top-left" />
    <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=quensol/MaaDeltaForce&type=date&legend=top-left" />
  </picture>
</a>
