# 招呼托管桌面端（Boss Hosting Desktop）项目实时说明书

> **维护规则**：依据根目录 [AGENTS.md](../AGENTS.md)，每次代码改动合入前**必须同步更新本文件**，确保架构目录、当前版本能力、待办与倒序变更记录始终与代码一致。

- **本地待审版本**：`v0.0.2-beta.19`（远端 `beta` 为 `v0.0.2-beta.18`）（`beta` 测试版通道，`main` 正式版为 `v0.0.1`，纪元 `epoch: 2`）
- **发布分支**：`beta`（日常迭代与修复唯一发布分支，版本号每次 `+1`） / `main`（正式版通道 `stable`，仅老板明确手动指令发正式版时才动）
- **更新日期**：`2026-12-15`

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
│       ├── package.json                # 前端依赖与脚本（beta: v0.0.2-beta.18）
│       ├── src/
│       │   ├── main.tsx                # React 入口（路由 `?view=hud` 顶部悬浮看板条 / 主侧栏，挂载 ErrorBoundary）
│       │   ├── App.tsx                 # 全局状态编排、独立登录窗/磁吸侧栏切换、4 页签（托管/招呼/回复/设置）与悬浮条联动
│       │   ├── components/
│       │   │   ├── PlatformAuthGate.tsx    # 极简独立居中登录窗（标题「招呼托管平台桌面端」、外部网页注册链接、折叠高级设置）
│       │   │   ├── HostingTab.tsx          # 一键自检、BOSS 在招岗位映射、同步自动回复联动、「强制从当前开始打招呼」、按岗位每日招呼额度、7 维托管看板与日志复制/导出
│       │   │   ├── GreetingQuotaField.tsx  # 当前岗位今日剩余/已完成/每日总目标（0–500）读写，以及未知招呼回执的人工核对入口
│       │   │   ├── GreetingTab.tsx         # 「招呼」主标签（招呼设置：云端词库/离线模式；招呼记录：本次、今日、累计切换与分页、复制摘要与可读天数原因）
│       │   │   ├── BrandCloudIcon.tsx      # 统一绿底白云彩品牌矢量徽标组件（与图标套件、托盘与 favicon 一致）
│       │   │   ├── HudBarApp.tsx           # 主屏顶部悬浮看板条（置顶无边框胶囊，实时统计、异常红警、一键暂停/切回主屏）
│       │   │   ├── BossJobMappingPanel.tsx # 托管页核心：BOSS 在招岗位 + 实时指标 ⇄ 云端企业/岗位映射、目标切换与昨日业绩状态条
│       │   │   ├── CloudJobSelectorCard.tsx# 词库页云端企业/岗位快捷选择与实时词库状态
│       │   │   ├── SearchableSelect.tsx    # 离线支持汉字/全拼/拼音首字母搜索的下拉框
│       │   │   ├── ReplyTab.tsx            # 「回复」主标签（顶部自动回复控制中心、「强制从当前对话框开始回复」+预览、独立监听启停、实时[auto_reply]日志流）
│       │   │   ├── JobsTab.tsx             # 云端岗位词库同步、本地离线岗位开关配置（内嵌于招呼设置）
│       │   │   ├── SettingsTab.tsx         # 云端 RAG/AI 状态、Parsec VDD 虚拟副屏、离线补传队列、Beta 更新开关与错误上报
│       │   │   ├── AnomalyAlertBanner.tsx  # 置顶异常/人机验证/BOSS 自身错误冻结告警条（召回主屏/复查恢复/一键上报）
│       │   │   ├── ErrorBoundary.tsx       # React 渲染崩溃兜底与自动上报
│       │   │   ├── ErrorReportModal.tsx    # 手动提交错误报告弹窗
│       │   │   ├── EdgeStrip.tsx           # 10px 超窄贴边状态条
│       │   │   ├── FocusSafeField.tsx      # 输入焦点安全控件（防止磁吸侧栏误失焦折叠）
│       │   │   ├── WordbookVersionNotice.tsx # 团队词库升级与个人草稿合并轻量提醒条（含网页端一键跳转与关闭）
│       │   │   └── OnboardingBanner.tsx    # 未配置引导横幅
│       │   ├── lib/
│       │   │   ├── alertProtocol.ts        # 前后端统一告警清除匹配协议（兼容 cleared_code / cleared_codes，杜绝空码误抹真 CAPTCHA）
│       │   │   ├── authLinks.ts            # 外部网页端注册链接构造（`/?tab=register`）与登录窗标题常量
│       │   │   ├── wordbookNotice.ts       # 词库版本升级提醒判定与安全网页端词库链接构造
│       │   │   ├── ipc.ts                  # Tauri invoke / Sidecar RPC 桥接 + 浏览器预览 Mock（含日志复制/导出与记录范围筛选）
│       │   │   ├── logTools.ts             # 前端运行日志/招呼明细脱敏格式化与剪贴板工具
│       │   │   ├── recordMeta.ts           # 招呼/回复记录姓名状态、历史缺失提示与聊天关联标签格式化
│       │   │   ├── pinyin.ts               # 离线拼音全拼/首字母索引与匹配算法
│       │   │   └── pinyinData.ts           # 内置离线汉字拼音字典
│       │   ├── types/ipc.ts                # 前后端 IPC/RPC 完整 TypeScript 类型契约
│       │   └── styles/app.css              # 极简扁平桌面设计系统样式表（含 HUD 悬浮条与记录明细样式）
│       ├── tests/
│       │   ├── auth_gate.test.ts           # 极简登录窗文案与外部注册 URL 单元测试
│       │   ├── wordbook_notice.test.ts     # 云端词库版本变更提醒与安全链接前端单元测试
│       │   ├── tabs_and_hud.test.ts        # 4 页签顺序、分段记录视图与顶部悬浮看板条配置单测
│       │   ├── log_tools.test.ts           # 日志脱敏复制/导出格式化、明细摘要与全端图标统一单测
│       │   ├── beta5_force_and_reply.test.ts # 双「强制从当前开始」入口、自动回复控制中心与 RPC 超时契约单测
│       │   ├── beta6_codex_15_findings.test.ts # 0.0.1-beta.6 告警清除防误抹、强制起步岗位对齐与退出超时前端单测
│       │   ├── greeting_quota_contract.test.ts # 按岗位每日额度字段挂载、IPC 契约与浏览器只读预览单测
│       │   ├── item92_record_metadata.test.ts  # item 92 记录姓名/历史缺失提示与聊天关联状态前端单测
│       │   └── pinyin.test.ts              # 拼音匹配与搜索过滤前端单元测试
│       └── src-tauri/                      # Rust 宿主进程
│           ├── Cargo.toml                  # Rust 依赖与版本（beta: v0.0.2-beta.18）
│           ├── tauri.conf.json             # Tauri 2 窗口（含 `hud_bar` 置顶悬浮条）/安全 CSP/NSIS 打包配置（beta: v0.0.2-beta.18）
│           ├── app.manifest                # Windows PerMonitorV2 DPI 与清单（beta: 0.0.2.18）
│           └── src/
│               ├── lib.rs                  # Tauri 命令导出、HostInfo、`hud_bar` 控制与安全退出
│               ├── dock_manager.rs         # BOSS 窗口外部伴生磁吸、独立登录窗与 `hud_bar` 主屏顶部定位
│               ├── dock_geometry.rs        # 外挂左/右、全屏内嵌、顶部悬浮条与 DPI 坐标计算
│               ├── sidecar.rs              # Named Pipe（当前用户 SID DACL）+ Job Object + `--parent-pid` 双保险守护
│               ├── single_instance.rs      # 单实例与旧版进程互斥冲突检测
│               ├── alerts.rs               # 原生 Win32 `Shell_NotifyIconW` 桌面提醒（零 PowerShell 署名）与音频告警
│               ├── tray.rs                 # 系统托盘菜单、主副屏切换与 `hud_bar` 自动联动
│               └── updater.rs              # Rust 侧 Ed25519 + SHA-256 校验与防 v0.1.0 回退 semver 校验
├── engine/                             # Python 3.12 托管内核（stdlib 优先，适配便携版内置 runtime）
│   ├── version.json                    # 版本 0.0.2-beta.18、通道 beta、纪元 epoch=2
│   ├── hosting_sidecar/
│   │   ├── server.py                   # JSON-RPC 2.0 服务端、自检、更新、错误上报、自动回复与强制当前起点调度
│   │   └── protocol.py                 # NDJSON 协议编解码与 Windows Named Pipe 安全封装
│   ├── platform_client.py              # 云端 /platform/ 客户端、内存会话、DPAPI 登录偏好与离线重试队列
│   ├── chat_archive.py                 # D06 独立逐气泡归档、DPAPI 加密出队和逐条确认
│   ├── resume_parser.py                # 电子简历结构化字段、OCR 原文、规则结果与解析置信度
│   ├── resume_image.py                 # 本机 OCR PNG 与复核截图 WebP 内存编码
│   ├── updater.py                      # 双通道自动更新、防 v0.1.0 回退、SHA-256 校验与便携版热替换脚本
│   ├── error_reporter.py               # 严格脱敏错误上报器与持久化离线重试队列
│   ├── adapters/boss_electron.py       # BOSS Electron Win32 UIA3 自动化（多 DPI 副屏安全裁剪、会话行岗位标题解析、BOSS 自身错误弹窗只读识别、会话切换校验与幂等唤醒）
│   ├── virtual_display.py              # Parsec VDD 虚拟副屏自动安装、启用与检测
│   ├── electron_greeting_loop.py       # 推荐牛人自动筛选与打招呼主循环（支持当前简历强制起步、防卡同一候选人与自动回复穿插）
│   ├── electron_auto_reply.py          # 原生 BOSS Electron 自动回复控制器（独立高频轮询 + 打招呼联动穿插 + 当前对话框强制回复）
│   ├── anomaly_monitor.py              # 页面异常、人机验证、登录失效、BOSS 自身错误弹窗、黑屏监控与强制冻结
│   ├── llm_client.py                   # AI 复盘客户端、PII 脱敏、数据围栏与 401/402/403 熔断
│   ├── config_provider.py              # 非敏感配置（含 check_beta_updates）与 DPAPI 凭据隔离
│   ├── secrets_dpapi.py                # Windows DPAPI 加密存储与掩码工具
│   ├── state_paths.py                  # %LOCALAPPDATA%\BossHostingDesktop 隔离状态路径
│   ├── greeting_quotas.py              # 按账号与岗位保存目标及本地自然日招呼回执
│   ├── ledger.py                       # SQLite 运行台账与统计
│   └── combined_reply/                 # 自动回复、静默队列与 RAG 问答子模块
├── scripts/
│   ├── stage-windows-sidecar.ps1       # 暂存 NSIS 与便携包共用的内置 Python、依赖和引擎
│   ├── test-windows-packages.ps1       # 在 Windows CI 中核对安装包与便携包的文件布局
│   ├── test-bundled-sidecar.ps1        # 用隔离状态目录检查内置 Sidecar 启动与版本 RPC
│   └── privacy_gate.py                 # 零凭据/零 PII/零内网私密路径门禁扫描脚本
├── tests/                              # Python 离线单元测试集（45+ 测试文件；含 test_structured_resume_telemetry.py 简历解析/复核 WebP/7 天清理）
└── docs/
    ├── PROJECT-STATUS.md               # 本文件（实时项目说明书）
    ├── CONVERGENCE-CHECKLIST.md        # 旧服务（/console、/rag、/dashboard、kanban）收敛至 /platform/ 核对清单
    ├── PLAN.md                         # 初始总体架构与分阶段设计方案
    └── GATE0-ELECTRON-SELECTORS.md     # BOSS Electron UIA3 控件树探测基准
```

---

## 二、当前能力与双分支发版现状

### 1. 版本与双分支发版体系
- **同通道版本同步**。本地待审的 Beta 应用与内核统一为 `0.0.2-beta.19`，Windows 清单为 `0.0.2.19`，设置页显示完整版本与通道。
- **双分支策略**：
  - `main`：正式版稳定通道（`stable`），Windows CI 自动产出 `BossHostingDesktop-Setup-0.0.1-x64.exe`、`BossHostingDesktop-0.0.1-win64-portable.zip`、`.sha256` 校验文件及 `release-manifest.json`（含 `epoch: 2`）；
  - `beta`：测试版通道（`beta`），Windows CI 自动嵌入 `channel: "beta"` 并产出 `boss-hosting-desktop-windows-x64-beta` 测试包；
  - 非 `main` 分支手动运行打包验证时，预发布版本使用 `beta` 通道，与包内 Sidecar 的版本推断一致；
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

### 4. 已验证核心业务能力（前期迭代与实机修补）
- **Beta.19 分段回复与归档校验**。强制当前回复和独立监听使用启动本次操作时的平台会话版本。生成返回、写入草稿、点击发送及逐段回执时检查会话是否仍有效。切号再切回也会取消旧操作，保留已经确认提交的段落供核对。解析器从可见的右侧姓名字段读取各层包装下的显式会话 ID，分别核验控件自身与其姓名文本的归属，并排除正文、引用、隐藏控件、无关操作和其他面板。右侧多个 ID 或左右两侧 ID 冲突时，即使左侧选中行保持原 ID，也会停止回复并跳过冲突快照的气泡、会话元数据和姓名缓存。列表时钟或预览刷新时，经同一原生账号、选中候选人、消息前缀及新增回执验证，可继续后续段落。
- **Beta.19 独立复审修复**。知识检索在选取凭据时核对会话快照的平台归属，旧协议重试重新核对。托管摘要和事件按本次运行归属显示计数、岗位和词库，账号切换后仍可见托管控制状态。缺少原生会话 ID 时，逐段发送及回执核对左侧选中行和本轮消息，变化或无法核实时转人工。左右身份冲突时拒绝写入气泡、会话元数据和姓名。暂停期间失效的派发预留记为未发送，恢复后重新选定目标。登录掉线判定使用当前窗口内可见的登录文档，显式掉线和安全挑战仍触发告警。
- **Beta.19 运行与候选人身份**。额度授权后重新核对原生账号、候选人身份和招呼控件，再以新控件发起动作并核对同一候选人的回执。身份冲突撤销预留并记录人工复核。暂停或停止撤销预留，留下未发送记录，恢复后重新获取操作对象。自动回复在执行前重新核对原生会话与候选人身份。
- **Windows 安装包 Sidecar**。NSIS 和便携包共用已暂存的内置 Python、依赖和引擎。Windows CI 检查两类产物的目录布局，并从产物内启动 Sidecar 读取版本。
- **账号归属与记录范围**。候选人相关遥测、附件、会话和未答问题重试绑定平台地址及用户，仅在原归属匹配时重放。招呼和回复记录、待人工及姓名同时核对平台与 BOSS 原生账号，托管摘要还核对本次运行。历史记录先按确认的归属过滤再分页，旧台账没有评估时间字段时按 `updated_at` 归日，无法确认归属的历史记录保留在本地。
- **每岗每日招呼额度（D05/D18，本地实现）**。托管页为当前所选岗展示剩余、已完成和每日总目标，经 `run.greeting_quota` / `run.set_greeting_quota` / `run.resolve_greeting_receipt` 读写。修改总目标保留当天已完成量，设为 0 跳过该岗主动招呼。桌面端启动（`daily_quota: true`）使用已保存的目标与成功回执，按本机自然日计算；旧 API 显式传入 `target_count` 的单次目标语义保持不变。多岗轮转共用现有 BOSS 频控与异常冻结。
- **独立居中登录窗 + 任务栏可见 + 动态贴合高度**：顶部标题精确为「招呼托管平台桌面端」，极简默认视图仅展示账号/密码、同行左侧「注册账号」外部浏览器跳转（`<platformBaseUrl>/?tab=register`）+ 右侧默认勾选「记住密码」、「立即登录」与默认收起的「高级设置」（展开收纳服务器地址、登录时打开 BOSS、DPAPI 加密说明与本机离线模式）；通过 `ResizeObserver` + `resize_standalone_auth_window` 紧密自适应高度无滚动条，且经 `set_skip_taskbar(false)` + `WS_EX_APPWINDOW` 常驻 Windows 任务栏；
- **175% 高 DPI 纯物理像素伴生外挂与联合伪全屏**：
  - 全链路使用 Win32 物理像素 + `DWMWA_EXTENDED_FRAME_BOUNDS` 隐形阴影边框补偿（`FrameInsets`），做到 0px 缝隙、0px 遮挡；
  - 小窗模式严格贴齐 BOSS 可见右外缘（`sidebar.left == boss_visible.right`），彻底取消向右边界 clamp 回推，允许侧栏超出屏幕右边缘以杜绝任何情况下遮挡 BOSS 正文；
  - BOSS 最大化/全屏时进入原生 Win32 联合伪全屏（零注入、零风控）：展开态与 BOSS 左右并列铺满整个 `work_area`（`380 * scale`）；收起态精准贴齐屏幕最右边缘（`10 * scale` 黑色长条）且 BOSS 同步自动拓宽；移入/点击细条恢复并列，手动拖拽/缩放 BOSS 时平滑退出回到小窗外挂模式；
- **云端一体化平台直连**：默认接入线上 `/platform` 接口，自动匹配云端 DeepSeek 与云端 RAG 知识库，拉取企业/岗位目录与实时词库（个人草稿优先于团队正式版）；
- **BOSS 在招岗位实时映射与拼音搜索**：优先按 BOSS 发布 ID 合并职位卡片和下拉项，两条同名发布保留独立行。云端标题唯一对应时恢复已有映射，支持离线拼音搜索和热切换。
- **自动回复会话身份与岗位标题诊断**。会话行身份按「原生 row id / 会话 href → 组合键（脱敏姓名 + 职位标题 + 时间 + 末条消息预览 + 行位置槽）」分级识别；同一屏两个同名「陈**」按位置槽得到唯一会话 ID，同一行重复抓取则稳定合并。`timestamp_first + positioned_header` 布局下从行头第二行恢复职位标题（已知发布标题优先），诊断行记录 `identity_source` / `identity_conflict_source` / `title_source` / `title_state`。职位标题、会话身份或唯一映射无法确认时维持人工处理，绝不静默回退默认岗位。
- **虚拟副屏（Parsec VDD）只检不切 + 托盘主副屏切换 + 退出安全收尾**：安装虚拟副屏与一键自检仅检测驱动与副屏就绪状态，绝不自动将 BOSS 或桌面端拉往副屏；系统托盘右键菜单提供「切到主屏」「切到副屏」即时切换（单屏给出友好提示）；应用退出时严格按顺序先将 BOSS 与本应用切回主屏可见工作区、再仅关闭虚拟副屏（不影响真实物理副屏）、最后优雅终止 Sidecar；
- **人机验证零绕过冻结告警**：检测到安全验证/验证码时立即冻结，提供一键召回主屏与人工完成后复查恢复机制。
- **D06 逐条归档（本地实现）**。平台为登录用户下发 `desktop_chat_sync_v1: true` 后，托管轮询双重校验当前选中会话，或复用既有未读会话的安全打开路径，同步可见气泡。显式操作「强制从当前对话框开始回复」也可归档当前会话，预览保持只读。归档发生在生成回复前，已确认的自动发送分段也可独立入队。模型仍可合并候选人连续提问，旧平台继续使用原有问答归档。
- **item 92 聊天元数据与记录详情（M1+M2 桌面端）**。在 D06 基础上，仅在平台同时下发 `desktop_chat_sync_v1` 与 `desktop_chat_metadata_v1` 时，桌面端通过独立会话元数据出箱/端点补充来源显示名（含脱敏标记）、岗位标题原文（截断与占位处理）、可选已核实候选人与时间分层；旧平台缺能力位时退回 D06 原协议，不发送新端点或新字段。会话级与候选人级原生标识分流，仅候选人级标识不会生成会话归档；`sent_at_text / sent_at / sent_at_precision / sent_time_state / observed_at` 分开记录，观测时间不冒充发送时间。桌面回复记录补齐姓名、会话键与发送确认时间，旧记录明确提示历史缺失；招呼记录展示姓名缺失/脱敏与「未关联聊天记录」状态，复制摘要仍保持脱敏别名。
- **BOSS 自身错误弹窗环境异常冻结**：只读扫描 BOSS 进程窗口（`#32770` / 标题 `Error` / 文本含 `A JavaScript error occurred`、`Uncaught Exception`），命中即按 critical 冻结全部自动化、Windows 通知 + 侧边栏红色横幅，日志记录脱敏后的窗口标题/文本摘要，不再无限重试 `conversation_switch`；人工关闭弹窗或重启 BOSS 后可点「已处理，继续托管」经现有 anomaly acknowledge/复查恢复链路继续。
- **会话切换加固与幂等唤醒**：点击会话行后必须命中目标 header 姓名；header 岗位标题缺失/`header_label` 截断时用行身份 + 已知标题交叉校验，仅在同名行岗位唯一且已知标题确认时放行，否则保持拦截并记录 `same_name_job_title_count` 等诊断。`system.wake_boss` 检测到已存在 `boss-zhipin.exe` 主进程时只恢复/置前现有窗口，不再启动第二个实例。
- **电子简历结构化上报**：招呼循环以已确认的 UIA、卡片、WinRT OCR、同事沟通结果和规则分数生成 `resume_profile_json`。候选人决策与有效 OCR 文本沿用 `POST /api/v1/telemetry/candidates/batch`。D11/D12 将截图用于本地 OCR，身份无法确认的采集转本地复核。缺失文本与经历保留空值。
- **D10 后台操作与输入保护**。主屏和已切换的副屏均优先使用 UIA 定位与原生控件动作。Windows 桌面共享焦点。会话行坐标和编辑器字符回退须确认 BOSS 已在前台、焦点目标明确、无可见输入法候选窗及近期用户输入。状态不明时暂缓，恢复前重读会话、草稿及风控。

- **昨日业绩采集（D01/D02 本地修复）**。桌面端复读左上日期控件和概览内容，确认刷新后才读取八项指标。按北京时间固定采集日期，跨午夜或校验失败时重新采集。支持扩展协议的平台可接收部分观测与失败状态。旧平台只接收八项均已确认的记录。

---

## 三、当前待办与端云联调注意事项

**Beta.19 Windows CI 待验**。以本次本地集成提交验证 MSVC 编译及全量宿主测试、NSIS 全新安装与从 beta.18 覆盖升级、便携包及两类产物的内置 Sidecar 启动与通道一致性。本机缺少 MSVC 链接器。Rust 1.92.0 的 Windows GNU 全目标测试在链接动态库时达到导出序号上限。手动打包通道已通过离线工作流脚本验证。

**Beta.19 实机待验**。Astra 审查及 item 108 实机验收待完成。使用隔离测试账号核对 BOSS 主副屏的原生账号、选中行和气泡标识在切聊、回执刷新、登录恢复及账号切换时的可用性，以及托盘、三种原生最大化入口、175% 多屏和使用时长平台回执。本轮采用合成 UIA、临时数据库和模拟传输。

**独立集成实机待验**。P1-2 的姓名区域修复待独立复核。以匿名、只读的 BOSS UIA 观察确认右侧标题原生会话 ID 的暴露位置、同名同岗切换时左右面板的刷新顺序和回执前后列表时间及预览的变化。验证登录挑战及实际侧栏与 HUD 的切号刷新。

1. **云端 `/platform/api/v1/desktop/updates/latest` 历史 `v0.1.0` 已拦截 + Beta 发布记录补齐**：
   - 经 `2026-12-11` Wave 2-B 实测，线上 `GET /platform/api/v1/desktop/updates/latest`（`stable` 与 `beta`）已由服务端数据库基线接管（`source: database`，`latest_version: 0.0.1`），**不再返回历史归档 `v0.1.0`**；桌面端同时保留 Python/Rust 双侧防 `v0.1.0` 回退保护。
   - GitHub Beta 预发布产物就绪后，云端自动更新仍需在平台发布表登记该版本的下载 URL 和 `sha256`。
2. **Ed25519 发布验签公钥注入（后续发版增强）**：
   - 当前所有更新包均已强制执行 SHA-256 校验；Rust 侧已完备支持 Ed25519 验签（`apps/desktop/src-tauri/src/updater.rs`），后续正式对外大规模分发时可在 CI Secrets 注入签发私钥并在 `tauri.conf.json` 配置公钥。
3. **本机便携版运行时说明**：
   - 本机 `dist/latest/portable/` 搭载内置 `runtime/python/`，更新便携包时务必保留 `runtime/` 目录（本项目的自动热更新脚本与本地发布脚本均已保证保留 `runtime/`）。
4. **Beta.7 本机只读复验**：本轮以合成 UIA 树、会话、时间边界和暂停竞争回归为验收证据。实机待核对 BOSS 当前版本是否暴露岗位 ID、历史展开控件和频控提示容器。云端支持发布 ID 前，同名岗位映射需人工核对。
5. **结构化简历联调**：部署支持 `resume_profile_json` 与复核图片 TTL 的云端版本后，联调候选人详情展示、关键词高亮和附件自动过期。实际免传图比例按真实 OCR 置信度与复核比例统计。
6. **Item 63 实机复现**。记录桌面端版本、复现时间、触发方式（自动轮询或强制当前会话）及 BOSS 版本。复现后立即从「设置 → 导出日志」取得运行日志，保留出错前后同一 `trace_id` 的全部 `reply_job_diagnostic` 行。重点保留 `stage`、`ok`、`reason`、`title_state`、`parser`、`source`、`match_count`、`candidates` 和请求与快照的岗位字段存在标记。若 `job_handoff` 显示 `mapping_attempted=false`，岗位标题在进入映射之前已缺失。反馈时仅分享诊断行和版本信息。
7. **Items 93/94 实机验收**：本地合成回归与隐私门禁已通过，实机原生文本可用性、字段来源/覆盖率、滚动身份对照、主副屏焦点与输入法暂停恢复仍待主人在有 BOSS 登录态的空闲环境按 [D11/D12 报告](RESUME-ACQUISITION-D11-D12.md) 的只读步骤核对；不要保存候选人正文或窗口截图。

8. **D01/D02 端云联调**。用实际 BOSS 客户端只读复核日期控件、概览加载信号、账号控件和岗位选项是否暴露原生 ID。只有 UIA 明确暴露的 ID 才发送。平台在没有 ID 时沿用显示标签键，同名或改名的旧行仍需核对。上线前验证部署入口可读 OpenAPI，特别是反向代理下的路径。PostgreSQL 实库验证待提供隔离实例。
   - 实际接口为 POST /api/v1/performance/daily/ingest。顶层发送 stat_date、captured_stat_date、boss_account_label 和可用的 boss_account_id。每范围发送 collection_status（success、partial、failed）、metric_status 和可用的 boss_job_id。计数使用原有平铺字段，未观测值省略。实采日期未核实的失败报告使用 null 且不带计数。读取 results 逐范围接收回执。
   - 脱敏例（节选两个指标）。

     ~~~json
     {
       "stat_date": "2026-12-13",
       "captured_stat_date": "2026-12-13",
       "boss_account_label": "Sample recruiter",
       "boss_account_id": "sample-account",
       "records": [
         {
           "scope_type": "all_jobs",
           "collection_status": "partial",
           "viewed_me": 0,
           "metric_status": {"viewed_me": "observed", "resumes_received": "unreadable"}
         }
       ]
     }
     ~~~

9. **D05/D18 后续联调**。D16 继续负责识别可归因的 BOSS 频控和总额提示，额度层没有可用的 BOSS 总剩余数字接口。D19/21 接入时保留发送前岗位和额度复核、持久预留及未知回执冻结。D20 继续以观测统计为准，额度取自招呼回执。人工核销会更新额度账本，D20 如需纳入该事件须接入对应数据源。当前计划取启动时已配置的可用岗位及映射，新增轮转岗位或改绑词库后需重新启动。线上同名发布仅支持推荐页能安全辨认的绑定。

10. **Item 92 桌面端元数据与记录详情联调**：桌面端 M1+M2 已本地实现并通过合成回归。真实 BOSS 原生候选人标识（geekId/friendId 等）、逐气泡时间文本是位于气泡内还是分隔条及其分组关系仍待实机核对；平台侧元数据端点、迁移与读取解析由另一 Worker 同步实现，需两端合并后验证能力协商、确认回执、列表姓名/岗位/时间状态与作用域隔离，不采集真实候选人资料。

### D06 平台接口约定与待验

- 在测试环境实现 `POST /platform/api/v1/desktop/chat-sync/v1/messages` 后，按参与用户启用登录用户对象的 `desktop_chat_sync_v1: true`。Bearer 确定写入用户与租户。请求为 `{"messages": [...]}`，每批至多 50 条。每条携带 `account_key`、`conversation_key`、全局幂等键 `client_message_id`，以及 `direction`（candidate/recruiter/system）、`kind`（text/attachment/contact_exchange）和 `source`（auto/observed）。`observed` 表示 UI 已显示，人工发送和来源不明的历史消息均属此类。文本携带 `content`。附件和交换事件只携带类型及方向，详情页应能在无正文时展示事件。
- 用签入用户、账号键和会话键关联详情，展示名、岗位变更或同名候选人都不参与查重。平台提交后返回 `{"acknowledged_client_message_ids": [...]}`，已提交的幂等重放也逐条确认。相同键属于不同租户、会话或不可变消息内容时拒绝确认。无确认、部分确认和错误均保留对应待传记录，按退避重传。SQLite 仅落盘 DPAPI 密文和待传索引，成功后只留幂等记录。旧聚合记录应标为历史聚合数据，回填时不从拼接问答推导气泡身份。
- 详情优先使用有定义的 `source_sequence`，该字段可空。缺源序号时用 `previous_client_message_id` 和 `next_client_message_id` 恢复已观测的局部顺序，允许邻接目标延迟到达。相互无连边的历史窗口顺序未知，平台需要标为片段。接收时间不代表 BOSS 发送时间。`history_scope=visible_window` 表示本次 UIA 可见窗口内的逐条观测，不表示完整历史；已授权会话可由人工滚动并在已有轮询中持续观测，桌面端没有主动翻历史。
- 实机待验项包括 BOSS 账号与会话原生 ID 的可见性、消息 ID 与顺序元数据在滚动及重启后的稳定性、附件和交换卡片选择器以及跨页窗口覆盖率。选择器尚只经合成 UIA 验证，缺可验证的账号、会话或气泡 ID 时跳过归档，避免误并或重复。平台鉴权、幂等回执、详情排序、旧聚合切换与生产隐私审查仍待平台侧联调。

### D06 元数据扩展（item 92 桌面端约定）

- 平台对白名单桌面会话除 `desktop_chat_sync_v1` 外可追加 `desktop_chat_metadata_v1: true`。桌面端仅在两个能力位同时为真时发送元数据端点与新消息字段；旧平台缺少 `desktop_chat_metadata_v1` 时只发送原始 D06 字段到 `/messages`，不调用新端点。新平台收到旧载荷时缺失字段按 `sent_time_state="unknown"`、无 `observed_at` 处理，不报错、不丢弃消息。
- 元数据端点 `POST /platform/api/v1/desktop/chat-sync/v1/conversations`，每批至多 50 条，Bearer 桌面会话并复用白名单/角色校验；请求体 `{"conversations": [...]}`，每条含 `account_key`、`conversation_key`、`source_candidate_name`（可为 null，不覆盖已有值）、`source_name_masked`（bool 或 null）、`source_job_title`（截断标题原文，服务端按省略号标截断）、`candidate_uid`（可选已核实 opaque 键）、`history_scope="visible_window"`、`captured_at`（RFC3339 带时区）。响应 `{"acknowledged_conversation_keys": [...]}`，无效/冲突项不确认；`candidate_uid` 校验不通过时忽略关联字段并确认。会话键派生与消息端点一致：`account_key = sha256("boss-account", scope, native_account_id)`、`conversation_key = sha256("boss-conversation", account_key, native_conversation_id)`；`candidate_uid = sha256("boss-candidate", account_key, native_candidate_token)` 仅在同一账号下由候选人级原生标识派生，不参与会话键。
- 消息载荷新增 `sent_at_text`（界面原文）、`sent_at`（仅在无歧义时解析的本地时区 RFC3339）、`sent_at_precision`（`minute`/`day`/`unknown`）、`sent_time_state`（`source_message`/`source_separator`/`observed_only`/`unknown`）、`observed_at`（桌面采集时刻）。气泡内时间节点标 `source_message`；气泡间时间分隔条按视觉顺序作用于其后气泡组并标 `source_separator`；无时间节点标 `observed_only` 并保留 `observed_at`；时间文本无法解析标 `unknown` 并保留原文；`sent_at` 无法无歧义确定时为 null，绝不用 `observed_at` 冒充发送时间，时间文本不进入消息正文。
- 会话元数据出箱 `chat_archive.sqlite3.conversations` 同样仅落盘 DPAPI 密文与内容摘要（用于幂等/变化去重），成功后清空 `payload` 仅保留摘要；越权/跨账号 scope 不确认不越界；`flush_chat_archive()` 先独立刷新元数据队列再刷新气泡队列，任一端失败独立退避重试。桌面本地 `sent_replies` 补齐 `candidate_name`、`source_name_masked`、`account_key`、`conversation_key`、`candidate_uid` 与 `sent_at`（发送确认时刻），旧记录 RPC 返回空值并在卡片显示「历史记录未含完整姓名/会话标识」；招呼记录返回 `candidate_name_state` 与 `chat_link_state`，卡片显示「历史仅含脱敏」「未关联聊天记录」等状态，复制摘要继续只使用脱敏别名。D15 跨端档案跳转与平台侧读取解析不在本期桌面端范围。

---

## 四、变更记录（倒序）

### `v0.0.2-beta.19` — `2026-12-15`（可见姓名控件身份校验，候选待独立复核）

- 复现 `d31ec74` 在姓名 Text 外包 Button 或 Pane 时的错发和错归档。右侧 A 切为同名同岗的 B 时，旧逻辑向 B 的模拟编辑器写入、提交各一次，并将 B 的问题归入 A。
- 解析器定位可见姓名字段后，按 UIA 子控件顺序读取其所属文本和显式会话 ID。Button、Pane、超链接及未知包装均可承载姓名。独立操作按钮、其他面板、超出姓名区域的控件、隐藏节点、正文及引用不参与姓名取证。几何定位的姓名文本使用相同校验，同一标题内岗位文本原有的 ID 证据继续生效。
- 新增永久回归覆盖进入时和生成期间冲突、正常同 ID 和无 ID、混合包装下的多处证据、重复与拆分姓名、按钮自身与其文本子控件的归属。冲突后的模拟写入、提交及 A 中来自 B 的新增气泡、元数据和姓名索引均为零。
- 原八组探针、十二组包装对照、十组账号切换时序及 1,920 个解析组合通过。隔离 Python 全量共 635 项，633 项通过，Excel 集成和独立平台检出两项按环境跳过。隐私门禁扫描 389 个文件，零命中。

### `v0.0.2-beta.19` — `2026-12-15`（右侧标题身份冲突复修冻结）

- 从 `11ee4a6` 建立独立候选。右侧姓名标题及可归属的可见子树统一上报显式会话 ID，普通文本和嵌套容器可参与验证。冲突在生成后、逐段写入和提交、回执确认、归档及姓名缓存处生效。缺少左侧显式会话 ID 时，已读到的右侧 ID 也参与后续身份核验。
- 原探针在基线复现生成后写入和提交各 1 次，以及预先冲突时的错误归档。修复后复跑原八组对照，并覆盖 16 层嵌套、多个 ID、无类名标题、无关 ID、提交前及回执前后的切换。冲突后的新增写入、提交及错误归档均为 0。冲突前已经验证的原会话数据保留。
- 在隔离状态目录中执行 Python 全量 624 项，622 项通过，Excel 和独立平台检出相关用例按环境跳过。155 项交叉回归及独立账号时序探针通过。隐私门禁 0 项命中，差异检查通过。
- 前端、Rust 宿主和打包工作流与上一冻结点一致。引用 38 项前端测试、TypeScript 检查和 Vite 生产构建结果，以及 `e3f24ca` 的 Windows GNU 全目标检查和 50 项宿主库单测结果。实机、MSVC、安装升级和 Windows CI 验证待执行。

### `v0.0.2-beta.19` — `2026-12-15`（独立集成冻结）

- 基于 `e3f24ca` 整合 `a80b42d` 和 `157ab78`。处理提交前重叠改动，保留最新会话快照核验、当前消息前缀和最后一次平台会话检查。
- 原 A–G 探针及正常对照通过。两种回复入口覆盖生成返回、编辑器写入前、提交前及首段回执时切号，另覆盖切回原账号的情况。核对左右会话 ID 冲突时零误写、零误提交和零冲突归档，以及正常时钟刷新后两段均确认。
- 本地全量 Python 执行 619 项，617 项通过，Excel 和独立平台检出相关用例按环境跳过。38 项前端测试、TypeScript 检查、Vite 生产构建、隐私门禁及差异检查通过。隐私门禁 0 项命中。
- Rust 宿主及打包工作流与 `e3f24ca` 一致，引用该基线的 Windows GNU 全目标检查与 50 项宿主库单测结果。Windows GNU 全目标测试仍受链接器导出序号上限影响，MSVC、安装升级和实机验证待执行。

### `v0.0.2-beta.19` — `2026-12-15`（独立复审 A–G 本地集成）

- 整合知识请求与托管摘要的账号隔离、同名切聊发送核验和冲突归档拦截、派发预留撤销与登录告警、手动打包通道。保留永久回归，并为早期强制起步用例补齐合成平台和 BOSS 账号身份。
- 用合成工作台复验 A–G。跨账号切换发生在凭据选取前时无知识请求，发生在原账号请求发出后且会话身份冲突时无编辑器写入或提交，归档仅保留原账号已验证的观测。另核对旧协议重试、摘要推送、分段发送和暂停后重新派发。
- Python 全量执行 610 项，608 项通过，Excel 和独立平台检出相关用例按环境跳过。38 项前端测试、TypeScript 检查、Vite 生产构建、Windows GNU 全目标检查及 50 项宿主库单测通过。隐私门禁 0 项命中。

### `v0.0.2-beta.19` — `2026-12-15`（本地四路集成）

- 整合运行撤销、登录检测及使用时长补报，安装和便携包的内置 Sidecar，以及招呼和回复的候选人身份复核。
- 增加交叉回归，覆盖额度授权后原生候选人或账号变化、身份冲突及暂停撤销。检查无误点、额度回执落盘、候选人台账和恢复后重新授权。
- 整合平台重试归属、BOSS 账号切换时的记录与摘要隔离，以及已确认归属的旧记录回退。候选人姓名预览的合成用例同时验证原生账号匹配和不匹配场景。
- 本地回归执行 601 项 Python 用例，599 项通过，Excel 与独立平台检出相关用例按环境跳过。38 项前端测试、类型检查、生产构建、Windows GNU 全目标检查和 50 项宿主库单测通过。隐私门禁 0 项命中。

### `v0.0.2-beta.19` — `2026-12-15`（本地待审，item 108）

- 窗口与登录：固定 Windows 托盘图标身份，沿相同安装路径升级可保留系统托盘偏好。启动及等待登录期间抑制误报，已登录后的掉线和安全验证仍触发冻结。BOSS 原生最大化与侧栏共同填满工作区，退出最大化后恢复原窗口位置。
- 招呼目标与遥测：各岗位可随时修改每日目标，剩余按已确认成功次数计算。运行时重新评估配额并切换到仍有额度的岗位。今日成功次数按日持久化，使用时长按实际托管时段计入，离线补报使用幂等记录。
- 记录页：招呼和回复默认进入记录，支持本次、今日、累计以及结果筛选。回复的时间范围用于已发送记录，待人工队列单独展示。账号、权限、AI 状态、退出登录与网页版入口集中在设置。
- 姓名：在托管摘要、招呼与回复记录以及待人工记录中展示可核实的姓名。新增姓名按平台账号隔离，以 DPAPI 加密保存于本地。历史脱敏记录仅按可确认的身份补全，来源缺失时显示提示。运行状态与诊断继续使用脱敏数据。
- 本地分支直接承接远端 beta.18 及 fix104.3 基线。CI 验证和打包使用 Rust 1.92.0 与同一 Cargo 锁文件。Astra 审查及真实 BOSS 多屏、托盘偏好、姓名来源与平台遥测试验待完成。

### 本地修复 fix104.3 — `2026-12-15`（映射词库、运行额度、候选人摘要与记录范围）

- 岗位映射通过 `/selector/catalog` 读取团队发布标签，按词库 ID 与 `/wordbooks/effective` 确认当前专员的有效来源。正式版原样展示平台标签，个人草稿显示来源，仅有内部整数时显示「词库就绪」。RAG 就绪单独显示。
- 托管直接编辑每日按岗总目标，输入完整的 0–500 整数后保存或按回车。保留今日已完成和剩余额度。运行期轮转与发送预留按当前额度检查，已预留的发送继续核对回执。已配置岗位从零调高后可以参与本轮轮转。
- 托管摘要复用 item 92 的来源姓名脱敏识别，仅展示当前运行中经电子简历身份复核确认的姓名。显示缓存与招聘平台登录账户、BOSS 原生账户身份、运行和候选人摘要绑定，遇到冲突继续使用脱敏别名。姓名经独立本地 RPC 读取，不进入台账、日志、导出或上报。缺少与聊天身份的确定关联时不从回复历史补名。
- 招呼与回复记录默认打开「本次」，另可选择按北京时间归属的「今日」及覆盖保留历史的「累计」。按真实运行 ID 匹配本次，旧记录只有有效日期时才归入今日，范围内总数独立于分页。回复的最近监听轮由运行中的侧车持有，重启后可在今日或累计查询已保留回复。
- fix104.3 汇集 beta.18 发布后的上述修复与手动登录调整，作为 beta.19 并行开发的本地基线。独立测试包已构建。真实平台登录、BOSS 界面与业务主流程待实机复验。

### 本地修复 — `2026-12-15`（简历导航保护与昨日采集提速）

- **简历导航**。现场的无名右上容器曾被旧几何规则识别为关闭控件，其子节点实际是「不合适」。关闭与翻页改为重新读取同一简历后只使用语义明确且唯一的控件。没有明确的关闭控件时，仅允许在同一窗口、同一简历及输入保护均通过后尝试一次 Escape。检测到拒绝原因弹窗即暂停，交由人工处理。坐标后备在输入前复查窗口、DPI、控件边界和实际 UIA 命中。
- **昨日业绩**。日期和岗位范围共用一次 UIA 树遍历，解析指标前后复核同一组控件的可见性、值和边界。复用已核验的上一个岗位结果，单独核验日期时跳过指标解析。保留刷新、同值、日期与岗位范围的原验证要求。

### 本地修复 — `2026-12-15`（真实 BOSS 切聊、昨日业绩与岗位列表）

- **回复切聊**。重新定位整行后，优先调用唯一、可见且姓名匹配的正文节点的 UIA Invoke。会话核验从每次动作发出后单独计时，慢速读取基线不会耗尽后备动作前的核验时间。右栏身份校验、人工停止、异常冻结和前台坐标输入保护继续生效。
- **昨日业绩**。识别 Electron 不提供 CSS 类名时的日期与职位选择器、嵌套日期选项文本和 `YYYY-MM-DD数据` 选中标签。按卡片中位于指标标题与较昨日行之间的数字取值。确认日期和职位范围后，接受完整且稳定的指标变化作为无加载状态时的刷新证据。
- **岗位列表**。数据页的无名选项按独立的标题、徽标、城市及薪资节点读取，标题与职位管理卡片一致后按现有规则合并。日期菜单选项排除在岗位列表外。

### 本地修复 — `2026-12-15`（beta.18 昨日业绩、招呼开简历、自动回复切聊）

- **昨日业绩**。数据概览的日期控件按可访问角色和日期标签识别，兼容高 DPI 下的布局变化和已展开的日期菜单。选择后独立读取当前选中日期及数据区域刷新证据。在目标日期菜单仍可见且原日期和「全部职位」未变时，允许一次经过 UIA 命中及前台保护的后备选择。数据区域的独立日期可以确认相邻日期指标相同的快照。无刷新证据时继续拒绝无归属指标，保留真实零值和缺失、不可读字段的区别。
- **招呼**。按去除活动标记及查看徽标的卡片身份重定位，滚动后重取，并拒绝重复匹配或已查看卡片。UIA 打开后没有浮层时，重新确认同一卡片及浮层缺席，才尝试一次受保护的卡片正文点击。浮层身份与卡片不符时进入人工复核，避免读取和评分。联动回复保留共享 UI 锁、推荐页回切及岗位重选，手动停止优先于恢复导航。
- **回复**。会话行的原生动作可能报错且右栏未切换，优先使用唯一姓名控件上的 UIA Invoke，分开记录派发与右栏核验。有限等待后，仅在同一目标行未选中且右栏仍为原会话或空白时，才考虑一次坐标点击。复读右栏后再检查验证、原生错误及人工停止，点击仍须通过 UIA 命中与前台输入门禁。两侧可读的原生候选人标识不一致时拒绝切换，保留会话身份、岗位匹配和发送门禁。
- **实机验收**。通过原独立测试快捷方式启动 `0.0.2-beta.18.fix104.1` 并确认侧车来自测试目录。用同一解释器与适配器路径运行独立导航探针，BOSS 后台从空右栏打开一条已读会话，前台从已有会话切到另一条已读会话。两次均通过右栏姓名、岗位和唯一会话校验。实机未暴露选中行与两侧原生标识，原生标识冲突通过合成回归验证。昨日业绩的无类名日期下拉通过合成回归，真实日期切换和简历浮层仍待复验。

### 本地修复 — `2026-12-15`（每次启动显示招聘平台登录窗）

- 侧车启动时清理旧的平台登录会话，应用在读取登录设置后显示平台登录窗。点击登录后会话在当前侧车进程内有效。已记住的密码仍可用于同一账号和服务器的手动登录，DPAPI 继续保存登录偏好、岗位映射与其它设置。本机离线模式每次启动可从登录窗手动进入。云端 RAG 继续使用当次会话，离线补传在登录前保留任务。
- Windows 浏览器集成补验覆盖冷启动、旧 DPAPI 会话、手动登录转场及退出重开。侧车超过启动等待期限时，登录窗继续读取平台状态，设置读取成功后才启用提交。原生 Tauri 窗口与 Named Pipe 仍待实机验收。

### `v0.0.2-beta.18` — `2026-12-15`（Beta 版本号提升至高于 stable `0.0.1`）

- **背景与决定**：平台 `/api/v1/desktop/updates/latest` 按 SemVer 取最高版本，stable `0.0.1` 高于 `0.0.1-beta.x`，导致 beta 通道无法命中；主人决定将 beta 版本号提升到高于 stable `0.0.1` 的 `0.0.2-beta.18`（沿用既有 beta 序号递增，`main` 保持 `v0.0.1` 不变）。
- **版本与发布**：全端统一升至 `0.0.2-beta.18`（`app.manifest: 0.0.2.18`，`channel: "beta"`，`epoch: 2`），同步 `package.json`/`package-lock.json`、`tauri.conf.json`、`Cargo.toml`、`engine/version.json`、`updater.py` 默认版本、前端预览与默认版本及相关测试断言；推送标签 `v0.0.2-beta.18` 触发 Windows CI/Release 产出 NSIS 安装包、便携 ZIP、`.sha256` 与 `release-manifest.json`，GitHub Release 标记为 Pre-release；`main` 零改动。

### `v0.0.1-beta.17` — `2026-12-15`（合并 PR #13 并发布 Windows Beta 预发布版）

- **合并 PR #13（D06 item 91/92 桌面端聊天元数据与记录详情）**：PR 头提交 `80fb46b`，合并前已包含最新 `beta`（PR #12 合并提交 `6021c6a`、`v0.0.1-beta.16`）；无冲突，Windows CI 绿灯，无未解决评审线程；PR 合并提交 `cca3c53`。该版本同时包含已合入 `beta` 的 PR #12（D01/D02 桌面端昨日业绩）与 PR #13。
- **版本与发布**：全端统一升至 `0.0.1-beta.17`（`app.manifest: 0.0.1.17`，`channel: "beta"`，`epoch: 2`），推送标签 `v0.0.1-beta.17` 触发 Windows CI/Release 产出 NSIS 安装包、便携 ZIP、`.sha256` 与 `release-manifest.json`，GitHub Release 标记为 Pre-release；`main` 零改动。

### item 92 桌面端元数据与记录详情（M1+M2，基于 beta.16）— `2026-12-15`

- **合并基线**：先提交 item 91（D06）改动，再合并 `origin/beta`（`beta.16`，含 PR #10/#11 与后续合入的 PR #12）；解决 `boss_electron.py` 发送回执与 `PROJECT-STATUS.md` 冲突时保留 beta.16 的严格精确回执与 D06 的 `on_archive_receipt` 归档回调，并保留 #12 的 D01/D02 昨日业绩协议记录。
- **源采集**：`extract_current_chat_dialog` 新增来源显示名与脱敏标记（全名/`*`·`＊`/占位名缺失）、岗位原文与截断/占位状态、会话级与候选人级原生标识分流（仅 `geekId/friendId` 不再充当会话 ID）、可选已核实候选键派生，以及 `sent_at_text / sent_at / sent_at_precision / sent_time_state / observed_at` 分层；气泡内时间节点与气泡间分隔条按视觉顺序归属，相对/纯时钟仅在无歧义时解析，不以观测时间冒充发送时间，时间文本不进入消息正文。
- **出箱与能力协商**：`chat_archive.py` 新增 `conversations` 元数据表（DPAPI 密文 + 内容摘要去重，成功后清空 payload），`capture()` 幂等补写元数据，`flush_metadata()` 独立确认/退避；`platform_client.py` 识别 `desktop_chat_metadata_v1`，仅在双能力位同时开启时调用 `POST /desktop/chat-sync/v1/conversations` 并发送新消息字段，旧平台退回 D06 原字段与端点，旧消息载荷兼容上传。
- **桌面前端与记录**：`electron_auto_reply.py` 回复记录补齐 `candidate_name/source_name_masked/account_key/conversation_key/candidate_uid/sent_at`；`server.py` 的回复记录 RPC 对旧记录返回空字段，招呼记录返回 `candidate_name_state` 与 `chat_link_state`；`ReplyTab.tsx`/`GreetingTab.tsx` 经 `recordMeta.ts` 展示来源脱敏、历史缺失与「未关联聊天记录」状态，复制摘要继续仅使用脱敏别名；补齐 `preferences.Preferences.flush()` 使回复记录可持久化。
- **验证**：合并 PR #12 后全量 Python unittest 561 项通过（2 项跳过），含新增 `tests/test_item92_chat_metadata.py` 12 项合成回归；前端 `typecheck` 与 `npm test` 30 项通过（含新增 `item92_record_metadata.test.ts`）；`privacy_gate.py` 0 findings；`git diff --check` 通过。
- **待验**：真实 BOSS 原生候选人标识、逐气泡时间节点/分隔条归属与实机姓名可见性待验证；平台侧元数据端点与读取解析由另一 Worker 同步实现，两端合并后联调。

### `v0.0.1-beta.16` — `2026-12-15`（合并 PR #10、PR #11 并发布 Windows Beta 预发布版）

- **合并 PR #10（D05/D18 每岗独立招呼额度）**：提交 `da3d764`，合并提交 `0e72997`。按账号与岗位持久保存每日总目标与成功回执，发送前预留、确认回执才扣减，未知回执跨岗位、跨重启冻结并等待人工核对。
- **合并 PR #11（Items 93/94 电子简历非截图读取与身份校验、后台优先与输入焦点保护）**：提交 `c1493ff`。合并前解决与 `beta` 的冲突并保持两侧语义：`engine/electron_greeting_loop.py` 将招呼回执的候选人身份复核与额度预留/核销流程合并，`docs/PROJECT-STATUS.md` 合并两侧开发记录；冲突解决合并提交 `c723118`，PR 合并提交 `0a1bbbd`。
- **版本与发布**：全端统一升至 `0.0.1-beta.16`（`app.manifest: 0.0.1.16`，`channel: "beta"`，`epoch: 2`），推送标签 `v0.0.1-beta.16` 触发 Windows CI/Release 产出 NSIS 安装包、便携 ZIP、`.sha256` 与 `release-manifest.json`，GitHub Release 标记为 Pre-release；`main` 零改动。

### D06 本地改动 — `2026-12-14`

- 基于远端 `beta` 的 `cb6302c` 实现按气泡采集和独立加密补传。未读目标点击前重新确认红点，已读重试仅复用当前选中会话。增加 13 轮合成源、采集、模拟确认对照，以及丢回执、跨账号与重启回归。

### D10 共享适配器本地加固（2026-12-14，基于 beta.15）

| 动作 | 当前能力 |
| --- | --- |
| 切岗 | 沿用推荐页的原生下拉触发、岗位定位和切换后读回。 |
| 看简历 | 沿用定向 MSAA 默认动作和 UIA Invoke。打开后等待同一新浮层连续两次稳定，并核验身份。 |
| 翻页 | 简历内「下一位」在派发前重新确认身份。派发结果不明时只等新浮层。简历正文和推荐列表分别沿用 ScrollPattern、ScrollItemPattern。 |
| 会话切换 | 重新定位唯一会话行，优先尝试原生动作。没有可用 Pattern 时，仅在 BOSS 已前台、焦点目标明确、无输入法候选窗且近期无用户输入时，对唯一渲染子窗口投递定向点击。输入焦点未就绪时先重新定位再尝试，实际点击只投递一次；已投递后仅观察姓名、岗位和会话身份。 |
| 输入 | 编辑框优先使用 ValuePattern（只读时跳过）或 Legacy SetValue。Chromium Group 的字符回退只面向已聚焦的同一编辑器和唯一已绑定渲染子窗口，逐字符复核焦点。提交前从新的对话快照读取完全一致的草稿。 |
| 发送 | 回复以清空草稿及同一会话新增的精确文本消息为回执。原生发送报错后进入回执观察；会话切换、中止门禁或回执异常标记待核对并防重。招呼保留当前简历身份和按钮状态回执。 |
| 交换 | 当前路径只识别交换提示、历史记录和业绩指标。没有新增主动交换执行路径。 |
| 日期切换 | UIA 选择后从日期按钮核验目标日期；目标未确认时返回空记录。 |

副屏沿用显式切换入口。屏幕位置只影响可见性，前台回退仍使用同一输入门禁。回退无需移动全局鼠标、切换前台窗口或改写剪贴板。编排继续遵守人工暂停、异常冻结和招呼/回复共用锁；输入法候选窗持续可见超过焦点等待上限时暂停运行，清除后经人工恢复并重新通过安全门禁。

验证限定在合成控件树与模拟 Windows API（指定 5 个测试模块 85 项通过，全量 529 项通过、1 项跳过；详见 D11/D12 报告）。实机中文输入法、跨屏焦点、Chromium Group 输入和原生动作的窗口激活行为仍待核验。2026-12-15 只读枚举进程与可见顶层窗口未发现运行中的 BOSS，未执行任何点击或写入；托管与回复空闲状态仍未确认，实机样本为 0。

### D11/D12 本地实现（2026-12-15，基于 beta.15）

- 简历优先读取授权 `/web/frame/c-resume` 文档内的 UIA TextPattern / UIA Name / LegacyIAccessible Name/Value。保留窗口 OCR 兜底，校验候选人身份、首尾锚点、滚动从 0% 到 100% 与相邻至少两行重叠。超时旧浮层、黑帧、身份改变、OCR 空文本或异常时停止采集并转复核/暂停；黑帧沿用异常冻结。
- 有效内容判定要求姓名、至少两类正文信息且无空声明章节；字段只记录有值键和读取来源。确认身份后的原生文本或 OCR 文本统一写入候选人平台记录；未确认身份时丢弃正文、字段与规则结果，不调用评分也不写平台。
- 本地按尝试和重试组统计可读状态、有效字段来源和错误阶段（`resume_attempts`）。10 份预检与 36 份合成矩阵通过（完整 12/36、部分 6/36、失败 12/36、未知 6/36），实机简历样本为 0。详见 [D11/D12 采集与复核](RESUME-ACQUISITION-D11-D12.md) 的实机验收步骤。
- 与 D19/D21 做本地组合回归。灰色已查看卡片前置跳过，限次重试逐次记账，身份不一致转复核。此前 CUA 实机只定位到 BOSS 外层窗格，托管状态无法确认，未进入候选人详情；本轮只读复查未发现 BOSS 进程或窗口。

### 2026-12-14 · D01/D02 平台协议对接（本地）

- 按 hind 实际接口发送实采日期、逐范围状态、逐指标状态及可验证的原生标识。重试保留原始请求，并读取逐范围回执。能力未知时通过 OpenAPI 确认扩展协议（兼容带部署前缀的路由路径），旧接口仅收到完整记录。
- 使用桌面实际 HTTP 请求序列化和 hind 隔离 SQLite 验证部分数据、显式零、错日拒绝、失败保留旧值、跨客户端重放及失败补传。

### 2026-12-14 · D01/D02 昨日业绩（本地，基于 beta.15）

- 日期选择器限定在概览左上方，读取控件当前值。选项点击后等待目标日期、当前统计范围与刷新信号一致，采集前后复读日期。选中目标日期但概览缺少独立日期时，先建立当天基线再切回目标日期。校验失败或跨午夜时按最新北京时间重采一次，仍不通过才上报失败报告。
- 区分指标标签缺失、数值读取失败和显式零。完整总览才进入旧平台上传路径，单岗只提交已核验且完整的记录。旧版无法验证的补传任务会丢弃，重试沿用原始日期和已核验快照。按平台账号及范围保留本机成功回执，抑制重复补采覆盖。
- 本地以合成 UIA 树、可控时钟和回环 HTTP 模拟验证。BOSS 实机控件形态、平台入库与跨设备去重仍待联调。

### D05/D18 本地开发（基于 v0.0.1-beta.15）

- 每岗总目标经显式保存，支持 0 至 500 的整数并在次日复用。旧全局或单次运行目标不会自动分给各岗，首次设置前额度为 0。在线按平台账号及 BOSS 发布 ID 保存，旧映射回退到账号标签、云端岗位 ID 和发布标题，且需唯一对应。离线使用本机账户和本地岗位 ID。
- 发起前先写入尝试，确认发送时按发起时的本地日期只记一次。明确未发不扣额。中断或未知回执在该账号内跨岗、跨重启暂停主动招呼，核对对应会话并确认结果后才可继续。全部额度为零时，启用联动回复的任务转由独立回复执行。

### v0.0.1-beta.15 (release candidate)

- 便携 ZIP 随包携带 Python 3.12 和 Windows UI 自动化所需依赖。发布流水线用复制到临时发布目录的解释器加载托管内核，避免在仅有系统 Python 别名的机器上报命名管道超时。
- 已在本机重现平台 HTTP 422。发送请求将招聘方角色映射为平台协议的 hr，保留原内部角色。Chromium 输入框重绘时使用新界面树复读草稿，写入只执行一次，发送前仍核对会话和待发内容。

### `v0.0.1-beta.14` (release candidate)

- 修复 Windows 将聊天输入框暴露为 Group 时无法识别的问题，按右侧标题的坐标读取候选人和沟通岗位。发送前重新核对会话身份与草稿。

### `v0.0.1-beta.13`（2026-12-14，修复自动回复会话切换）

- **会话切换**。beta.12 实测会话行岗位解析正常，UIA 点击后右侧仍停留在上一会话，手动点击可打开。每次点击都按目标会话身份重新查找 UIA 行，优先使用姓名 Group 的屏幕中心，后备使用会话行中心。确认点击位置属于可见的 BOSS 窗口后发送鼠标事件，由实际点击激活后台窗口。右侧须打开并匹配姓名、岗位和可用会话身份。切换失败最多重试一次，记录遮罩姓名和点击坐标。beta.12 的岗位标题解析、岗位映射及发送前校验继续使用。
- **窗口互斥**。侧栏消息切换和回复持有 Sidecar 的共享锁。招呼导航取得同一把锁后复查运行状态，再返回推荐页。暂停或停止会中断会话切换。
- **客户端异常**。只读检查 BOSS 原生错误弹窗，命中后冻结自动化并发出通知。关闭错误框或重启 BOSS 后可人工复查恢复。错误报告使用固定诊断标签。
- **唤醒**。已有 `boss-zhipin.exe` 时只尝试恢复现有窗口，确认无主进程才启动。并发唤醒经共享锁串行。
- **回归**。合成测试覆盖物理点击坐标、重新定位、旧 header、岗位缺失、选中行错配、暂停、招呼导航互斥、错误弹窗冻结及重复启动。版本统一为 `0.0.1-beta.13`，Windows 清单为 `0.0.1.13`。BOSS 指标抓取排在 beta.14。

### `v0.0.1-beta.12`（2026-12-14，自动回复会话行头 Group 岗位标题）

- **根因确认**：用 UIA 在真实 BOSS Electron 上实测，每个会话行是 `ListItem(50007)`：未读角标 Group 内含 Text 数字；行头容器 Group 内的时间是 Text，而候选人姓名与岗位标题都是**无子节点的 Group(50026)**；预览容器 Group 内含消息 Text。beta.11 的 `extract_chat_conversations` 只把 `CT_TEXT` 放进 `positioned`，行头 Text 只剩未读数字与时间；`len(header_texts)==1` 分支把未读角标「2」的 bounds 当作 `name_bounds`，几何过滤把姓名 Group 与岗位标题 Group 一起收进 `semantic_titles`，长度 ≥2 即 `title_conflict` / `row_job_label_conflict`，最终 `missing_job_title` 全部转人工。
- **行头解析**：新增 `_collect_chat_header_row_labels`，把行头同一视觉行内所有带 bounds、非空 name 的 Text 与叶子 Group/Hyperlink 按 x 排序，排除未读数字、时间、筛选/控件文案、消息片段与有子节点的未读角标/头像容器；最左标签为候选人姓名，其余为岗位标题候选。
- **标题判定**：优先精确匹配 `known_job_titles`（唯一命中才采用）；否则仅有一个候选标签时直接采用「紧挨姓名右侧」的 Group；两个及以上候选且已知标题无法唯一区分时保留真冲突（`row_header_group_conflict`），并把 `title_candidates` 两个候选值写入诊断，禁止静默回退。姓名不再进入 `semantic_titles`，时间、预览与未读数字同样排除。
- **身份不变**：beta.11 的 native row id / composite / 位置槽身份逻辑完全未改，仅修正标题与冲突判定。
- **回归**：新增 `tests/test_beta12_structured_chat_rows.py`，用合成 fixture（ListItem + 未读 Text + 行头 Group[姓名, 岗位标题] + 预览 Group）覆盖同名不同行、标题含「+」与数字、无已知标题、行头三个 Group（含来源岗位冲突且记录两个候选值）、已知标题消歧、legacy timestamp_first 以及结构化行驱动真实回复；原有 beta.11/beta.7 布局测试不回归。
- **发版**：全端统一升至 `0.0.1-beta.12`（`app.manifest: 0.0.1.12`，`channel: "beta"`，`epoch: 2`），改动仅合入 `beta`。

### `v0.0.1-beta.11`（2026-12-13，自动回复会话身份与职位标题）

- **根因**：beta.10 的 `timestamp_first + positioned_header` 三字段行把第二行一律当作消息预览，导致「姓名 + 应聘职位」行丢失职位标题；无原生 row id 时 `conversation_id` 回退为 `sha256(masked name::job_title)`，大量打码「陈**」+ 空标题产生同一去重键，被旧逻辑标记为 `identity_ambiguous` 并全部转人工，实机一条回复都未发出。
- **会话身份分级**：原生 row id / 会话 href 与 `data-*` 标识优先；缺失时用「脱敏姓名 + 职位标题 + 时间 + 末条消息预览」组合键；同一屏仍冲突的同名行按可视位置槽生成 `-rNN` 唯一 ID，并在诊断中记录 `identity_conflict_source=shared_composite_key`。同一行被 RawView 重复枚举时按几何位置稳定合并，不再判歧义。
- **职位标题恢复**：`positioned_header` 布局下用第二行几何信息 + 云端已发布标题词表区分「职位标题」与「消息预览」；合并的 header 文本支持有/无空格拆分（含 `陈**产品经理` 形式）。标题标签冲突记为 `title_conflict`（标题问题），不再污染会话身份；缺标题仍转人工并输出可诊断的 `title_source` / `has_preview`。
- **发送闭环**：会话身份唯一且岗位映射唯一时正常生成并发送回复；同一屏同名同岗位的两条会话使用各自唯一 row id 计算防重指纹。新增 `tests/test_beta11_auto_reply_identity.py` 覆盖布局、打码重名、无原生 row id、conv_id 回退冲突、重复抓取与 handoff 诊断。
- **发版**：全端统一升至 `0.0.1-beta.11`（`app.manifest: 0.0.1.11`，`channel: "beta"`，`epoch: 2`），改动仅合入 `beta`。

### `v0.0.1-beta.10`（2026-12-13）

- 会话列表逐行解析同一文本节点中的姓名和岗位，支持独立岗位标签，并按完整标题查找映射。只有姓名和预览、岗位标签冲突或映射不唯一时转人工。
- 侧车、独立回复、托管启动及各条岗位诊断均记录版本。复制和导出日志包含版本信息。
- 登录页等待侧车连接后读取 DPAPI 设置，关闭自动登录后重新启动需要手动登录。已记住的密码可在同一平台、同一账号上用于手动登录。登录设置变更即时保存。
- 图标主色取自本机 BOSS 图标（`#54BCB7`），覆盖桌面窗口、任务栏、托盘、登录页与 NSIS 安装资源。
- 待实机核验新版对现场 UIA 主行的解析结果、重启登录体验及安装后任务栏图标刷新。

### `v0.0.1-beta.9`（item 63：自动回复岗位诊断）

- 用每次处理生成的随机 `trace_id` 串联列表解析、选中会话补读、右侧身份校验、岗位匹配、请求快照及云端生成。映射候选摘要记录来源、匹配计数和字段存在标记，诊断行省去候选人身份、原文标题、消息内容、原始 ID 与凭据。
- 合成回归覆盖未选中会话缺标题、选中会话补读仍缺标题、映射缺失或有歧义时转人工，以及请求与快照注入同一岗位和企业 ID。现场根因待复现日志确认。

### `v0.0.1-beta.8` — `2026-12-13`（item 63：决策全名展示与自动回复岗位上下文）

- 招呼记录与托管看板的近期决策在本地优先展示候选人全名，缺少全名时回退至脱敏别名。复制摘要保留脱敏别名。
- 自动回复将当前会话唯一映射的 `platform_job_id` 和 `platform_company_id` 同时写入请求与快照，平台据此限定岗位词库；岗位映射缺失或有歧义时转人工。
- 核对 HR 岗位词库配置的使用路径。候选人意向、BOSS 沟通率、分析器缺失策略、位置偏好及总体复核由 `hr_job.assessment` 使用，列表预筛由 `hr_job.list_assessment` 使用。

### `v0.0.1-beta.7` — `2026-12-12`（结构化电子简历与复核截图）

- 桌面端本地提取基础信息、求职期望、个人优势、工作和教育经历，同步同事沟通、规则命中和决策。默认上报紧凑的 UTF-8 JSON，超长 OCR 和经历文本按约 4 KiB 的结构化字段预算收敛。
- 仅复核或置信度低于 `0.55` 且取得有效截图时，允许上传一张 `review_debug` 附件，`retention_days=14`。图片内存压缩为 `quality=75`、宽度最多 `1200px` 的 WebP，编码不可用时使用 JPEG 或 PNG。已打招呼和已跳过的高置信度记录只走 JSON，历史原图、标注图重试任务会丢弃。云端 HTTP `507` 记录警告，图片跳过且不进入重试队列。
- WinRT OCR 的中间图片位于应用自有 `resume-capture-cache`。正常 OCR 结束即时删除，Sidecar 启动以及跨日后的首次运行结束清理遗留超过 7 天的原图与标注图缓存。

### `v0.0.1-beta.7` — `2026-12-12`

- 岗位采集、合并及同步统一按可读发布 ID 去重。标题层保留唯一旧别名，维持既有云端关联。同名不同 ID 的行分别显示和统计，标题有歧义时暂停该岗位的映射写入及指标同步。
- 同事记录只在可确认的同事列表中尝试展开唯一可见控件。复读要求同一候选人且新增历史可核对，近期记录仍直接跳过，旧记录缺失时转人工。招呼成功继续依赖发送回执。
- 回复优先读取列表首行姓名、岗位和时间，将下一行当作消息预览。普通轮询和强制当前会话均校验会话与岗位映射，招聘状态问句使用当天已核实的在招状态。
- 频控检测采用 BOSS 可见系统提示或归属明确的弹窗，手动暂停和运行切换会废弃在途检测，重复监听只发一次告警。告警保存规则命中的固定片段。启动和恢复仍复查当前风控、人机验证和登录状态。

### `v0.0.1-beta.6` — `2026-12-12`（一次性彻底根治 Codex 复查与逐行核实确认的全部 15 项源码级缺陷：3 P0 + 11 P1 + 1 P2）
- **P0 高危红线根治（3 项）**：
  1. **错会话防发送（`boss_electron.py` / `electron_auto_reply.py`）**：`open_chat_conversation` 超时或点击未切换时绝不返回旧会话快照（明确返回 `{ok: False, reason: conversation_switch_timeout | conversation_mismatch}`）；打开会话后、每段消息写入编辑器前、点击发送按钮前及回执轮询全程严格校验非空一致的 `(candidate_name, job_title, conversation_id)`，缺身份或切窗立即中止发送；
  2. **独立自动回复独立取消令牌与防旧线程复活（`electron_auto_reply.py` / `electron_greeting_loop.py`）**：每次独立回复启动分配全新 `threading.Event` 取消令牌（绝不再对旧令牌执行 `clear()`），保留退出中线程引用并在其完全结束前拒绝并发新起线程；在云端生成返回后、打开会话前及每段写入/提交前逐级复查取消/暂停信号，联动模式同步向下透传打招呼循环停止/暂停信号；
  3. **多段回复逐段人机验证（CAPTCHA）即时阻断（`boss_electron.py` / `electron_auto_reply.py`）**：将 `safety_check_fn` 与 `cancel_check_fn` 透传进入 `send_chat_reply_segments`，在每一段写入前、提交前及回执轮询期间实时检查 `detect_state()` 与异常锁存，一旦触发验证码或登录失效立即阻断后续所有段落并冻结。
- **P1 可靠性、防串岗、DPI、加密与退出安全根治（11 项）**：
  4. **中文/OCR 日期保留空格防退化今天 & 无年份 `02-29` 闰年推断（`coworker_progress.py` / `electron_greeting_loop.py`）**：归一化全角数字与标点，修正 OCR 间距规则绝不删除「日」与 `HH:MM` 之间的空格（同时兼容紧邻 `日05:20`）；带日期前缀却日历校验失败的残缺片段整段剥离并保守转人工复核（绝不残留 `HH:MM` 退化成今天）；非闰年遇到无年份 `02-29` / `2月29日` 自动回溯最近有效过去闰年（如 `2024-02-29`）；
  5. **175% 混合 DPI 确定性换算（`boss_electron.py`）**：彻底移除 `for ratio in (1.25, 1.5, 1.75...)` 盲猜枚举，统一依据目标显示器/窗口真实物理 DPI 与主屏 DPI 精确换算，坐标系无法确定或越界时直接拒绝该帧转人工复核，绝不将错裁区域送入 OCR；
  6. **简历浮层同姓防碰撞与异步节点防误放行（`boss_electron.py` / `electron_greeting_loop.py`）**：融合姓名、年龄/学历/工作年限槽位、公司/院校正文锚点与元素标识构造稳定签名，剥离 `刚刚活跃`/`在线` 等易变标签，并识别同一候选人异步追加 DOM 节点，杜绝误判为「下一位」或同姓撞车；
  7. **统一 BOSS UI 互斥所有权 & 联动返回刷新 UIA 卡片（`server.py` / `electron_greeting_loop.py` / `electron_auto_reply.py`）**：启动打招呼时无论是否勾选联动均先停止独立回复轮询并互斥拦截并发 `reply.start`/`reply.resume`，关键 UI 动作共用 `_boss_ui_lock`；联动切去「消息」再回「推荐」后立即重置 `_recommend_job_synced = False` 强制重验岗位下拉并立刻 `break` 跳出旧 `unseen` 卡片循环重抓新鲜 UIA 节点；
  8. **强制从当前简历起步岗位一致性核验 & 精确游标恢复（`server.py` / `electron_greeting_loop.py` / `HostingTab.tsx` / `ipc.ts`）**：启动前只读比对 BOSS 推荐页当前选中岗位与云端映射岗位（已绑定其他映射自动对齐词库，未绑定明确拦截防拿 A 岗词库打 B 岗人）；退出浮层恢复列表游标改用精确首行姓名 + 特征匹配首个/最近卡片，绝不子串扫到末尾误跳过中间候选人；
  9. **严禁回执超时假成功 & 已读失败会话防丢跟进（`boss_electron.py` / `electron_auto_reply.py`）**：彻底移除「输入框清空且超时即判成功」兜底，必须观察到同会话新增招聘者气泡才判 `sent`（未确认返回 `send_receipt_unconfirmed` 锁定该轮转人工核对防重发）；未读会话点开变已读后若云端生成瞬时失败，记入待重试集合于下一轮自动补检；
  10. **预览与未确认发送零云端入库污染（`cloud.py` / `electron_auto_reply.py`）**：拆分知识库生成与 `chats/ingest(sent)` / `unanswered-questions` 副作用（`defer_side_effects=True`），预览模式与发送失败/未确认回执一律 0 云端写入，仅在真实发送回执确认后提交；
  11. **自动轮询禁缺标题静默回退 & 原子 `(company_id, job_id)` 防跨企拼凑（`electron_auto_reply.py` / `cloud.py`）**：自动轮询（`allow_active_fallback=False`）遇到缺岗位标题或未映射岗位一律明确转人工，`cloud.py` 严格按同一映射原子解析 `(company_id, job_id)`，绝不从另一岗位的 `active_mapping` 拼凑 `company_id`；
  12. **强制起步先只读预检再停旧任务 & 告警清除协议统一（`server.py` / `electron_auto_reply.py` / `alertProtocol.ts` / `App.tsx` / `HudBarApp.tsx` / `alerts.rs`）**：强制启动先执行只读异常与岗位预检，遇真实 CAPTCHA 直接阻断且完整保留原暂停任务；前后端统一支持 `cleared_code` 与 `cleared_codes`，仅当非空精确命中当前告警码时才清除，彻底杜绝空码误抹真 CAPTCHA 横幅；
  13. **离线重传队列聊天 PII 落盘 DPAPI 加密（`platform_client.py`）**：对 `platform_retry_queue.json` 中的任务载荷（含 `chat_ingest`、`unanswered_question` 候选人姓名与原始对话）启用 Windows DPAPI 当前用户加密落盘，防止本地明文留存候选人隐私；
  14. **退出未确认回主屏禁关虚拟副屏 & 放宽退出超时（`server.py` / `lib.rs`）**：`prepare_exit_cleanup` 在 `needs_primary=True` 时必须确认 BOSS 已回到主屏才允许关闭 Parsec VDD（失败返回 `ok=False` 并保留副屏防丢窗）；Rust `system.prepare_exit` RPC 超时放宽至 `9s/10s` 并收紧内部线程 join 预算至 `1.8s`。
- **P2 同事沟通展示口径统一（1 项）**：
  15. **多记录一律取最新时间 & `168 小时` / 自然日边界对齐（`coworker_progress.py`）**：先完整解析全部有效记录并排序取最大时间再做阈值判定与文案生成（彻底消除记录顺序影响显示），并在第 7 自然日跨小时边界明确输出已满/未满小时数与 `7 天/168 小时` 口径，消除「7 天前，超过 7 天放行」自相矛盾文案。
- **发版升至 `0.0.1-beta.6`（严守 `beta` 专属发版铁律，`main` 零改动）**：
  - 全端统一升级版本为 **`0.0.1-beta.6`**（`app.manifest: 0.0.1.6`，`channel: "beta"`，`epoch: 2`），新增 `tests/test_beta6_codex_15_findings.py`、`apps/desktop/tests/beta6_codex_15_findings.test.ts` 与 Rust 告警清除单测。

### `v0.0.1-beta.5` — `2026-12-11`（深度对齐原版招呼/回复闭环 Skill：根治同事沟通 >7 天误判、修复副屏混合 DPI 裁剪与防卡死同一候选人、打通独立/联动自动回复闭环、新增双「强制从当前开始」实操入口）
- **根治同事沟通超过 7 天（如 `2026-08-15 05:20`，118 天前）仍被误判为「`7_days` 内，自动跳过」（`engine/coworker_progress.py` / `engine/adapters/boss_electron.py` / `engine/electron_greeting_loop.py` / `engine/hosting_sidecar/server.py`）**：
  - **严格时间解析优先级**：按 `YYYY-MM-DD HH:MM(:SS)`（兼容 `-`/`.`/`/`/`年月日`） > `YYYY-MM-DD` > `MM月DD日` / `MM-DD` > `今天/昨天/前天 [HH:MM]` 与 `刚刚/N分钟前/N小时前/N天前`（排除 `活跃`/`在线` 后缀） > 独立纯 `HH:MM`（仅当左侧无残缺日期前缀时才锚定为今天）递减消费匹配区间，彻底杜绝从 `2026-08-15 05:20` 中截出 `05:20` 当成今天、或把右侧栏 `刚刚活跃`/`今日活跃`/`我的沟通进度` 混入同事沟通记录；
  - **人类可读日期与天数决策文案**：全面消除生硬的 `7_days`，7 天内自动跳过明确输出 `同事 YYYY-MM-DD HH:MM（N 天前）已沟通，7 天内自动跳过`，超过 7 天放行则在运行日志与候选人评估明细同步记录 `同事上次沟通于 YYYY-MM-DD HH:MM（N 天前，超过 7 天放行）`；当「我的沟通进度」遮挡同事面板时自动点击切回「同事沟通进度」复读。
- **根治切至副屏（如 Parsec VDD 100% DPI vs 主屏 175% DPI）后连续刷「简历浮层显示已沟通过，自动跳过」（`engine/adapters/boss_electron.py` / `engine/electron_greeting_loop.py`）**：
  - **跨 DPI 浮层控件识别与实时坐标裁剪**：放宽 `extract_resume_overlay` 对 100% DPI 副屏下小尺寸（`16x16`/`20x20`）无名关闭 `×` 与翻页 `>`/`<` 图标控件的几何识别阈值（`8..120px` / `8..140px`，覆盖 `Group`/`Button`/`Hyperlink`/`Image`/`Text`）；`switch_display` 与 `capture_region_frame` 实时刷新 `GetWindowRect` 并自动归一化主副屏混合 DPI 缩放偏移，杜绝副屏负/高偏移坐标或 DPI 混算导致点偏和截空；
  - **防卡死同一候选人检测与显示器日志透明化**：打开新卡片前若残留旧浮层先验证关闭（含 `InvokePattern` 与零抢焦点 `WM_KEYDOWN VK_ESCAPE` 兜底），新浮层比对 `ResumeOverlay.identity_signature()` 发现与上一位候选人完全相同时自动关闭重试或安全中止（`overlay_stuck_same_candidate`），并在侧栏日志与决策明细全程打印 `[主屏]` / `[副屏]` 与脱敏候选人标识。
- **深度对齐 `boss-auto-reply` 与 `boss-recruiting` 打通自动回复双模式闭环（`engine/adapters/boss_electron.py` / `engine/electron_auto_reply.py` / `engine/electron_greeting_loop.py` / `engine/hosting_sidecar/server.py` / `ReplyTab.tsx` / `HostingTab.tsx`）**：
  - 新增 `BossElectronAdapter` 原生聊天能力：左侧「消息」未读红点读取（`read_unread_chat_badge`）、会话列表扫描与「未读」筛选恢复（`scan_chat_conversations`）、当前会话气泡/职位头/人工草稿几何与 DOM 双路径读取（`read_current_chat_dialog`）及三层零抢焦点输入框写入 + `InvokePattern` 优先发送校验（`send_chat_reply_segments`）；
  - 新增 `ElectronAutoReplyController`：支持**独立回复托管模式**（「回复」页一键启动高频轮询未读消息）与**打招呼+自动回复联动模式**（「托管」页默认勾选「同步启用自动回复」，在检测到未读红点 > 0、每处理 N 人及休息间隙自动穿插切至「消息」页回复未读候选人后再自动切回「推荐」页继续打招呼），调用云端公开轨 `/platform/api/v1/knowledge/query`（`channel="external"`, `include_internal=False`），无答案时发送待核实保底话术并上报未答问题单，全程实时推送 `[auto_reply]` 日志流与防重复轮次指纹。
- **新增双「强制从当前开始」实操入口（`server.py` / `sidecar.rs` / `ipc.ts` / `HostingTab.tsx` / `ReplyTab.tsx`）**：
  - **回复页新增 `强制从当前对话框开始回复`**（`reply.force_current_dialog`，支持直接发送与「预览」）：先自动清理残留非验证异常（如历史 `window_lost`），不切换会话、不要求未读红点，直接读取 BOSS 当前已打开聊天窗口内的候选人对话并结合映射岗位调用云端知识库生成回复发送；
  - **托管页新增 `强制从当前开始打招呼`**（`run.force_start_from_current_resume`）：自动清理残留异常与旧暂停状态（若遇真实人机验证 CAPTCHA 仍严格按红线立即冻结绝不绕过），不重置回推荐页顶部第 1 张卡片，直接从当前已打开的电子简历浮层（或当前滚动位置卡片）开始评估、打招呼并顺次推进 `下一位` 直至完成配额。
- **发版升至 `0.0.1-beta.5`（仅推送 `beta`，`main` 零改动）**：
  - 全端统一升级版本为 **`0.0.1-beta.5`**（`app.manifest: 0.0.1.5`，`channel: "beta"`, `epoch: 2`），Rust `sidecar.rs` 为两项强制起步 RPC 配置 120s 长超时预算，新增 `tests/test_beta5_coworker_display_reply_force.py` 与 `apps/desktop/tests/beta5_force_and_reply.test.ts`。

### `v0.0.1-beta.4` — `2026-12-11`（根治全员命中「同事沟通时间格式无法解析，保守转人工」+ 新增日志一键复制/导出与明细筛选 + 全端统一绿底白云彩图标套件）
- **P0 根治「同事沟通时间格式无法解析，保守转人工（`coworker_time_unreadable`）」（`engine/adapters/boss_electron.py` / `engine/coworker_progress.py` / `engine/electron_greeting_loop.py`）**：
  - **实机根因定位**：排查本地台账 `run_id=f5e8c4610cec437e8ddc21f2a6613f43` 及只读探测运行中的 BOSS Electron 电子简历浮层 UIA 树，确认每条同事沟通记录在 BOSS 右侧栏 `List -> ListItem` 中拆分为两个独立兄弟 `Text` 节点（节点 1 含 `向Ta发起沟通`，节点 2 仅为纯时间戳如 `2026-12-10 10:58`）；旧 `boss_electron.py` 按关键词过滤直接丢弃了纯时间戳节点，且 `electron_greeting_loop.py` 逐行匹配并将宽泛词「沟通过」判为不可读，导致 100% 命中 `coworker_time_unreadable`；
  - **结构化提取与兄弟节点配对**：`ResumeOverlay` 新增 `coworker_records_raw` / `coworker_list_scrollable` / `coworker_offscreen_records`，按 `List -> ListItem` 完整配对每条同事记录及其独立时间节点，并严格按 `同事沟通进度` 纵坐标范围提取右侧同事面板全部文本（含纯时间节点），排除「我的沟通进度」、栏目标题与牛人分析器等非同事文案；
  - **全格式与 WinRT OCR 时间解析**：`coworker_progress.py` 新增 `normalize_time_text()`、`extract_greeting_timestamps()`、`is_coworker_empty_text()` 与 `is_coworker_record_marker()`，完整覆盖 `刚刚`、`X分钟前`、`X小时前`、`今天/昨天/前天 [HH:MM]`、`X天前`、`X周前`、`X个月前`、`MM-DD`、`MM月DD日`、`YYYY-MM-DD`、`YYYY.MM.DD`、`YYYY/MM/DD`、`YYYY年MM月DD日` 以及带空格的 WinRT OCR 文本（如 `2 0 2 6 - 1 2 - 1 0 1 0 : 5 8`、`3 天 前`、`昨 天`），同时严格忽略薪资/年限区间（如 `5-8K`、`3-5年`）并在真正无法识别时保持保守转人工。
- **新增「日志一键复制」与「日志一键导出」及「招呼决策明细」范围切换与复制摘要（`error_reporter.py` / `server.py` / `logTools.ts` / `HostingTab.tsx` / `SettingsTab.tsx` / `GreetingTab.tsx` / `ipc.ts`）**：
  - Sidecar 新增 `logs.copy_text` 与 `logs.export` RPC，复用 `error_reporter.sanitize_text` 严格剥离 Token、密码、API Key、手机号、身份证、邮箱与非回环 IP，格式化为 `[时间] [模块] 内容` 并支持原子导出 UTF-8 `.log`（`boss-hosting-log-YYYYMMDD-HHMMSS.log`，优先写入桌面，不可写时回退日志目录）；
  - 在 `HostingTab`「实时阶段日志」头部与 `SettingsTab`「诊断与更新」区新增紧凑清晰的「复制日志」（含「已复制」2s 反馈）与「导出日志」（展示明确保存路径反馈）按钮；
  - 在 `GreetingTab`「自动招呼决策明细」顶部新增「仅看本次/今日 | 全部历史」轻量分段切换（默认优先展示本次/今日记录，由 `run.greeting_records(scope=...)` 支撑）与「复制摘要」一键复制按钮。
- **全端统一绿底白云彩图标套件（`apps/desktop/src-tauri/icons/` / `tray.rs` / `index.html` / `public/brand-cloud.svg` / `BrandCloudIcon.tsx` / `PlatformAuthGate.tsx` / `App.tsx`）**：
  - 依据登录窗品牌翡翠绿圆角底（`#0F9B82` → `#0D9488` → `#0F766E`）+ 居中白色线条云彩重新矢量光栅化生成抗锯齿高清套件：多分辨率 `icon.ico`（完整内嵌 `16/24/32/48/64/128/256px` 并针对 16/24/32px 托盘与任务栏加粗描边防发糊）、`32x32.png`、`128x128.png`、`128x128@2x.png`、`icon.png` 及前端 `public/brand-cloud.svg`；
  - `tray.rs` 显式挂载 `icons/32x32.png` 托盘图标，`index.html` favicon、登录窗标题栏与侧栏顶栏统一使用 `BrandCloudIcon`。
- **发版升至 `0.0.1-beta.4`（仅推送 `beta`，`main` 零改动）**：
  - 全端统一升级版本为 **`0.0.1-beta.4`**（`app.manifest: 0.0.1.4`，`channel: "beta"`，`epoch: 2`），新增 `tests/test_beta4_coworker_and_log_export.py` 与 `apps/desktop/tests/log_tools.test.ts`。

### `v0.0.1-beta.3` — `2026-12-11`（根治 9 人全落「转人工」与云端词库空表/污染、更新误报、主屏切屏边界、孤儿 Sidecar/PowerShell 通知署名，并重构 4 页签 + 主屏顶部悬浮看板条）
- **根治「实机托管 9/9 全落转人工（`viewed=9, sent=0, skipped=0, review=9`）」全链路缺陷（`powershell_host.py` / `windows_ocr.ps1` / `electron_greeting_loop.py` / `platform_client.py` / `overall_review.py`）**：
  - 查实实机台账 `run_audit` 8/9 落 `ocr_exception:CalledProcessError`、1/9 落 `coworker_time_unreadable`：
    1. **WinRT OCR 宿主根因**：`windows_ocr.ps1` 使用 `[Windows.Media.Ocr.OcrEngine, ..., ContentType=WindowsRuntime]`，PowerShell 7（`pwsh.exe`）已移除 WinRT 类型投影导致 100% 崩溃；新增 `powershell_host.winrt_command()` 显式固定使用 Windows PowerShell 5.1（`powershell.exe`），并在 `windows_ocr.ps1` 强制设置 UTF-8 控制台输出编码；
    2. **同事沟通时间格式扩展**：`parse_coworker_observation_from_overlay()` 新增对 BOSS 实机常见格式（`今天/昨天/前天 [HH:MM]`、`YYYY-MM-DD`、`YYYY/MM/DD`、`MM-DD [HH:MM]`、`MM月DD日`）的解析与保守时间锚定，消除误报 `coworker_time_unreadable`；
    3. **云端词库编译修复**：修复 `_compile_hr_compatible_markdown()` 过滤导入残留的开关词占位（如实机 `job_223` 中 `deduct_keywords: ["开"]` / `location_preferences: ["开"]` 污染全部简历扣分），并完整编译 `ab_groups`（`A1+B1/B2`）、`veto_keywords`、`communication_rate_min`、`location_preferences` 与 `ai_review.persona_prompt`；
    4. **AI 复盘原句容错与可追溯明细**：`overall_review.validate()` 兼容 OCR 换行造成的空白差异；`_ledger_record_candidate()` 同步写入结构化 `assessments` 判定明细与中文原因（`format_decision_reason_zh`），新增 `run.greeting_records` 与 `reply.records.list` RPC。
- **修复 Beta 更新误报与切回主屏边界 Bug（`config_provider.py` / `updater.py` / `boss_electron.py` / `server.py`）**：
  - `channel == "beta"` 客户端默认自动启用 `check_beta_updates=True`（尊重用户手动关闭）；`updater.check` 对缺少有效 `http(s)://` 下载地址的清单（含同主版本空包占位 `0.0.1`）一律判定 `has_update=False`（`reason=no_installable_asset`），彻底消除 `missing_download_url` 报错轰炸；
  - `switch_display(target="primary")` 在单屏环境下绝不返回 `no_secondary_display`，始终安全保证 BOSS 回到主屏并返回 `ok=True`。
- **杜绝孤儿 Sidecar、空闲态禁弹失联 Toast 及彻底消除 `Windows PowerShell` 通知署名（`sidecar.rs` / `server.py` / `anomaly_monitor.py` / `alerts.rs`）**：
  - Rust `sidecar.rs` 启动 Sidecar 时同步传入 `--parent-pid <rust_pid>`，Python `server.py` 启动 Win32 `OpenProcess(SYNCHRONIZE)` + `WaitForSingleObject` 守护线程，父进程退出立即停止 `AnomalyMonitor` 并自退出，与 Windows Job Object 形成双保险；
  - `AnomalyMonitor` 与 `SidecarServer` 在托管非运行态（idle/stopped）强制抑制 `WINDOW_LOST` 的 `send_toast` 与 `play_sound`，绝不再于空闲态弹 Toast 骚扰；
  - `alerts.rs` 彻底移除 `powershell.exe` Toast 子进程与 PowerShell AUMID，改由宿主进程直接调用 Win32 原生 `Shell_NotifyIconW`（`NIF_INFO`）发送应用自身署名通知。
- **重构 4 页签（`托管 / 招呼 / 回复 / 设置`）+ 主屏顶部悬浮看板条（`App.tsx` / `HostingTab.tsx` / `GreetingTab.tsx` / `ReplyTab.tsx` / `SettingsTab.tsx` / `HudBarApp.tsx` / `dock_geometry.rs` / `dock_manager.rs` / `lib.rs` / `tray.rs` / `tauri.conf.json`）**：
  - 顶部导航精确重构为 **`托管`、`招呼`、`回复`、`设置`**；
  - `托管`页新增 7 维托管统计网格、运行效率/阶段/词库状态条、最近 3 条候选人判断摘要及「切换到主屏顶部悬浮看板条」按钮；
  - `招呼`页内置「招呼设置 / 招呼记录」分段视图，支持按「全部 / 已招呼 / 已跳过 / 转人工」筛选并直接展示每条候选人的分值、命中词与可读中文原因；
  - `回复`页内置「回复设置 / 回复记录」分段视图，展示三轨 RAG 公开轨锁死状态、岗位自动回复开关、静默队列、人工接管列表与已发送自动回复明细；
  - `设置`页新增 Parsec VDD 虚拟副屏一键检测/安装入口及离线重传队列积压条数与手动补传按钮；
  - 新增 Tauri 2 置顶无边框透明窗口 `hud_bar`（`index.html?view=hud`，100%~200% DPI 严格主屏顶部居中定位）：切至副屏时自动展开、支持单屏主动开启、实时同步统计与红警异常状态、一键暂停/继续或切回主屏恢复侧栏，并在安全退出时自动隐藏清理；
  - 全端统一升级版本为 **`0.0.1-beta.3`**（`app.manifest: 0.0.1.3`，`channel: "beta"`，`epoch: 2`），补充 `tests/test_beta3_greeting_updater_display_sidecar.py`、`apps/desktop/tests/tabs_and_hud.test.ts` 与 Rust HUD/Parent-PID/Idle-Alert 单元测试。

### `v0.0.1-beta.2`（Wave 2-B）— `2026-12-11`（统一升版 `0.0.1-beta.2`、端云全链路只读健康核验与旧服务收敛清单）
- **全端统一递增至 `0.0.1-beta.2`（严守 `beta` 专属发版铁律，`main` 零改动）**：
  - 同步递增 `apps/desktop/package.json`、`apps/desktop/package-lock.json`、`apps/desktop/src-tauri/tauri.conf.json`、`apps/desktop/src-tauri/Cargo.toml`、`apps/desktop/src-tauri/app.manifest`（`0.0.1.2`）、`engine/version.json`（`version: "0.0.1-beta.2"`, `channel: "beta"`, `epoch: 2`）、`engine/updater.py` `APP_VERSION` 以及前端默认回退与预览 Mock 版本常量；
  - 将 `apps/desktop/tests/wordbook_notice.test.ts` 正式纳入 `npm test` 套件，并修复 `apps/desktop/src/lib/wordbookNotice.ts` 的 ESM `.ts` 扩展名导入以兼容 Node 24 原生 TypeScript 测试运行器；
  - 增强 `tests/test_recommend_navigation_and_models.py` 的 `test_beta_version_alignment` 断言，覆盖 `app.manifest` 四段版本号（`0.0.1.2`）与 `epoch == 2` 一致性校验。
- **端云全链路只读/安全连通核验（对接线上 `/platform/`，零真实发信/零绕过验证）**：
  - 实测 `GET /platform/api/v1/desktop/updates/latest`（`channel=beta&current_version=0.0.1-beta.1` 与 `channel=stable&current_version=0.0.1`），确认服务端已由数据库基线接管（`source=database`、`latest_version=0.0.1`）且与客户端双侧阻断历史 `v0.1.0`；
  - 实测确认 `%LOCALAPPDATA%\BossHostingDesktop\platform_retry_queue.json` 路径初始化就绪，并通过隔离临时目录验证离线入队落盘 → 新实例重载恢复 → 在线 `flush_retry_queue()` 成功补传清零闭环；
  - 实测确认 `engine/combined_reply/backend/scripts/cloud.py` 调用 `query_knowledge()` 硬锁 `channel="external"`、`include_internal=False`，且在服务端模拟返回 `internal` 来源时二次拦截并强制转人工（`action="manual"`, `blocked_internal_sources=1`）。
- **新增《旧服务收敛切换核对清单》（[docs/CONVERGENCE-CHECKLIST.md](CONVERGENCE-CHECKLIST.md)）**：
  - 系统整理旧 `/console/`、`/rag/`、`/dashboard/` 与 `kanban.agar-cabin.site` 迁移至统一 `/platform/` 前的逐项对账、观察期与回滚预案（不改动线上旧服务），并通过 `privacy_gate.py` 0 findings 校验。

### `beta`（Wave 1-B）— `2026-12-11`（桌面端可靠闭环补齐：平台断网重传队列落盘持久化 + 自动回复三轨 RAG 对外锁死与来源日志 + 云端词库版本变更提醒）
- **平台断网重传队列磁盘持久化与自动补传（`engine/state_paths.py` / `engine/platform_client.py` / `engine/hosting_sidecar/server.py`）**：
  - 在 `state_paths.py` 新增 `platform_retry_queue_path()`（`%LOCALAPPDATA%\BossHostingDesktop\platform_retry_queue.json`）与 `wordbook_versions_path()`，并支持通过构造函数参数注入隔离路径或 `in_memory=True` 模式；
  - `PlatformClient` 重传队列升级为原子写盘持久化（临时文件 + `fsync` + `os.replace`）：入队、出队成功、指数退避重入队均安全落盘；支持候选人、聊天、遥测、未答问题、昨日业绩与批量岗位映射全链路重启恢复与幂等补传；
  - 落盘前严格剥离/脱敏所有密码、Bearer Token、API Key 与 PEM 私钥；超限二进制大图（`original_image_bytes`/`highlighted_image_bytes` 及超体积图片资产）仅落盘结构化元数据，并强制约束最大条目数与单文件体积上限；
  - 启动初始化自动加载磁盘未补传任务；登录成功、自动登录、一键自检及 Sidecar 后台定时轮询任务均自动触发 `flush_retry_queue()` 补传，并新增 `platform.retry_queue.flush` RPC。
- **自动回复显式锁死三轨 RAG 对外公开参数与来源日志（`engine/platform_client.py` / `engine/combined_reply/backend/scripts/cloud.py`）**：
  - `PlatformClient.query_knowledge()` 与 `cloud.py` 自动回复链路显式透传并硬锁 `channel="external"`、`include_internal=False`（对外通道强制忽略内部文档，并对服务端意外返回的 `internal` 来源执行二次拦截转人工）；
  - 返回解析与运行日志（`boss_hosting.cloud_reply` 与 `performance_log` `platform.knowledge_query`）完整保留命中轨道类型（`job_core` / `supplemental_qa` / `reference_doc`），便于端云排查。
- **云端词库版本变更与草稿合并友好提醒（`engine/platform_client.py` / `engine/hosting_sidecar/server.py` / `apps/desktop/src/components/WordbookVersionNotice.tsx` / `apps/desktop/src/lib/wordbookNotice.ts` / `BossJobMappingPanel.tsx` / `CloudJobSelectorCard.tsx` / `app.css`）**：
  - 后端持久化记录各词库上次已见 `published_version` / `version_label`，在同步与拉取生效词库时准确返回 `version_changed`、`version_label`、`has_personal_override` 与 `has_newer_team_version`；
  - 前端侧栏新增轻量克制通知条「团队词库已更新至 vX.Y（若你有未提交个人草稿，可前往网页端合并）」，支持一键在浏览器跳转网页端词库管理或按版本关闭提醒；
  - 新增 Python 离线单测 `tests/test_retry_persist_rag_guard_lexicon.py` 与前端单测 `apps/desktop/tests/wordbook_notice.test.ts` 覆盖全链路。

### `v0.0.1-beta.1` — `2026-12-11`（根治「开始托管打招呼」秒退 `no_recommend_cards` + 同步 DeepSeek 官方现役模型名 + 确立 `beta` 专属发版铁律）
- **根治 `electron_greeting_loop` 2~4 秒秒退 `reason=no_recommend_cards`（`engine/adapters/boss_electron.py` / `engine/electron_greeting_loop.py` / `engine/hosting_sidecar/server.py`）**：
  - **实机 UIA 探针定位根因**：在 BOSS Electron v1.7.5（外挂并列 1895px @ 175% DPI 窄侧栏模式）下，左侧导航栏折叠为图标模式，其中「推荐」`Hyperlink` 的 `Name` 与 `Value(href)` 均为空字符串，导致旧 `extract_left_nav()` 返回 `nav_recommend=None`、`fetch_published_jobs()` 无法自动切回「推荐」页；同时 `ElectronGreetingLoop.run()` 启动前未强制导航至「推荐」页、未在顶部职位下拉切换映射岗位、也未等待 `recommend-list` 异步加载完成（实测切页后需 ~2.0s 才渲染 15 张牛人卡片），从而 2~4 秒即返回 0 张卡片秒退；
  - **修复窄侧栏 `extract_left_nav()` 结构定位**：保留文本/URL 精确匹配，并新增几何位置与 DOM 顺序结构兜底——精确定位位于 `nav_chat`（`/web/client/index`）与 `menu-geeksearch`（搜索）之间的「推荐」导航节点；
  - **新增 `ensure_recommend_page()` 强制导流与加载等待**：启动打招呼前（以及运行期发生页面偏离时）自动检查并点击左侧「推荐」，轮询等待 `/web/frame/recommend/`、`headerWrap` 与候选人卡片完成渲染；
  - **新增 `select_recommend_job()` 顶部映射岗位自动切换**：`run.start` 与 `hot_swap_profile` 将当前映射的 `boss_published_title` 传入 `LoopConfig.boss_job_title`，在「推荐」页顶部 `headerWrap` 下拉中自动比对并切换至对应在招岗位（兼容 `岗位名 _ 企业 _ 城市 薪资` 格式与已选中快速跳过），并等待牛人列表刷新；
  - **新增空卡片重试与清晰只读诊断日志**：首次 0 卡时执行可中断重试，仍无卡片时通过 `diagnose_recommend_page()` 输出当前模块、选中职位、文档数、按钮/招呼按钮数与空态提示，杜绝含糊 `no_recommend_cards`。
- **同步 DeepSeek 官方现役模型名（`engine/llm_client.py` / `engine/config_provider.py` / `engine/platform_client.py` / `engine/hosting_sidecar/server.py` / 前端 `App.tsx`、`SettingsTab.tsx`、`ipc.ts`）**：
  - 全仓库默认模型统一升级为 `deepseek-flash`（原 `deepseek-chat`），高级推理模型同步为 `deepseek-v4-pro`（原 `deepseek-reasoner`），并在加载/配置/请求链路内置向后兼容别名映射，老旧配置文件无需手动迁移即可自动平滑升级。
- **确立 `beta` 专属发版铁律并升版至 `0.0.1-beta.1`**：
  - 将「日常修复与更新仅发 `beta` 分支并每次递增 `beta` 号，严禁擅自动 `main` 主线」写入 `AGENTS.md` 强制红线；
  - 同步升级 `package.json`、`tauri.conf.json`、`Cargo.toml`、`app.manifest`（`0.0.1.1`）、`engine/version.json`、`engine/updater.py` `APP_VERSION` 为 `0.0.1-beta.1`，修复版本徽章重复拼接 `-beta` 问题并增强 Rust `updater.rs` 预发布号比较逻辑；
  - 新增 `tests/test_recommend_navigation_and_models.py` 覆盖窄侧栏导航、非推荐页切推荐页、延迟渲染等待、映射职位切换、诊断日志与 DeepSeek 模型兼容测试。

### `v0.0.1` — `2026-12-11`（实机四项极简化改版与副屏/窗口失联根治：极简登录窗 + 窗口失联自愈 + 托盘主副屏切换 + 副屏只检不切与退出自动关闭虚拟副屏）
- **极简独立登录窗与网页端注册超链接（`PlatformAuthGate.tsx` / `authLinks.ts` / `index.html` / `tauri.conf.json` / `lib.rs` / `app.css` / `dock_geometry.rs`）**：
  - 窗口标题栏与宿主窗口标题统一精确为 **`招呼托管平台桌面端`**（旁保留 `v0.0.1` 徽章与最小化/关闭按钮），系统托盘 tooltip 同步更新；
  - 彻底移除大云朵图标、大标题「登录招聘一体化平台」、副标题解释以及应用内「账号登录 / 账号注册」Tab 与注册表单；
  - 默认展开视图按紧凑顺序仅保留：`登录账号 *`、`登录密码 *`（含显隐眼睛）、同一行左侧「注册账号」超链接（调用 Rust `open_external_url` 经 Win32 `ShellExecuteW` 在系统默认浏览器打开 `<platformBaseUrl>/?tab=register`）+ 右侧默认勾选「记住密码」、「立即登录」主按钮、默认收起的「高级设置」折叠开关；
  - 展开「高级设置」收纳全部 4 项：平台服务器地址、默认勾选「自动登录」、默认勾选「登录时打开 BOSS」、DPAPI 加密保护说明与「本机离线模式」入口；紧凑自适应高度，175% DPI 下 0 滚动条、0 裁切。
- **根治主屏仍误报「窗口失联」Bug 与离屏自动拉回（`boss_electron.py` / `anomaly_monitor.py` / `server.py` / `dock_geometry.rs` / `dock_manager.rs` / `alerts.rs` / `App.tsx`）**：
  - 升级 Python 与 Rust 实时顶级窗口枚举与主窗排序，优先锁定标题含「BOSS直聘」的真实可见非最小化业务主窗，绝不被旧 HWND 或 Chromium 辅助窗口误导；
  - 启动与运行期若检测到 BOSS 坐标停留在已断开副屏/屏幕外区域，自动安全拉回主屏工作区；
  - `AnomalyMonitor.inspect_once()` 在确认 BOSS 主窗已可见且未最小化时自动清零过期 `window_lost` 告警并推送清除通知至前端（同时继续严格锁存人机验证等高危告警）；
  - `system.recall_boss` 每次重新实时枚举 HWND、拉回主屏并立即清零过期 `window_lost`；空闲态点击「我已完成验证，继续托管」经 `anomaly.status(inspect=True, clear_if_resolved=True)` 真正复查并解除已恢复的告警。
- **系统托盘新增「切到主屏 / 切到副屏」（`tray.rs` / `dock_manager.rs`）**：
  - 托盘右键菜单新增「切到主屏」「切到副屏」，点击后后台调用 `run.switch_display` 并触发 `dock.signal_reconcile()` 同步侧栏跟随；无副屏时弹出友好 Windows 通知与非阻塞提示，绝不静默卡死。
- **虚拟副屏只检不切 + 应用退出先切主屏再关虚拟副屏（`virtual_display.py` / `server.py` / `HostingTab.tsx` / `lib.rs` / `sidecar.rs` / `dock_manager.rs`）**：
  - `display.install_virtual_display` 与 `system.self_check` 仅安装/启用并检测副屏就绪，彻底移除自动把 BOSS 切往副屏的动作；
  - 新增 `virtual_display.close_virtual_display_only()`、`system.prepare_exit` RPC 及 Rust `run_exit_cleanup()`，覆盖窗口关闭按钮、托盘安全退出、`WindowEvent::CloseRequested`、`RunEvent::ExitRequested` 与 `RunEvent::Exit`：带超时保护严格按序执行 ① 将 BOSS 与本应用安全切回主屏工作区 → ② 仅关闭虚拟副屏（绝不影响物理副屏，未启用时安全跳过）→ ③ 优雅结束 Sidecar；
  - 补充前端 `auth_gate.test.ts`、Python `test_window_lost_vdd_exit.py` 及 Rust 托盘/退出/离屏/URL 校验单元测试。

### `v0.0.1` — `2026-12-11`（实机反馈三项精准修复：独立登录窗零裁切无滚动条、耗时 RPC 超时升至 120s、岗位与业绩严格仅检开放中岗位）
- **修复独立登录窗 175% DPI 底部裁切与竖向滚动条（`PlatformAuthGate.tsx` / `app.css` / `dock_geometry.rs` / `dock_manager.rs`）**：
  - 精确测量独立登录壳体完整渲染高度（自定义标题栏 + `flex-shrink: 0` 表单主体 `scrollHeight` + padding + 边框）并增加 `+22px` 安全余量；在未超出工作区 `work_area.height - 48` 前强制 `overflow-y: hidden`，仅受限于极矮屏幕时才启用 `.platform-gate--scrollable`；
  - 修复挂载时 `lastHeightRef` 竞态去重导致实际视口仍偏矮的问题，同步监听 `ResizeObserver`、`window.resize` 与 `document.fonts.ready`；
  - Rust 侧使用 `GetDpiForWindow` 校准当前窗口 DPI、对高 DPI 物理像素高度采用 `ceil` 向上取整并补偿 Win32 非客户区差值，确保 100%~200% DPI 下「账号登录 / 账号注册 / 展开高级服务器 / 错误提示」底部 footer 完整显示且绝不出现竖向滚动条。
- **放宽耗时 UIA 与环境自检 RPC 超时至 120s（`sidecar.rs` / `ipc.ts` / `HostingTab.tsx` / `server.py`）**：
  - 在 Rust `sidecar.rs` 中新增 `rpc_timeout_for_method()`，将 `system.self_check`、`boss.fetch_published_jobs`、`boss.fetch_daily_performance`、`boss.sync_yesterday_performance`、`display.install_virtual_display`、`display.verify_switch`、`updater.download`、`updater.check` 超时由 30s 提升至 **120s（2 分钟）**，其余轻量控制 RPC 维持 30s 灵敏响应；
  - 在托管页自检/拉取/业绩同步/副屏安装加载态增加清晰内联进度提示条（「正在自检与同步岗位（最多 2 分钟）...」），并补充 Rust 单元测试。
- **岗位检查与昨日业绩严格仅检查「开放中」岗位（`boss_electron.py` / `server.py` / `test_boss_scraper_and_performance.py`）**：
  - 新增 `is_closed_job_title()` 与 `is_open_boss_job()` 统一过滤规则，彻底跳过标题含 `(关闭)`、`（关闭）`、`[关闭]`、`【关闭】`、`已关闭`、`已下线` 或以 `关闭` 结尾的所有已关闭岗位，以及 `待开放`、`已关闭`、`审核未通过`、`审核中` 等非开放状态岗位；
  - 在 BOSS「职位」页抓取时优先点击状态筛选栏中的「开放中」页签；在「数据」页「全部职位」下拉及昨日单岗业绩采集时直接跳过所有关闭岗位，不再浪费时间逐岗点击，显著加快自检速度；补充专项单测覆盖真实关闭标题与混合状态筛选场景。
- **实机 175% DPI `orca computer` QA 闭环修复（`lib.rs` / `dock_manager.rs` / `dock_geometry.rs` / `alerts.rs` / `sidecar.rs` / `tray.rs` / `ipc.ts`）**：
  - 修复 Tauri 2 事件名规范问题：Tauri 2 拒绝事件名中包含 `.`（点号），导致 `event.boss_window` / `event.run_state` / `event.health_alert` 等后端推送被静默丢弃；统一通过 `tauri_event_name()` 映射为合法冒号格式 `event:boss_window` / `event:run_state` / `event:reply_queue` / `event:log` / `event:health_alert` / `event:update_status`，确保外部移动/缩放/还原 BOSS 窗口时前端实时同步渲染状态；
  - 修复退出联合伪全屏退回小窗时状态机未保留当前展开/收起态的问题，补充 Rust 单测锁定闭环。

### `v0.0.1` — `2026-12-11`（175% DPI 实机四项深度修复：收起态最大化无黑边、精准岗位卡片与指标抓取、昨日业绩自动采集上报与极简托管页）
- **修复收起态最大化 BOSS 右侧大黑边（`tauri.conf.json` / `lib.rs` / `dock_geometry.rs` / `dock_manager.rs` / `app.css`）**：
  - 将 `tauri.conf.json` 最小窗口尺寸放宽至 `minWidth: 8 / minHeight: 80`，并在启动、退出独立登录窗、进入收起态前显式调用 `set_min_size(PhysicalSize(8, 80))`，避免 Windows `WM_GETMINMAXINFO` 截断窄条宽度；
  - 在 `dock_geometry.rs` 中修复「收起态（`DockedStrip`）下最大化 BOSS」切入联合伪全屏的状态流转：保留收起态（`pseudo_fullscreen_collapsed = true`），BOSS 分配 `[work.left, work.top, work.right - 10*scale, work.bottom]`（175% DPI 下占 2542px / 99.3% 屏宽），侧栏精准停靠 `[work.right - 10*scale, work.top, work.right, work.bottom]`（18px 窄条）；
  - 在 `dock_manager.rs` `apply_placement` 中新增 `SetWindowPos` 后实测宽度核查，若系统 `SM_CXMINTRACK` 仍夹宽则以 `SWP_NOSENDCHANGING` 强刷目标窄条尺寸，同时约束 `.edge-strip` 最大宽度防止瞬时铺满深色背景；补充 175% DPI 收起态最大化、展开态最大化后再收起及 `minWidth` 校验 Rust 单测。
- **重构 BOSS 岗位抓取与实时指标上报（`boss_electron.py` / `platform_client.py` / `server.py`）**：
  - 修复原抓取遗漏 `CT_HYPERLINK` 标题并误抓外层推广横幅（「想要更多优先曝光机会吗？」「去加曝光」「+ 发布职位」「搜索职位名称」「全部职位类型」）及第二行企业副标题的问题；
  - 优先结构化解析「职位」页最内层职位卡片：精准提取第一行岗位标题（去除末尾「集」「竞」角标）、第二行企业/城市/薪资副标题、状态（`开放中` / `待开放` / `已关闭`）与三项实时指标（`看过我` `viewed_me_count`、`沟通过` `chatted_count`、`感兴趣` `interested_count`），并支持切换「数据」页读取右上角「全部职位」下拉做补全与去重融合；
  - 在 `platform.confirm_mapping`（`POST /api/v1/mappings/daily` / `/mappings`）与批量同步（`POST /api/v1/mappings/batch`）中一并实时上报 `boss_job_status`、`boss_city`、`boss_salary`、`viewed_me_count`、`chatted_count`、`interested_count`。
- **新增 BOSS「数据」页昨日业绩自动采集与云端上报闭环（`boss_electron.py` / `platform_client.py` / `server.py` / `state_paths.py`）**：
  - 支持自动进入左侧「数据」页 →「数据概览」日期下拉选择前一天（`回查YYYY-MM-DD`），采集「全部职位」汇总 8 项指标（`我看过`、`看过我`、`我打招呼`、`牛人新招呼`、`我沟通`、`收获简历`、`交换电话微信`、`接受面试`）并容错遍历右上角「全部职位」下拉采集单岗位维度（慢/异常岗位跳过不阻塞全局汇总）；
  - 新增 `POST /api/v1/performance/daily/ingest` 幂等上报与离线重试队列、`boss.sync_yesterday_performance` / `boss.performance_sync_status` RPC 及本地按日去重缓存，在「一键自检」与「拉取岗位」时自动执行并提供「重采昨日业绩」手动刷新按钮。
- **精简托管页：移除冗余「云端岗位快速切换」卡片并打磨映射控制中心（`HostingTab.tsx` / `BossJobMappingPanel.tsx` / `App.tsx` / `ipc.ts` / `types/ipc.ts` / `app.css`）**：
  - 彻底从托管页移除冗余的 `CloudJobSelectorCard`；
  - 升级 `BossJobMappingPanel` 为托管页唯一岗位映射与目标控制中心：每条卡片清晰展示岗位标题 + 状态标签（`开放中`/`待开放`）+ 实时数据小标（`看过我 · 沟通过 · 感兴趣`）+ 拼音首字母搜索企业/岗位下拉 + `词库 vN · RAG 就绪` 标签 + 「设为当前打招呼目标」单选高亮 + 「自动回复」开关，并在底部提供极简一行「昨日业绩同步状态条 + 重采按钮」。

### `v0.0.1` — `2026-12-11`（实机反馈全量修复：登录窗动态高度与任务栏可见、175% DPI 联合伪全屏、BOSS 岗位拉取签名修复与顶栏细节）
- **175% 高 DPI 外挂对齐与原生 Win32 联合伪全屏（`dock_geometry.rs` / `dock_manager.rs` / `App.tsx` / `app.css`）**：
  - 引入 `FrameInsets`（`GetWindowRect - DWMWA_EXTENDED_FRAME_BOUNDS`）精确补偿 Win11 隐形阴影边框，全链路纯物理像素计算，消除 175% DPI 偏移与遮挡；
  - 小窗模式彻底移除右边界 clamp 与向左回推逻辑，侧栏严格贴齐 BOSS 可见右外缘且允许超出屏幕右边缘，绝不遮挡 BOSS 内容；
  - 实现纯 Win32 零注入「联合伪全屏」：BOSS 最大化/铺满工作区时自动 `SW_RESTORE` + DWM 补偿并列排版（展开 `380 * scale` 与 BOSS 严丝合缝铺满 `work_area`；收起时 10px 黑色长条精准贴齐 `work_area.right` 且 BOSS 同步拓宽占满剩余屏幕；悬停/点击细条实时恢复并列；手动拖拽/改变 BOSS 尺寸平滑退出）；
  - 补充 175% DPI（`2560x1600`, `dpi=168`）全套 Rust 几何与状态机单元测试，并将主侧栏右上角收起按钮图标由 `>` 调整为 `<`。
- **独立登录窗紧凑动态高度、星号对齐与 Windows 任务栏可见（`PlatformAuthGate.tsx` / `ErrorReportModal.tsx` / `lib.rs` / `tray.rs` / `tauri.conf.json`）**：
  - 移除 `.auth-footer` 多余 `margin-top: auto` 撑开留白，通过 `ResizeObserver` + `resize_standalone_auth_window` 紧贴内容动态增高/收缩（初始居中、展开/收起保持稳定顶左锚点）；
  - 统一「登录账号 *」「登录密码 *」「花名册姓名 *」「问题简述 *」的 `.field-label__text` 内联排版，星号紧贴文字；
  - 启动及独立登录窗/退出登录返回登录窗/最小化前强制调用 `set_skip_taskbar(false)` 与 `WS_EX_APPWINDOW`（先隐后显刷新任务栏项），确保 Windows 任务栏稳定可见与最小化还原；切入外挂侧栏后恢复 `set_skip_taskbar(true)`。
- **修复 `BossElectronAdapter.discover_documents()` 参数错误与登录拉起 BOSS 刷新（`boss_electron.py` / `sidecar.rs` / `App.tsx`）**：
  - 修正 `fetch_published_jobs()` 两处误传 `ax_timeout_s` 为标准 `timeout_s`，补充真实实例化 `BossElectronAdapter`（含 `job/list` 直接读取、`nav_jobs` 跳转轮询与 `SidecarServer` 端到端 `boss.fetch_published_jobs` / `system.self_check`）的非纯 mock 单测；
  - 完善 Rust/Python 对 `C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe` 及目录树扫描发现逻辑；修复 Sidecar 局部 `event.boss_window` 通知覆写前端 `BossWindowEvent` 的问题，启动 BOSS 后主动触发多轮 Rust 磁吸刷新。
- **主侧栏顶栏单行不折行（`App.tsx` / `app.css`）**：
  - 为 `.brand-title` 添加 `white-space: nowrap; flex-shrink: 0`，精简版本徽章为 `v0.0.1`（Beta 通道显示 `v0.0.1-beta`）并紧凑化顶栏间距。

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
