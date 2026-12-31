# Boss Hosting Desktop (`agarcabin/boss-hosting-desktop`) — Agent 必读手册

本文件面向所有进入本仓库协作开发、调试、测试或发布的 AI Agent 与工程师。开始任何代码改动前，请务必先通读本手册与 [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md)。

---

## 1. 项目定位与整体架构

**招呼托管桌面端（Boss Hosting Desktop）** 是一款独立运行的 Windows x64 招聘托管桌面应用，直接伴生于 BOSS 直聘官方桌面客户端（Electron），对接线上**招聘一体化平台**（`/platform/api/v1/...`）。

核心三层架构：
1. **桌面宿主层（Tauri 2 + Rust，`apps/desktop/src-tauri/`）**
   - Win32 外部伴生双态磁吸侧边栏（外挂右侧 / 左侧 / 全屏内嵌固定 / 10px 超窄状态条）与独立居中登录窗；
   - 单实例互斥锁（`single_instance.rs`）与旧版进程冲突检测；
   - 通过当前用户 SID DACL 保护的 Windows Named Pipe（`\\.\pipe\BossHostingDesktop_<pid>_<nonce>`）+ Job Object（`KILL_ON_JOB_CLOSE`）托管 Python Sidecar，CSPRNG Bearer Token 仅通过 `stdin` 一次性传递，绝不写入命令行参数；
   - 原生告警通知与音频提示（`alerts.rs`）、系统托盘（`tray.rs`）、Ed25519 + SHA-256 及防回退校验（`updater.rs`）。
2. **前端交互层（React 19 + TypeScript + Vite，`apps/desktop/src/`）**
   - 极简扁平桌面视觉体系（遵循 UI/UX Pro Max 规范：高对比度、Lucide SVG 图标、键盘可访问性、`prefers-reduced-motion`）；
   - 四大主标签（托管 / 回复 / 岗位 / 设置）+ 独立居中登录窗 + 全局异常/人机验证横幅 + ErrorBoundary 与手动/自动错误上报弹窗；
   - 纯离线中文拼音全拼/首字母快速筛选（`SearchableSelect` + `lib/pinyin.ts`）。
3. **Python 托管内核 Sidecar（stdlib 优先，`engine/`）**
   - JSON-RPC 2.0 NDJSON 服务端（`engine/hosting_sidecar/server.py`）；
   - BOSS Electron 客户端 Win32 UIA3（`LegacyIAccessible` 优先）适配器（`engine/adapters/boss_electron.py`），支持岗位实时拉取、副屏切换往返验证、窗口召回；
   - Parsec VDD 虚拟副屏自动部署与检测（`engine/virtual_display.py`）；
   - 云端一体化平台客户端（`engine/platform_client.py`）：登录/注册/自动登录、企业岗位目录、今日岗位映射热切换、云端实时词库（个人草稿优先于团队正式版）、AI 网关与遥测上报，全凭据经 Windows DPAPI（`engine/secrets_dpapi.py`）加密存储；
   - 双通道自动更新引擎（`engine/updater.py`）：支持 `stable` / `beta` 双分支通道、防历史归档 `v0.1.0` 回退保护、SHA-256 校验与便携版安全替换重启脚本生成；
   - 严格脱敏错误报告模块（`engine/error_reporter.py`）：对接 `POST /api/v1/error-reports`，支持自动异常捕获、手动反馈与离线持久化重试队列。

---

## 2. 目录与核心文件速查表

| 路径 | 职责 |
| :--- | :--- |
| `apps/desktop/package.json` | 前端依赖、版本（本地正式候选为 `0.3.0 stable`）与脚本（`typecheck`/`test`/`build`） |
| `apps/desktop/src/App.tsx` | 主应用状态机、独立登录窗与侧栏切换、全局异常捕获、错误上报弹窗挂载 |
| `apps/desktop/src/components/PlatformAuthGate.tsx` | 独立居中登录/白名单注册窗、版本通道角标、3 项 DPAPI 启动选项 |
| `apps/desktop/src/components/HostingTab.tsx` | 一键自检（含 BOSS 岗位拉取、虚拟副屏验证与自动更新）、实时映射、启停托管 |
| `apps/desktop/src/components/BossJobMappingPanel.tsx` | BOSS 已发布在招岗位 ⇄ 云端统一企业/岗位实时映射与热切换 |
| `apps/desktop/src/components/SettingsTab.tsx` | 云端默认 RAG/AI 状态、操作安全开关、「检测 Beta 版本更新」开关、更新卡片与错误上报入口 |
| `apps/desktop/src/components/ErrorBoundary.tsx` | React 渲染崩溃兜底与自动脱敏上报 |
| `apps/desktop/src/components/ErrorReportModal.tsx` | 手动提交错误报告弹窗（类型/阶段/简述/说明） |
| `apps/desktop/src/components/AnomalyAlertBanner.tsx` | 置顶异常/人机验证冻结横幅（一键召回主屏、人工验证后复查恢复、一键上报） |
| `apps/desktop/src/lib/ipc.ts` | Tauri IPC / Sidecar RPC 封装与纯浏览器只读预览 Mock |
| `apps/desktop/src/types/ipc.ts` | 前后端共享 TypeScript 契约类型定义 |
| `apps/desktop/src-tauri/src/lib.rs` | Tauri 命令注册、宿主版本与发布通道信息（`HostInfo`）、安全退出 |
| `apps/desktop/src-tauri/src/sidecar.rs` | Named Pipe 安全通信、Job Object 进程守护、指数退避重启 |
| `apps/desktop/src-tauri/src/dock_manager.rs` | BOSS 窗口 Win32 伴生磁吸几何追踪与独立登录窗模式切换 |
| `apps/desktop/src-tauri/src/updater.rs` | Rust 侧 Ed25519 + SHA-256 验签及防 `v0.1.0` 回退 semver 校验 |
| `engine/version.json` | Python 内核版本、发布通道（`stable`/`beta`）与纪元标记（`epoch: 2`） |
| `engine/hosting_sidecar/server.py` | Sidecar JSON-RPC 2.0 路由、自检编排、自动更新与异常上报钩子 |
| `engine/platform_client.py` | 一体化平台 HTTP 客户端、DPAPI 会话存储与重试队列 |
| `engine/updater.py` | 双通道自动更新、防 `v0.1.0` 回退、SHA-256 校验、Zip-Slip 防护与便携版热替换脚本 |
| `engine/error_reporter.py` | 严格脱敏错误报告构造器、去重冷却与离线持久化重试队列 |
| `engine/adapters/boss_electron.py` | BOSS Electron Win32 UIA3 交互、岗位拉取与副屏切屏往返验证 |
| `engine/virtual_display.py` | Parsec VDD 虚拟副屏安装、激活与状态检测 |
| `engine/config_provider.py` | 非敏感设置落盘（`settings.json`）与 DPAPI 凭据隔离 |
| `engine/state_paths.py` | `%LOCALAPPDATA%\BossHostingDesktop` 运行态隔离路径统一入口 |
| `scripts/privacy_gate.py` | 零凭据、零 PII、零内网私密路径 CI 门禁扫描器 |
| `.github/workflows/ci-release.yml` | Windows CI 验证与 `main`(stable) / `beta` 双分支打包工作流 |
| `docs/PROJECT-STATUS.md` | **实时项目说明书**（结构、能力现状、待办、倒序变更记录） |

---

## 3. 强制红线（严禁触犯）

1. **零泄密红线**：
   - 任何密码、Bearer Token、API Key（`sk-` / `rag_` / `ghp_` / `gho_` / `github_pat_`）、SSH 密钥、非回环服务器 IP、私有管理路径、真实客户企业名、候选人手机号/身份证/邮箱/微信/简历正文，**绝对禁止**出现在仓库代码、测试夹具、文档、错误报告、日志或构建产物中。
   - 所有对外错误报告与诊断导出必须经过 `engine/error_reporter.py` / `engine/llm_client.py` 严格脱敏。
   - 合入前必须运行 `python scripts/privacy_gate.py --root .` 并确认 **0 findings**。
2. **绝不绕过人机验证（CAPTCHA）**：
   - 检测到滑块/图形验证码/安全验证/登录失效时，系统必须**立即冻结操作、召回或提示人工介入**，严禁编写任何自动点击、识别、等待绕过或欺骗反爬的代码。
   - 频控和限额须有可归因的 BOSS 弹窗或系统提示控件。后台结果须属于当前运行，手动暂停后丢弃旧结果，启动或恢复前重新读取当前提示。
3. **老板发版铁律与防回退红线（绝对红线，严禁触犯）**：
   - **日常更新与修复一律只基于并合入 `beta` 分支，每次发布 `beta` 版本号递增 `+1`**（如 `0.0.1-beta.1` → `0.0.1-beta.2` → ...），同步更新两套锁文件、前端版本、`apps/desktop/package.json`、`apps/desktop/src-tauri/tauri.conf.json`、`apps/desktop/src-tauri/Cargo.toml`、`apps/desktop/src-tauri/app.manifest`（4 段纯数字）、`engine/version.json` 与 `engine/updater.py` `APP_VERSION`；
   - **绝对禁止擅自修改、合入或推送 `main` 主分支！** 只有老板明确手动下令发正式版时才允许动 `main` 分支；
   - `main` = 正式版稳定通道（`stable`），`beta` = 测试版通道（`beta`）；
   - 自动更新逻辑必须保持对历史预重置归档 `v0.1.0` 的防回退保护，绝不允许 `0.0.1+` 客户端误判旧 `v0.1.0` 为新版。
4. **文档同步硬性规定（Mandatory）**：
   - **每次代码改动合入 `main` 或 `beta` 之前，必须同步更新 [docs/PROJECT-STATUS.md](docs/PROJECT-STATUS.md)**（刷新模块/能力清单、待办状态，并在顶部追加倒序变更记录）。任何缺少 `PROJECT-STATUS.md` 同步更新的改动视为未完成。
5. **BOSS 业务回归**：岗位读到发布 ID 时按 ID 合并，云端旧标题映射须能唯一对应。回复（含强制当前会话）须核对同一会话身份及岗位映射。同事沟通恰好 168 小时仍跳过，全部记录齐全且严格超过 168 小时才按旧记录放行。会话切换须重新获取目标行，点击后核验右侧姓名、岗位和可用身份。招呼导航与自动回复持有同一把锁。检测到 BOSS 原生错误弹窗时须冻结并等待人工复查，唤醒前须检查主进程。使用匿名合成用例和本机只读验证。

---

## 4. 本地开发、测试与发布验证命令

在仓库根目录执行（Windows PowerShell）：

```powershell
# 1. Python 全量单元测试
$env:PYTHONPATH = "engine;."
python -m unittest discover -s tests -p "test_*.py" -v

# 2. 零凭据与隐私门禁扫描（必须 0 findings）
python scripts/privacy_gate.py --root .

# 3. 前端类型检查、单元测试与生产构建
Push-Location apps/desktop
npm run typecheck
npm test
npm run build
Pop-Location

# 4. Rust 宿主编译检查与单元测试
cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --all-targets
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml
```

### 正式版累计更新日志

- 每次发布正式版，更新日志必须覆盖上一次实际对外发布的正式版之后、截至本次正式版的全部改动。中间的本地测试版、Beta 版和候选版均纳入核对，不能用它们替代上次正式版作为起点。
- 发布前对照两次正式版的代码差异、项目变更记录和各中间版本的测试说明，逐项核对新增功能、优化、修复及默认行为变化。同一项多次调整按最终效果合并，剔除已撤回或未随本次交付的内容。
- 正式版更新日志和预览统一按「修复」「调整」「新增」的顺序分为三节，每条改动只列一次。修复写明解决的问题，调整说明已有功能的变化，新增介绍新功能。没有对应改动的分类写「无」。
- 将核对后的累计更新日志保存为正式包的 `更新说明.md`，同步到 GitHub Release、网页下载页和桌面端更新提示。发布后核对各处内容一致，记录本次与上次正式版号。仅在正式版成功发布后更新下次的起点。

### 发布分支铁律
- **日常迭代与 Bug 修复一律仅基于并合入 `beta` 分支**（触发 `boss-hosting-desktop-windows-x64-beta` 构建），且每次发版将 `beta` 预发布号 `+1`（`0.0.1-beta.1`、`0.0.1-beta.2` …）；
- **严禁触碰、修改或推送 `main` 分支**：仅在老板明确下达正式发版指令时，才将经验证的 `beta` 改动合入 `main` 分支（触发 `boss-hosting-desktop-windows-x64` 正式版构建）；
- 推送前务必使用 `git status` 与 `git log main..beta` 核实 `main` 分支完全未变动；
- 正式候选可在已有工作流的集成分支手动打包验证。核对运行提交、完整 Windows 制品和回归结果。只有推送 `v*` 版本标签才进入 GitHub Release 发布步骤，含预发布后缀的版本标记为 Pre-release。
