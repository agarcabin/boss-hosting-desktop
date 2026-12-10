# Plan: 招呼托管系统独立桌面端（`agarcabin/boss-hosting-desktop`）
_Locked via Act 1 grill — by 招聘小管家 + Ivan (2026-12-10)_

## Goal

将现有的「招呼托管系统（`boss-hosting v0.0.1`）」彻底脱离 Codex 与内置浏览器依赖，重构为一个面向团队 HR「双击即用」的独立 Windows x64 桌面应用（公开仓库 `agarcabin/boss-hosting-desktop`，本地目录 `C:\Users\Ivan\Documents\ChatGPT\招呼托管桌面端`）。应用采用 **Tauri 2（Rust Win32 宿主 + WebView2 现代前端）+ 复用现有 Python 托管内核 Sidecar** 架构，以 **BOSS 直聘官方桌面 Electron 客户端**（`C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe`）为唯一目标宿主，通过零侵入的 **Win32 外部伴生双态磁吸侧边栏** 提供选岗、设置、映射、实时监控与报表控制；操作层坚持 **Win32 UIA3 COM（`LegacyIAccessiblePattern` 优先 + `InvokePattern` 兜底）+ Win32 窗口/截图/本地 OCR**，脱离 Codex 后的 AI 复盘改为直连 OpenAI 兼容 API，云端回复继续对接岗位知识库 RAG，公开仓库与安装包保持 **100% 零明文凭据**。

---

## Key Decisions & Tradeoffs (Locked in Act 1)

| # | 决策维度 | 锁定方案 | 取舍与理由 |
| :--- | :--- | :--- | :--- |
| 1 | **产品形态边界** | 独立 EXE 为唯一主产品，停止维护 Codex Skill / MCP 入口 | 彻底移除 MCP、Codex 停止按钮、聊天上下文交接与双入口维护包袱；旧 `boss-hosting-skill v0.0.1` 仅作归档。 |
| 2 | **目标宿主边界** | 单一宿主：仅支持 BOSS 官方 Electron 客户端（`boss-zhipin.exe`） | 不维护浏览器备选适配器，架构最精简；把 **Gate 0 实机只读 UIA3 探针** 设为开工前硬门禁，若探针发现硬阻断则先停下升级决策。 |
| 3 | **技术栈选型** | Tauri 2（Rust + WebView2 + React/TypeScript）+ 复用 Python 托管内核 Sidecar | 零重写继承 287 项单测打磨好的排班/UIA3/账本/OCR/回复引擎；Rust `windows-rs` 做 Win32 磁吸/托盘/Job Object 轻稳且抗杀软误报；1–2 周可出可用 MVP。 |
| 4 | **侧边栏「嫁接」形态** | Win32 外部伴生双态磁吸：默认极细贴边状态条 + 悬停/点击滑出 360px 抽屉 + 一键固定并排（Pin） | **严禁**修改 `app.asar`/DLL 注入（防触发 `bzlmanifest` 校验与自动更新覆盖）、**严禁**跨进程 `SetParent`（防消息队列互锁死）；控制按钮默认 `NOACTIVATE`，仅输入框编辑态临时激活。 |
| 5 | **AI 与配置体系** | MVP 纯本机配置：直连 OpenAI 兼容复盘 API（默认适配 DeepSeek）+ 云端 RAG 地址/Key（统一 Windows DPAPI 加密），岗位直读桌面 `自动招呼/02 招呼配置` | 零服务端改造成本，尽快上线；通过抽象 `ConfigProvider` 接口为 Phase 3 对接「招呼配置中心（`new.jiebo.vip/console`）」留好扩展位。 |
| 6 | **仓库与凭据口径** | 新建公开仓库 `agarcabin/boss-hosting-desktop`，公开源码与安装包 **彻底零明文凭据** | 摆脱 `-skill` 历史命名；彻底取消公开包内打包明文 `cloud-client.json`，首次启动在侧边栏引导粘贴或导入本地配置文件并写入 DPAPI。 |

---

## User Review Required

> [!IMPORTANT]
> **Gate 0 硬门禁（写任何 Phase 1 业务代码之前必须先通过）**：当前本机 `boss-zhipin.exe`（v1.7.5.1078）处于系统托盘隐藏态（可见窗口数为 0）。进入实施前，需要你手动点开 BOSS 官方客户端窗口（停留在推荐牛人页、打开过一次电子简历及消息页），配合我们运行只读 UIA3 + 截图探针脚本，实测确认 Chromium 无障碍树、`DocumentUrl`/控件层级、`LegacyIAccessiblePattern` 默认动作及 Electron GPU 窗口后台截图无黑屏。

> [!WARNING]
> **本机编译工具链前提**：刚才实测本机已预装 `WebView2 Runtime` 和 `node v24.16.0`，但尚未安装 `rustc/cargo` 与 VS C++ Build Tools。正式进入 Phase 1 编译 Tauri 2 宿主前，需在本机安装 Rust + VS Build Tools（或同步配置 GitHub Actions `windows-latest` 云端自动编译产物）。

---

## System Architecture & Process Topology

```mermaid
flowchart TB
    subgraph BossApp["BOSS 直聘官方桌面端 (只读/零侵入)"]
        BossWin["boss-zhipin.exe 主窗口<br/>(Electron / Chromium)"]
        BossDaemon["boss-zhipin-daemon.exe<br/>(托盘常驻守护)"]
    end

    subgraph TauriHost["boss-hosting-desktop.exe (Tauri 2 / Rust)"]
        SingleInst["单实例互斥锁 + 跨版本冲突检测"]
        JobObj["Windows Job Object<br/>(KILL_ON_JOB_CLOSE 监管子进程)"]
        DockMgr["Win32 伴生停靠状态机<br/>(SetWinEventHook + DWM Frame + Per-Monitor V2 DPI)"]
        WebUI["WebView2 侧边栏 UI (React + TS)<br/>托管主控 / 回复映射 / 岗位规则 / 设置诊断"]
        Updater["Ed25519 验签自更新器 + 系统托盘"]
    end

    subgraph PySidecar["Python 托管内核 Sidecar (便携只读运行时)"]
        RpcSrv["本地安全 IPC Server<br/>(Named Pipe + 当前用户 DACL + 会话随机 Token)"]
        Sched["统一排班器<br/>(combined_run + workflow_runner)"]
        BossAdp["BossElectronAdapter<br/>(窗口发现/托盘唤起/Selector 契约)"]
        UIA3["UIA3 COM 引擎<br/>(LegacyIAccessible 10018 优先 -> Invoke 10000)"]
        Vision["非激活截图 (DXGI/PrintWindow) + 本地 OCR + 焦点保护"]
        LLM["LLMClient (OpenAI 兼容复盘) + CloudRAGClient"]
        Store["SQLite 账本/回复队列 + DPAPI 加密凭据 + 桌面岗位 MD"]
    end

    DockMgr -.->|"SetWinEventHook 只读跟踪位置/显隐/焦点"| BossWin
    JobObj -->|"托管生命周期，主进程退即回收"| PySidecar
    WebUI <-->|"Tauri Invoke / Event"| DockMgr
    TauriHost <-->|"Named Pipe JSON-RPC + Event Stream"| RpcSrv
    RpcSrv <--> Sched
    Sched --> BossAdp --> UIA3
    UIA3 -->|"无焦点语义动作"| BossWin
    Sched --> Vision -.->|"可见区只读采集"| BossWin
    Sched --> LLM
    Sched --> Store
```

---

## Detailed Design & Proposed Changes

### 0. Gate 0 — BOSS 官方 Electron 客户端实机只读探针（开工前硬门禁）

在创建新仓库并编写任何业务代码之前，编写只读探针脚本 `tools/gate0_probe_boss_electron.py`（零点击、零输入、零修改），在 BOSS 官方客户端可见时执行 5 项实测：

1. **进程与窗口识别**：枚举 `boss-zhipin.exe` 全部顶层窗口的 `HWND`、`ClassName`、`WindowText`、DWM 边界与 DPI；验证客户端缩在托盘时再次执行 `boss-zhipin.exe` 是否能通过 Electron 单实例协议无损拉起主窗口。
2. **Chromium 无障碍树激活**：测试首次 `ElementFromHandle` 后 `Document` 节点数量与懒加载延迟（记录冷启动首次出现 `Document` 耗时，确认是否需要 200–1500ms 重试退避）。
3. **关键页面 UIA3 契约采样**（依次在推荐牛人页、电子简历浮层、同事记录页、消息列表与聊天编辑区采样，不输出任何候选人 PII）：
   - 记录实际 `DocumentUrl`（是 `https://www.zhipin.com/...` 还是 Electron 内部协议/本地路由）；
   - 验证推荐卡片、打招呼按钮、关闭简历/下一位按钮、登录弹窗、消息会话项与发送按钮是否暴露 `LegacyIAccessiblePattern (10018)` 的 `CurrentDefaultAction` 及 `InvokePattern (10000)` / `TextPattern (10014)`；
   - 验证 Electron 内登录弹窗是否为同进程独立 `Window` 节点。
4. **Electron GPU 窗口后台截图验证**：分别测试 `PrintWindow(PW_RENDERFULLCONTENT)`、`BitBlt` 与 DXGI/WGC 局部截屏在 Electron 硬件加速窗口上是否出现黑屏，确定电子简历 OCR 的默认采集后端。
5. **门禁决策规则**：
   - 若核心交互（选卡、开简历、打招呼、下一位、消息读取与发送）全部可通过 UIA3 定位且截图非黑屏 → 输出 `docs/GATE0-ELECTRON-SELECTORS.md` 进入 Phase 1；
   - 若发现某核心控件在 Electron 中完全不可见或 `PrintWindow` 持续黑屏 → 立即暂停并向主人汇报实测证据，重新评估适配方案。

---

### 1. 新仓库初始化与目录结构（`agarcabin/boss-hosting-desktop`）

新建本地目录 `C:\Users\Ivan\Documents\ChatGPT\招呼托管桌面端`（`git init -b main`，后续发布至公开仓库 `agarcabin/boss-hosting-desktop`）：

- **[NEW] `apps/desktop/`**：Tauri 2 桌面应用（`src-tauri/` Rust 宿主 + `src/` React + TypeScript + Tailwind/CSS 侧边栏前端）。
- **[NEW] `engine/`**：从 `agarcabin/boss-hosting-skill` `v0.0.1` 纯净导入的 Python 核心模块，并做去 Codex 化精简。
- **[DELETE from imported engine]**：移除所有 Codex 专属文件——`SKILL.md`、`agents/openai.yaml`、`scripts/mcp_config.py`、`scripts/recruiting_mcp.py`、`scripts/bind-codex-stop.ps1`、`scripts/codex-stop.ps1`、`scripts/codex-recovery-probe.ps1`、`scripts/bootstrap.ps1`（Codex Skill 安装脚本）、`references/github-updates.md` 中 Skill 专属说明。
- **[NEW] `docs/GATE0-ELECTRON-SELECTORS.md`**、**`docs/ARCHITECTURE.md`**、**`docs/SECURITY.md`**。
- **[NEW] `.github/workflows/ci-release.yml`**：Windows CI（Python 单测 + Rust `cargo test` + 前端构建 + Tauri NSIS/便携包打包 + 防泄密门禁扫描）。

---

### 2. Win32 伴生侧边栏与宿主层（`apps/desktop/src-tauri/`）

#### [NEW] `src-tauri/src/dock_manager.rs` — Win32 伴生磁吸状态机
- **DPI 感知**：应用清单强制开启 `PerMonitorV2`；所有窗口几何换算严格使用物理像素（`DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS)` + `MonitorFromWindow` + `GetMonitorInfoW` 工作区 `rcWork`），杜绝跨屏缩放错位与 Win11 隐形阴影缝隙。
- **事件驱动跟踪（低 CPU）**：对已绑定的 BOSS 主窗口 PID/TID 注册 `SetWinEventHook`（`WINEVENT_OUTOFCONTEXT`），监听位置移动/缩放、显示/隐藏、最小化/恢复、前景切换与销毁；辅以 1Hz 低频健康巡检兜底进程重启与托盘隐藏。
- **四态状态机**：
  1. `DetachedHidden`：BOSS 未运行、最小化或藏入托盘 → 自动隐藏侧边栏，系统托盘显示「BOSS 待唤起」，点击托盘可一键拉起 BOSS 或打开独立设置窗。
  2. `DockedStrip`（默认运行态）：宽 `10px`（逻辑像素）极细状态条，贴合 BOSS 右外沿（若右外沿超出当前显示器 `rcWork.right` 则自动切至 BOSS 右内沿），实时显示红/黄/绿健康灯与回复静默进度条；窗口属性 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`，Z-order 仅紧跟 BOSS 之上（用 `SetWindowPos(sidebar, boss_prev_hwnd, ..., SWP_NOACTIVATE)` 或仅在 BOSS 为前台时置前，**绝不**全局 `TOPMOST` 盖住用户的微信/Excel）。
  3. `DockedDrawer`（悬停/点击展开态）：展开至 `360px` 宽（自动检测屏幕右边界，贴右屏边时向左展开覆盖 BOSS 右侧边缘），采用 `150ms` 悬停防抖与离开延迟避免误触闪烁；监控与暂停/继续/终止按钮保持 `NOACTIVATE`，仅当用户点击表单输入框时通过 Rust 命令临时切为可激活态，输入框失焦或抽屉收起后立即恢复 `NOACTIVATE`。
  4. `PinnedSplit`（用户手动开启固定并排态）：记录 BOSS 原始 `RECT` 和最大化状态；若 BOSS 当前最大化则先 `ShowWindow(SW_RESTORE)`，将 BOSS 调整至 `[rcWork.left, rcWork.top, rcWork.right - 360px, rcWork.bottom]`，侧边栏无缝并排在右侧 `360px`；取消 Pin 或应用退出时自动恢复 BOSS 原始窗口位置与状态。
- **副屏与虚拟副屏协同**：复用现有 `virtual_display.py`（Parsec VDD），点击「切副屏」将 BOSS 主窗口移至副屏/虚拟副屏并铺满，同时在主屏边缘保留可控状态条（方便随时暂停、看进度或一键召回主屏）。

#### [NEW] `src-tauri/src/sidecar.rs` — 受管子进程与安全 IPC
- 启动便携 Python Sidecar 时绑定到 **Windows Job Object（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）**，确保主 EXE 正常退出或异常崩溃时操作系统自动回收 Python 子进程及所有辅助子进程，彻底杜绝僵尸进程。
- **IPC 通道与鉴权**：Rust 生成 32 字节密码学随机 Token 与唯一 Named Pipe 名称 `\\.\pipe\BossHostingDesktop_<pid>_<nonce>`（创建 Pipe 时设置仅允许当前登录用户 SID 访问的 DACL，Token 通过子进程标准输入 `stdin` 一次性传入而非命令行参数，防止被同机其他进程通过命令行读取）。
- 通信协议：基于 Named Pipe 的换行分隔 JSON-RPC 2.0（请求/响应）+ 异步事件推送（`run.state_changed`、`reply.queue_updated`、`health.warning`、`log.append`），掉线支持有限次（最多 3 次指数退避）自动重启并在侧边栏标红提示。

#### [NEW] `src-tauri/src/single_instance.rs` & `tray.rs`
- 单实例锁 `Local\BossHostingDesktop_SingleInstance`；启动及开始托管前检查旧版互斥锁 `Local\Recruiting_*`、`Local\BossHosting_*`，发现旧 Skill 正在运行时弹窗警告阻止并发操作同一 BOSS 窗口。
- 系统托盘提供：打开侧边栏 / 唤起 BOSS 客户端 / 暂停托管 / 打开记录目录 / 检查更新 / 安全退出（先有序停止运行器并刷盘日报再退）。

---

### 3. 前端侧边栏 UI（`apps/desktop/src/`）

采用 React + TypeScript + 轻量设计系统，聚焦 4 个核心视图 + 1 个首次引导浮层：

1. **托管（主控台）**：BOSS 客户端连接状态卡片（未启动 / 托盘隐藏 / 已绑定 + 一键唤起/自检按钮）、岗位下拉选择（直读桌面 `自动招呼/02 招呼配置`）、目标人数、一键「开始托管 / 暂停 / 终止 / 切副屏 / 固定并排（Pin）」、今日统计（已判断/已查看/已招呼/已回复/转人工）与实时阶段流。
2. **回复（映射与监听）**：当日 BOSS 岗位映射表（直接在侧边栏内嵌渲染，不再弹独立丑 Tk 窗！）、回复白名单勾选、待回复队列与 30 秒静默倒计时、需人工介入卡片、一键打开沟通报告。
3. **岗位与规则**：展示桌面 `02 招呼配置` 下的公司/岗位树，支持预览和快速编辑岗位 MD 关键开关（单句/三句、AI 复盘开关、同事天数、休息间隔），提供一键打开桌面文件夹。
4. **设置与诊断**：
   - **AI 复盘模型**：Base URL（预设 DeepSeek 等模板）、Model、API Key（保存即走 DPAPI，界面仅显示脱敏前后缀 +「测试连通」按钮）；
   - **云端岗位知识库 RAG**：RAG 服务地址、API Key、账号标识（DPAPI 加密保存 + 支持「一键导入本地配置文件」并自动清理明文，提供连通测试）；
   - **安全与操控**：鼠标轨迹开关、输入避让开关、开机托盘自启、一键 UIA3 自检诊断、导出脱敏诊断包与 Ed25519 验签检查更新。

---

### 4. Python 托管内核去 Codex 化改造（`engine/`）

#### [NEW] `engine/adapters/boss_electron.py` — 单一宿主适配器
- 按 Gate 0 实测契约封装 `boss-zhipin.exe` 进程发现、托盘单实例唤起、主窗口验证、`Document` 节点检索（含 Chromium AXTree 懒加载重试）、推荐页/电子简历/同事页/消息页路由与登录弹窗识别。
- 彻底移除原 `resolve-recruiting-window.ps1` / `bind-boss-browser.ps1` 中一切关于 `Codex` 窗口标题、聊天工具栏、停止按钮的逻辑。

#### [MODIFY] `engine/uia3_engine.py` & `engine/combined_reply/backend/scripts/native_uia.py`
- 保持 **UIA3 COM（`IUIAutomation`）+ `LegacyIAccessiblePattern (10018)` 优先 + `InvokePattern (10000)` 兜底** 为唯一自动化底座，不回退旧 UIA2/oleacc。
- 将宿主窗口解析和 `DOC_URL_RE` / 控件定位委托给 `BossElectronAdapter`，并增加启动时只读 Selector 健康检查（若 BOSS 自动更新导致关键节点失配，立即 fail-closed 暂停并向侧边栏推送诊断告警，禁止盲点）。
- 按 Gate 0 实测结果接入稳定的 Electron 截图采集后端（优先无焦点局部采集，遇到遮挡/黑屏自动拦截记为 `review`）。

#### [NEW] `engine/llm_client.py` — 替换全部 5 处 Codex AI 交接
- 替换 `workflow_runner.py` 中的 `assessment`、`misjudgment_review`、`overall_review`、`summary`、`followups` 外部文件/MCP 交接，改为同步/异步调用本机配置的 OpenAI 兼容 Chat Completions 接口：
  - **严格脱敏输入**：继续执行 `subagent-evaluation.md` 的脱敏原则（剔除手机号/邮箱/身份证等敏感字段），并将简历正文严格包裹在数据围栏中防止 Prompt Injection；
  - **严格 JSON 输出门禁**：强制校验返回 JSON 结构、`overall_score`、`hard_requirements`、`decision` 与 `confidence` 阈值；格式错误最多自动纠错重试 1 次，超时/网络异常/格式仍异常时**一律保守降级为 `review`（不发送招呼）**，绝不阻塞崩溃或误放行；
  - **熔断保护**：连续 API 鉴权失败（401/403）或欠费（402）立即暂停运行并在侧边栏标红提示检查 API Key，避免无效空转。

#### [NEW] `engine/secrets_dpapi.py` & `engine/config_provider.py`
- 所有敏感配置（LLM API Key、RAG API Key、RAG URL、用户名）统一通过 Windows DPAPI（`CryptProtectData` / `CRYPTPROTECT_UI_FORBIDDEN`）加密存储于 `%LOCALAPPDATA%\BossHostingDesktop\secrets.dpapi`，权限收紧至当前用户。
- `ConfigProvider` 抽象：MVP 实现 `LocalDesktopConfigProvider`（直读 `Desktop\自动招呼\02 招呼配置` 及本机 DPAPI 设置，兼容 Windows 重定向桌面路径）；预留异步同步接口与版本校验钩子，Phase 3 可无缝接入 `JieboConsoleConfigProvider`（对接 `new.jiebo.vip/console`）。

#### [NEW] `engine/hosting_sidecar/server.py`
- 封装 `combined_run.py`、`workflow_runner.py`、`ledger.py` 与 `reply.py` 的控制接口为 Named Pipe JSON-RPC 服务，把原先写文件轮询的 `combined.json` / `commands/` 升级为结构化命令调用 + 实时事件流推送给 Tauri 侧边栏，同时保留 SQLite WAL 持久化以确保异常重启可精确断点续跑。

---

### 5. 状态目录、打包分发与安全门禁

- **独立状态根目录**：`%LOCALAPPDATA%\BossHostingDesktop\`（包含 `ledger.sqlite3`、`reply.sqlite3`、`secrets.dpapi`、`settings.json`、`logs/`、`updates/`），与原 `boss-recruiting`（`Codex\recruiting-greetings`）、`boss-hosting` Skill（`Codex\boss-hosting`）和 `boss-auto-reply`（`.codex\state\boss-auto-reply`）彻底物理隔离。
- **桌面业务目录共用**：继续使用 `Desktop\自动招呼\{01 招呼记录, 02 招呼配置, 03 回复记录, 04 回复配置}`，让 HR 无缝平滑切换。
- **打包与自更新**：
  - 安装形态：Tauri NSIS 安装包（`BossHostingDesktop-Setup-<ver>.exe`）+ 便携绿色 ZIP（含 Rust EXE + 固定 SHA-256 的便携 Python 运行时 + `engine/`），避免 PyInstaller 单文件自解压触发杀软高误报；
  - 更新校验：沿用独立 Ed25519 发布签名 + `.sha256` 校验，支持 GitHub Release 直连与可配置镜像兜底，且更新前检查运行器处于空闲/已停止状态。
- **公开仓库零凭据硬门禁**：CI 与本地发布脚本强制执行防泄密扫描——Git 仓库与所有 Release 产物 **0 命中** `cloud-client.json`、`rag_*`、`sk-*`、`new.jiebo.vip`、真实客户企业名、候选人 PII、服务器 IP、私钥与 `.dpapi`/`.sqlite3`。

---

## Phased Execution Roadmap

1. **Gate 0（0.5 天，硬前置）**：在主人打开 BOSS 官方客户端后，运行只读 `gate0_probe_boss_electron.py`，完成 UIA3 控件树、AXTree 延迟、截图黑屏与托盘唤起实测，产出 `docs/GATE0-ELECTRON-SELECTORS.md`。
2. **Phase 1 — 骨架与去 Codex 内核（3–4 天）**：初始化 `agarcabin/boss-hosting-desktop` 仓库；完成 `engine/` 去 Codex 精简、`BossElectronAdapter`、`llm_client.py`、`secrets_dpapi.py` 与 Named Pipe Sidecar；搭起 Tauri 2 Rust 宿主（Job Object + 单实例 + 托盘 + Win32 四态磁吸状态机），跑通「磁吸跟随 BOSS + 启停干跑」。
3. **Phase 2 — 完整侧边栏 UI 与端到端联调（4–5 天）**：完成 4 页签前端 UI（托管主控、内嵌岗位映射、岗位规则、DPAPI 设置与一键自检）、首次配置引导与错误熔断提示；在真实 BOSS 官方客户端完成受控全流程联调。
4. **Phase 3 — 打包、自更新与发布（2 天）**：配置 GitHub Actions Windows 构建 + Ed25519 签名 + 双向防泄密 CI 门禁，发布 `v0.1.0` 桌面端首个可用版本（`jiebo-console` 远端同步作为 Phase 3+ 独立迭代）。

---

## Risks & Open Mitigations

1. **Electron 硬件加速截图黑屏风险**：部分 Electron/Chromium GPU 合成窗口用传统 `BitBlt` 会截出全黑图 → Gate 0 强制对比 `PrintWindow(PW_RENDERFULLCONTENT)` 与 WGC/DXGI 捕获，并在 OCR 前做全黑/低熵帧断言拦截。
2. **BOSS 官方客户端自动更新导致 UIA 节点变动**：`app-update.yml` 默认开启自动更新 → 启动及每轮开始执行只读 Selector 契约体检，失配即 fail-closed 暂停并输出脱敏诊断摘要，便于快速出热更新补丁。
3. **Win32 伴生窗口 Z-order 闪烁或抢焦点**：双进程窗口同步容易在快速 Alt+Tab 时出现残影或抢输入法 → 严禁全局 `TOPMOST`，严格基于 `SetWinEventHook` 的前景/位置事件同步 `SWP_NOACTIVATE`，并编写自动化焦点/前景回归测试。
4. **未签名 EXE 触发 Windows SmartScreen / 杀软提示**：使用原生 Rust 编译 + 便携 Python 运行时替代 PyInstaller，降低启发式误报；团队内发版提供 SHA-256 校验与首次放行指引，后续视需要引入代码签名证书。

---

## Verification Plan

### Automated Tests
- **Python 内核全量离线单测**：迁移并更新原有 33 个测试模块 + 新增 `test_boss_electron_adapter.py`、`test_llm_client.py`、`test_secrets_dpapi.py`、`test_sidecar_rpc.py`、`test_privacy_gate.py`，隔离临时目录运行达到 **0 failure / 0 error**。
- **Rust 宿主单元测试**：`cargo test` 覆盖侧边栏四态几何计算（含多屏混合 DPI、屏幕边缘折返、最大化 Pin/Unpin 恢复）、Named Pipe 鉴权校验与 Job Object 进程清理测试。
- **前端检查**：`npm run typecheck && npm run build` 0 报错。
- **双向防泄密门禁**：扫描全部 Git 跟踪文件及打包后的安装包/ZIP，断言 0 凭据、0 客户名、0 内部域名、0 私有数据。

### Manual Verification
1. **Gate 0 实机探针验收**：在真实 BOSS 官方客户端（推荐页、电子简历、消息页、托盘隐藏态）确认所有探针项通过。
2. **侧边栏磁吸与焦点验收**：在单屏/多屏、不同 DPI（100%/125%/150%）、BOSS 拖动/缩放/最大化/最小化到托盘/切换其他软件（如微信、Excel）场景下，确认侧边栏无缝贴合、不遮挡其他软件、点击暂停/终止不抢 BOSS 焦点或打断中文输入法。
3. **无 Codex 干净环境验收**：在未安装 Codex 或隔离用户目录下安装 EXE，走完首次引导（填 DeepSeek API + 导入 RAG 配置）、当日岗位映射、受控打招呼 1 人、受控回复 1 条与终止导出日报全流程。

---

## Out of Scope

- 不修改 `boss-zhipin.exe` 或 `app.asar`，不注入 DLL/JS，不启用 CDP / DOM 抓取。
- 不兼容或继续维护 Codex Skill / MCP 入口。
- 不做 Edge/Chrome 浏览器备选宿主适配器。
- MVP 阶段不改造「招呼配置中心（`new.jiebo.vip/console`）」服务端，仅在桌面端预留 `ConfigProvider` 扩展口。
- 不支持 macOS / Linux（仅 Windows 10/11 x64）。
