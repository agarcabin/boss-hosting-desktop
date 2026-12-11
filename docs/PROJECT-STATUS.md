# 招呼托管桌面端（Boss Hosting Desktop）项目实时说明书

> **维护规则**：依据根目录 [AGENTS.md](../AGENTS.md)，每次代码改动合入前**必须同步更新本文件**，确保架构目录、当前版本能力、待办与倒序变更记录始终与代码一致。

- **当前版本**：`v0.0.1`（纪元 `epoch: 2`，重新归零起步）
- **发布分支**：`main`（正式版通道 `stable`） / `beta`（测试版通道 `beta`）
- **更新日期**：`2026-12-11`

---

## 一、文件夹与核心文件说明书

```text
boss-hosting-desktop/
├── AGENTS.md                           # Agent 进仓必读规范、命令速查与文档同步红线
├── README.md                           # 项目简介与文档入口
├── .github/
│   └── workflows/
│       └── ci-release.yml              # Windows CI 验证 + main(stable)/beta 双分支构建打包
├── apps/
│   └── desktop/                        # Tauri 2 + React 19 Windows 桌面应用
│       ├── package.json                # 前端依赖与脚本（v0.0.1）
│       ├── src/
│       │   ├── main.tsx                # React 入口（挂载 ErrorBoundary）
│       │   ├── App.tsx                 # 全局状态编排、独立登录窗/磁吸侧栏切换、全局错误拦截与上报弹窗
│       │   ├── components/
│       │   │   ├── PlatformAuthGate.tsx    # 独立居中登录/注册窗 + 版本通道角标 + DPAPI 启动偏好
│       │   │   ├── HostingTab.tsx          # 一键自检（含岗位拉取、副屏验证、自动更新）、托管启停与统计
│       │   │   ├── BossJobMappingPanel.tsx # BOSS 在招岗位 ⇄ 云端企业/岗位实时映射与热切换
│       │   │   ├── CloudJobSelectorCard.tsx# 云端企业/岗位快捷选择与实时词库状态
│       │   │   ├── SearchableSelect.tsx    # 离线支持汉字/全拼/拼音首字母搜索的下拉框
│       │   │   ├── ReplyTab.tsx            # 自动回复映射、静默队列与人工接管列表
│       │   │   ├── JobsTab.tsx             # 云端岗位词库同步、本地离线岗位开关配置
│       │   │   ├── SettingsTab.tsx         # 云端 RAG/AI 默认状态、Beta 更新开关、更新与错误上报面板
│       │   │   ├── AnomalyAlertBanner.tsx  # 置顶异常/人机验证冻结告警条（召回主屏/复查恢复/一键上报）
│       │   │   ├── ErrorBoundary.tsx       # React 渲染崩溃兜底与自动上报
│       │   │   ├── ErrorReportModal.tsx    # 手动提交错误报告弹窗
│       │   │   ├── EdgeStrip.tsx           # 10px 超窄贴边状态条
│       │   │   ├── FocusSafeField.tsx      # 输入焦点安全控件（防止磁吸侧栏误失焦折叠）
│       │   │   └── OnboardingBanner.tsx    # 未配置引导横幅
│       │   ├── lib/
│       │   │   ├── ipc.ts                  # Tauri invoke / Sidecar RPC 桥接 + 浏览器预览 Mock
│       │   │   ├── pinyin.ts               # 离线拼音全拼/首字母索引与匹配算法
│       │   │   └── pinyinData.ts           # 内置离线汉字拼音字典
│       │   ├── types/ipc.ts                # 前后端 IPC/RPC 完整 TypeScript 类型契约
│       │   └── styles/app.css              # 极简扁平桌面设计系统样式表
│       ├── tests/
│       │   └── pinyin.test.ts              # 拼音匹配与搜索过滤前端单元测试
│       └── src-tauri/                      # Rust 宿主进程
│           ├── Cargo.toml                  # Rust 依赖与版本（v0.0.1）
│           ├── tauri.conf.json             # Tauri 2 窗口/安全 CSP/NSIS 打包配置（v0.0.1）
│           ├── app.manifest                # Windows PerMonitorV2 DPI 与清单（0.0.1.0）
│           └── src/
│               ├── lib.rs                  # Tauri 命令导出、HostInfo（含版本/通道）、安全退出
│               ├── dock_manager.rs         # BOSS 窗口外部伴生磁吸与独立登录窗几何管理
│               ├── dock_geometry.rs        # 外挂左/右、全屏内嵌与 DPI 坐标计算
│               ├── sidecar.rs              # Named Pipe（当前用户 SID DACL）+ Job Object 守护 Python 内核
│               ├── single_instance.rs      # 单实例与旧版进程互斥冲突检测
│               ├── alerts.rs               # 关键异常桌面提醒与音频告警
│               ├── tray.rs                 # 系统托盘菜单与交互
│               └── updater.rs              # Rust 侧 Ed25519 + SHA-256 校验与防 v0.1.0 回退 semver 校验
├── engine/                             # Python 3.12 托管内核（stdlib 优先，适配便携版内置 runtime）
│   ├── version.json                    # 版本 0.0.1、通道 stable/beta、纪元 epoch=2
│   ├── hosting_sidecar/
│   │   ├── server.py                   # JSON-RPC 2.0 服务端、自检、更新、错误上报与业务调度
│   │   └── protocol.py                 # NDJSON 协议编解码与 Windows Named Pipe 安全封装
│   ├── platform_client.py              # 云端 /platform/ 客户端、DPAPI 会话存储与离线重试队列
│   ├── updater.py                      # 双通道自动更新、防 v0.1.0 回退、SHA-256 校验与便携版热替换脚本
│   ├── error_reporter.py               # 严格脱敏错误上报器与持久化离线重试队列
│   ├── adapters/boss_electron.py       # BOSS Electron Win32 UIA3 自动化、在招岗位拉取与副屏切屏验证
│   ├── virtual_display.py              # Parsec VDD 虚拟副屏自动安装、启用与检测
│   ├── electron_greeting_loop.py       # 推荐牛人自动筛选与打招呼主循环（支持映射热切换）
│   ├── anomaly_monitor.py              # 页面异常、人机验证、登录失效、黑屏监控与强制冻结
│   ├── llm_client.py                   # AI 复盘客户端、PII 脱敏、数据围栏与 401/402/403 熔断
│   ├── config_provider.py              # 非敏感配置（含 check_beta_updates）与 DPAPI 凭据隔离
│   ├── secrets_dpapi.py                # Windows DPAPI 加密存储与掩码工具
│   ├── state_paths.py                  # %LOCALAPPDATA%\BossHostingDesktop 隔离状态路径
│   ├── ledger.py                       # SQLite 运行台账与统计
│   └── combined_reply/                 # 自动回复、静默队列与 RAG 问答子模块
├── scripts/
│   └── privacy_gate.py                 # 零凭据/零 PII/零内网私密路径门禁扫描脚本
├── tests/                              # Python 离线单元测试集（45+ 测试文件）
└── docs/
    ├── PROJECT-STATUS.md               # 本文件（实时项目说明书）
    ├── PLAN.md                         # 初始总体架构与分阶段设计方案
    └── GATE0-ELECTRON-SELECTORS.md     # BOSS Electron UIA3 控件树探测基准
```

---

## 二、截至 v0.0.1 已完成能力与双分支发版现状

### 1. 版本与双分支发版体系
- **全端统一版本号 `0.0.1`**（`package.json`、`tauri.conf.json`、`Cargo.toml`、`app.manifest`、`engine/version.json`、Sidecar `APP_VERSION`、以及桌面端登录窗/侧栏头部/设置页明确显示 `v0.0.1 · stable` 或 `v0.0.1 · beta`）。
- **双分支策略**：
  - `main`：正式版稳定通道（`stable`），Windows CI 自动产出 `BossHostingDesktop-Setup-0.0.1-x64.exe`、`BossHostingDesktop-0.0.1-win64-portable.zip`、`.sha256` 校验文件及 `release-manifest.json`（含 `epoch: 2`）；
  - `beta`：测试版通道（`beta`），Windows CI 自动嵌入 `channel: "beta"` 并产出 `boss-hosting-desktop-windows-x64-beta` 测试包；
  - 带 `-beta`/`-rc` 的 `v*` 标签在 GitHub Releases 自动标记为 Pre-release。

### 2. 自动更新闭环与防历史 `v0.1.0` 回退保护
- **Beta 更新开关**：设置页新增「检测 Beta 版本更新」（`check_beta_updates`），默认不勾选（`false`），持久化保存在 `settings.json`。
- **一键自检自动检查与准备**：每次 `system.self_check` 自动调用云端 `/platform/api/v1/desktop/updates/latest?channel=<stable|beta>&current_version=0.0.1`（云端不可达时自动兜底查询 GitHub Releases API）。
- **关键防回退保护**：明确拦截历史预重置归档 `v0.1.0`（结合已知旧包 SHA-256、纪元截止时间 `2026-12-11T04:00:00Z` 与 `epoch >= 2` 校验），确保 `v0.0.1+` 绝不会误判旧 `v0.1.0` 为新版触发回退。
- **安全下载与热更新**：支持进度回传、强制 SHA-256 校验、Zip-Slip 路径穿越防护；便携版自动生成安全 PowerShell + CMD 外部替换重启脚本（等待运行中 `boss-hosting-desktop.exe` 退出解除文件锁，原子替换宿主与 `engine/` 且**完整保留 `runtime/` 内置 Python** 后自动重启）；安装版自动拉起校验后的 NSIS 升级包。

### 3. 错误报告上传闭环（对接 `POST /api/v1/error-reports`）
- **严格隐私脱敏**：`engine/error_reporter.py` 在入队和发送前剥离所有密码、Bearer Token、API Key（`sk-`/`rag_`/`ghp_`/`gho_`/`github_pat_`）、PEM 私钥、非回环 IP、手机号、身份证、邮箱、微信号、详细地址与简历全文。
- **全链路自动捕获 + 手动一键提交**：
  - 后端自动捕获：RPC 异常、Python 未捕获崩溃（`sys.excepthook` / `threading.excepthook`）、BOSS 岗位抓取异常、副屏安装/验证/切屏失败、人机验证冻结告警、自动更新失败；
  - 前端自动捕获与交互：`ErrorBoundary` 渲染崩溃兜底、`window.error` & `unhandledrejection` 拦截；侧栏顶栏、告警横幅、错误提示 Toast 与设置页均提供「提交错误报告」弹窗入口。
- **离线持久化重试队列**：离线或未登录时将已脱敏报告写入 `%LOCALAPPDATA%\BossHostingDesktop\error_reports_queue.json`，登录后、一键自检时或手动点击「补传离线报告」自动补传。

### 4. 已验证核心业务能力（前期迭代）
- **独立居中登录窗 + 3 项默认勾选 DPAPI 启动偏好**（记住密码、自动登录、登录时打开 BOSS）+ 游客只读门禁；
- **云端一体化平台直连**：默认接入线上 `/platform` 接口，自动匹配云端 DeepSeek 与云端 RAG 知识库，拉取企业/岗位目录与实时词库（个人草稿优先于团队正式版）；
- **BOSS 在招岗位实时映射与拼音搜索**：自动扫描 BOSS「职位管理」在招岗位，支持离线全拼/首字母搜索匹配云端岗位，并支持托管运行中热切换；
- **虚拟副屏（Parsec VDD）自检与切换往返验证**：自检真实验证 BOSS 窗口切入副屏并切回主屏，单屏时一键引导安装启用虚拟副屏；
- **人机验证零绕过冻结告警**：检测到安全验证/验证码时立即冻结，提供一键召回主屏与人工完成后复查恢复机制。

---

## 三、当前待办与端云联调注意事项

1. **云端 `/platform/api/v1/desktop/updates/latest` 清理历史 `v0.1.0` 归档（建议服务端同步处理）**：
   - 经 `2026-12-11` 实测，线上 `GET /platform/api/v1/desktop/updates/latest?channel=stable&current_version=0.0.1` 当前仍会从 GitHub Releases 读取到历史归档标签 `v0.1.0`（`published_at: 2026-12-10T10:09:08Z`，`source: github_releases`）并返回 `has_update: true`。
   - **桌面端已内置强防回退保护**，会自动忽略该历史 `v0.1.0` 并判定 `v0.0.1` 为当前最新；但建议后续在云端平台服务端同步过滤历史 `v0.1.0`（或在发布 `v0.0.1` / `v0.0.2` 正式 Release 后在云端发布表写入新纪元记录），避免服务端接口返回过期的 `has_update: true`。
2. **Ed25519 发布验签公钥注入（后续发版增强）**：
   - 当前所有更新包均已强制执行 SHA-256 校验；Rust 侧已完备支持 Ed25519 验签（`apps/desktop/src-tauri/src/updater.rs`），后续正式对外大规模分发时可在 CI Secrets 注入签发私钥并在 `tauri.conf.json` 配置公钥。
3. **本机便携版运行时说明**：
   - 本机 `dist/latest/portable/` 搭载内置 `runtime/python/`，更新便携包时务必保留 `runtime/` 目录（本项目的自动热更新脚本与本地发布脚本均已保证保留 `runtime/`）。

---

## 四、变更记录（倒序）

### `v0.0.1` — `2026-12-11`（收官升级：版本归零 + 双分支自动更新 + 错误报告闭环 + 项目文档体系）
- **版本与双分支 CI**：全端统一版本为 `0.0.1`（Tauri/Cargo/package.json/manifest/Python Sidecar/UI 角标）；`.github/workflows/ci-release.yml` 升级支持 `main`（`stable`）与 `beta`（`beta`）双分支构建、渠道注入与 `release-manifest.json`（`epoch: 2`）生成；创建并同步 `origin/beta` 分支。
- **自动更新引擎**：新增 `engine/updater.py` 与 Sidecar `updater.*` RPC；设置页新增默认关闭的「检测 Beta 版本更新」开关；`system.self_check` 自动检测云端 `/platform/api/v1/desktop/updates/latest`（云端不可达兜底 GitHub Releases）；内置防历史归档 `v0.1.0` 回退保护（Python + Rust 双重防护）、SHA-256 强制校验与便携版保留 `runtime/` 安全热替换脚本。
- **错误报告闭环**：新增 `engine/error_reporter.py` 与 Sidecar `error_report.*` RPC，对接线上 `POST /api/v1/error-reports`；支持严格隐私脱敏与离线持久化重试队列；前端新增 `ErrorBoundary`、全局未捕获错误拦截与 `ErrorReportModal`（顶栏、告警横幅、错误提示条与设置页均可一键提交）。
- **项目文档建设**：新增根目录 `AGENTS.md` 与 `docs/PROJECT-STATUS.md`，确立每次代码改动同步更新说明书的强制协作规范。

### 历史基线 — `2026-12-11`（独立登录窗、BOSS 岗位实时映射、离线拼音搜索、虚拟副屏验证与 UI 升级）
- 新增独立居中登录窗与 3 项默认勾选 DPAPI 启动选项（记住密码、自动登录、登录时打开 BOSS）；
- 实现 BOSS「职位管理」实时拉取在招岗位与云端映射库热切换；
- 新增离线全拼/首字母拼音搜索组件 `SearchableSelect`；
- 实现一键自检真实副屏切屏往返验证与 Parsec VDD 虚拟副屏引导安装；
- 按 UI/UX Pro Max 极简扁平桌面体系重构核心界面并默认直连云端 `/platform` 接口。
