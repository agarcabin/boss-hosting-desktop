- **v1.6.0 stable release closure**: release manifests, frontend fallbacks, and version-alignment assertions are synchronized at `1.6.0`; engine channel is `stable`. NSIS custom-protocol and portable runtime mappings were verified for local packaging.`r`n# 招呼托管桌面端（Boss Hosting Desktop）项目实时说明书

> **维护规则**：依据根目录 [AGENTS.md](../AGENTS.md)，每次代码改动合入前**必须同步更新本文件**，确保架构目录、当前版本能力、待办与倒序变更记录始终与代码一致。

### 1.6.33 · Windows x64 预发布版

- 简历采集批量读取弹窗，位图简历跳过未执行文本读取后的重复检查。点击使用实时控件，保留账号、候选人、岗位、额度和发送回执核验。
- OCR 后台预热推理，慢采集日志细分截图、核验和识别时间。处理记录区分卡片定位失败和简历评分。
- 正式更新通道使用平台，纯回复待机蓝色、处理时绿色。待在目标电脑验证普通简历的 20 秒目标。

### 1.6.33 · 悬浮看板

- 悬浮看板收起和展开时，浮光仅在已完成的绿色进度块内移动，每 10 秒一次。未完成区域保持原色。

### 2026-12-24 · 1.6.32 stable Windows x64 正式版

- BOSS 自绘年龄条缺少 UIA 数字时，在内存中识别年龄行并按回读数值修正滑块。实机分步验证可读回 19–49，整轮自动流程尚未完成实测。
- 回复后返回推荐页，核对窗口、岗位、配置和实时筛选数字。匹配则沿用，变动或无法确认时重新筛选。数字相同不能识别手动等量替换的条件。
- 悬浮窗收起与展开时，浮光每 10 秒扫过整条轨道。暂停、完成或系统要求减少动态效果时停用。

### 2026-12-24 · 1.6.31 stable Windows x64 正式版

- 登录时自动拉起 BOSS，已打开但被遮挡的窗口前置一次。新启动的客户端在 15 秒内首次可见时消费前置请求，已在前台则直接结束，后续轮询与切换工作台不重复激活。
- 按岗位年龄配置识别筛选面板双滑块，优先使用 UIA RangeValue。自绘滑轨按可见的起始年龄和不限标签定位，分步调整并回读。无法确认时保留列表卡片复核，不记录为同步成功。
- 托管页及悬浮看板按本轮已完成招呼数展示进度。初始绿条占 6%，达到目标时填满，运行中每 10 秒扫光一次，暂停、完成或系统要求减少动态效果时停用扫光。

### 2026-12-24 · 1.6.30 stable 本机安装版

- 推荐页按配置滚动查找学历与薪资待遇，重读选中状态。薪资未确认时保留未同步状态并记录具体原因。面板薪资档位与卡片期望薪资上下限分别配置。
- 新增的列表跳过记录保留所有未满足条件、卡片值和岗位范围，沿用首个原因码。旧记录不推测缺失值。
- 设置页的重置新手教程按钮移入问题反馈卡片，位于提交异常反馈下方。

- **本机快测版**：`v1.6.1-beta.1`（`beta`，纪元 2；本机快编覆盖安装，未打包、未动 `main`、未打 tag）。
- **本地正式候选**：`v1.6.0`（通道 `stable`，纪元 `epoch: 2`），保留指定 main 和 beta 的完整历史，待 Windows 制品验证。
- **发布分支**：`beta`（日常迭代与修复唯一发布分支，版本号每次 `+1`） / `main`（正式版通道 `stable`，仅老板明确手动指令发正式版时才动）
- **本地集成**：从通过 CI 的 `46f2675` 合并 `4a3f625`，保留双方提交历史。集成人员操作计数、当前会话昨日八项业绩与短时断网隔离，并保留 Windows 便携恢复和侧车启动编码修复。
- **P0/P1 修复集成**：基于正式候选 `2967e7b`，在独立集成分支纳入招呼、遥测与 UI 导航、自动回复修复。
- **更新日期**：`2026-12-24`
- **本地交付包**：`1.6.29` Windows x64 NSIS，已校验宿主与内核。未发布到 GitHub。

### 2026-12-20 CI 安装包门禁验证
- Windows workflow 已在分支 `agarcabin/fix-startup-engine-mismatch` 完成 Python、privacy gate、前端与 Rust 校验。发布阶段继续校验 engine，排除上游 CPython 标准库样例文本，避免把 runtime 文档误报为项目隐私发现。

### 2026-12-20 启动安装配对校验修复
- 桌面宿主启动前固定以 `current_exe` 所在目录作为安装根目录，检查 `.portable-update` 中断标记、`engine/version.json`、内置 Python 与宿主构建时绑定的托管内核源文件摘要。`--verify-installed-pair` 复用同一链路，避免覆盖安装后旧宿主、旧 sidecar 或快捷方式工作目录造成误判。
- NSIS 发布配置把经过隐私门禁的 `engine/` 与独立 Python runtime 一起写入安装目录，并增加 bundled sidecar 健康检查脚本，覆盖宿主版本、发布通道、epoch、状态目录隔离与 named pipe RPC。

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
│       ├── package.json                # 前端依赖与脚本（beta: v1.6.0）
│       ├── src/
│       │   ├── main.tsx                # React 入口（路由 `?view=hud` 顶部悬浮看板条 / 主侧栏，挂载 ErrorBoundary）
│       │   ├── App.tsx                 # 全局状态编排、独立登录窗/磁吸侧栏切换、4 页签（托管/招呼/回复/设置）与悬浮条联动
│       │   ├── components/
│       │   │   ├── PlatformAuthGate.tsx    # 极简独立居中登录窗（标题「招呼托管平台桌面端」、外部网页注册链接、折叠高级设置）
│       │   │   ├── CollapsibleCard.tsx     # 全桌面端统一可折叠大标题卡片组件（可控 CSS 过渡、折叠态摘要胶囊）
│       │   │   ├── HostingTab.tsx          # 流程化托管（严格三阶段渐进展开：仅自检→仅岗位映射→看板+判断摘要；顶部常显待确认回执一键解除卡片）
│       │   │   ├── PendingReceiptCard.tsx  # 打招呼结果待确认温和中文确认卡片（双按钮一键确认已发出/清除未发出并解除阻断）
│       │   │   ├── GreetingQuotaField.tsx  # 当前岗位今日剩余/已完成/每日总目标（0–500）读写，以及未知招呼回执的人工核对入口
│       │   │   ├── GreetingTab.tsx         # 「招呼」主标签（招呼设置：云端词库/离线模式；招呼记录：点击候选人打开带红绿关键词高亮的截图简历弹窗）
│       │   │   ├── ResumeScreenshotModal.tsx # 截图简历预览弹窗（本地 WebP > 云端 COS > 结构化回退、红绿矢量高亮层、显隐开关与缩放）
│       │   │   ├── BrandCloudIcon.tsx      # 统一绿底白云彩品牌矢量徽标组件（与图标套件、托盘与 favicon 一致）
│       │   │   ├── HudBarApp.tsx           # 主屏顶部悬浮看板条（贴顶 7px 自动缩边细线 + 左侧三色状态指示 + 鼠标悬停展开交互胶囊）
│       │   │   ├── BossJobMappingPanel.tsx # 托管页核心：BOSS 在招岗位 + 实时指标 ⇄ 云端企业/岗位映射、目标切换与昨日业绩状态条
│       │   │   ├── CloudJobSelectorCard.tsx# 词库页云端企业/岗位快捷选择与实时词库状态
│       │   │   ├── SearchableSelect.tsx    # 离线支持汉字/全拼/拼音首字母搜索的下拉框
│       │   │   ├── ReplyTab.tsx            # 「回复」主标签（可折叠「跟进回复」卡片、顶部自动回复控制中心、「强制从当前对话框开始回复」+预览、点击候选人打开完整聊天记录弹窗）
│       │   │   ├── ReplyConversationModal.tsx # 候选人完整聊天记录微信气泡弹窗（本地多源+云端合并去重、托管/人工回复标签、已交换信息与一键预览红绿标注简历截图）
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
│       │   │   ├── phaseLabel.ts           # 阶段/暂停原因纯中文映射器（剥离 window_lost 等蛇形英文状态码）
│       │   │   ├── windowLostNotify.ts     # 窗口失联系统提醒状态跃迁去重器（单次提醒、恢复后自动重置）
│       │   │   ├── dockSync.ts             # 外挂侧栏首次接入 BOSS 固定态三层同源同步（单向镜像 host -> React/localStorage，杜绝旧 pinned=false 回写覆盖）
│       │   │   ├── authLinks.ts            # 外部网页端注册链接构造（`/?tab=register`）与登录窗标题常量
│       │   │   ├── wordbookNotice.ts       # 词库版本升级提醒判定与安全网页端词库链接构造
│       │   │   ├── friendlyError.ts        # 面向无计算机基础 HR 的错误提示翻译器（剥离 RPC timeout / Sidecar / IPC 等技术英文）
│       │   │   ├── hostingSchedule.ts      # 定时运行多时段校验、默认时段构造与纯中文状态摘要
│       │   │   ├── ipc.ts                  # Tauri invoke / Sidecar RPC 桥接 + 浏览器预览 Mock（含定时运行、清空转人工提醒、日志复制/导出与记录范围筛选）
│       │   │   ├── logTools.ts             # 前端运行日志/招呼明细脱敏格式化与剪贴板工具
│       │   │   ├── selfCheckQueue.ts       # 一键自检动画为先、实际为辅步进队列与 9 项有序状态机
│       │   │   ├── recordPolling.ts / useRecordPage.ts # 招呼与回复记录共用轮询、失效保护与手动重试
│       │   │   ├── recordMeta.ts           # 招呼/回复记录姓名状态、历史缺失提示与聊天关联标签格式化
│       │   │   ├── pinyin.ts               # 离线拼音全拼/首字母索引与匹配算法
│       │   │   └── pinyinData.ts           # 内置离线汉字拼音字典
│       │   ├── types/ipc.ts                # 前后端 IPC/RPC 完整 TypeScript 类型契约
│       │   └── styles/app.css              # 极简扁平桌面设计系统样式表（含 HUD 悬浮条与记录明细样式）
│       ├── tests/
│       │   ├── auth_gate.test.ts           # 极简登录窗文案与外部注册 URL 单元测试
│       │   ├── wordbook_notice.test.ts     # 云端词库版本变更提醒与安全链接前端单元测试
│       │   ├── tabs_and_hud.test.ts        # 4 页签顺序、分段记录视图与顶部悬浮看板条配置单测
│       │   ├── beta13_hud_and_reply_ui.test.ts # 0.3.1-beta.13 顶部缩边悬浮条三色状态、托管/人工回复改名与已交换信息契约单测
│       │   ├── beta14_first_launch_dock_sync.test.ts # 0.3.1-beta.14 首次启动 BOSS 全屏固定三层同步与登录窗隔离前端单测
│       │   ├── beta15_ui_polish_and_metrics.test.ts  # 0.3.1-beta.15 去技术标注、窗口失联提醒、顶栏状态点、极简折叠卡与看板统计口径前端单测
│       │   ├── beta16_schedule_and_clear_reminders.test.ts # 0.3.1-beta.16 多时段定时运行、全站转人工清空提醒按钮与无技术标注回归单测
│       │   ├── beta17_ui_and_selfcheck.test.ts # 0.3.1-beta.17 合并运行看板、定时运行移至岗位映射、去技术化、设置页问题反馈与 1s 自检首项前端单测
│       │   ├── beta18_reply_modal_and_meta.test.ts # 0.3.1-beta.18 回复完整聊天记录弹窗、组合键去误标与简历截图联动前端单测
│       │   ├── beta20_hud_window_lost_and_receipt.test.ts # 0.3.1-beta.20 悬浮窗 DPI 渲染、窗口丢失开关与回执汉化前端单测
│       │   ├── beta21_pending_receipt_and_error_modal.test.ts # 0.3.1-beta.21 待确认回执卡片、问题反馈弹窗去英文码、设置页全收起与托管页三阶段渐进展开前端单测
│       │   ├── beta23_hr_summary_metrics_and_drag.test.ts # 0.3.1-beta.23 10 条招呼+回复融合总控摘要、全端默认本次、分环节实时 +1 与岗位 Pointer Events 拖拽排序前端单测
│       │   ├── log_tools.test.ts           # 日志脱敏复制/导出格式化、明细摘要与全端图标统一单测
│       │   ├── beta5_force_and_reply.test.ts # 双「强制从当前开始」入口、自动回复控制中心与 RPC 超时契约单测
│       │   ├── beta6_codex_15_findings.test.ts # 0.0.1-beta.6 告警清除防误抹、强制起步岗位对齐与退出超时前端单测
│       │   ├── greeting_quota_contract.test.ts # 按岗位每日额度字段挂载、IPC 契约与浏览器只读预览单测
│       │   ├── item92_record_metadata.test.ts  # item 92 记录姓名/历史缺失提示与聊天关联状态前端单测
│       │   └── pinyin.test.ts              # 拼音匹配与搜索过滤前端单元测试
│       └── src-tauri/                      # Rust 宿主进程
│           ├── Cargo.toml                  # Rust 依赖与版本（beta: v1.6.0）
│           ├── tauri.conf.json             # Tauri 2 窗口（含 `hud_bar` 置顶悬浮条）/安全 CSP/NSIS 打包配置（beta: v1.6.0）
│           ├── app.manifest                # Windows PerMonitorV2 DPI 与清单（beta: 0.3.1.25）
│           └── src/
│               ├── lib.rs                  # Tauri 命令导出、HostInfo、`hud_bar` 控制与安全退出
│               ├── hud_bar.rs              # 顶部悬浮条自动缩边状态机、Win32 光标命中轮询与红警临时弹开控制
│               ├── dock_manager.rs         # BOSS 窗口外部伴生磁吸、独立登录窗与 `hud_bar` 主屏顶部定位
│               ├── fetch_overlay.rs        # 拉取 BOSS 岗位时的原生 Win32 半透明自适应遮罩（点击穿透/不抢焦/慢→加速→慢三段 S 型进度条/强制清理）
│               ├── dock_geometry.rs        # 外挂左/右、全屏内嵌、顶部悬浮条与 DPI 坐标计算
│               ├── sidecar.rs              # Named Pipe（当前用户 SID DACL）+ Job Object + `--parent-pid` 双保险守护
│               ├── single_instance.rs      # 单实例与旧版进程互斥冲突检测
│               ├── alerts.rs               # 原生 Win32 `Shell_NotifyIconW` 桌面提醒（零 PowerShell 署名）与音频告警
│               ├── tray.rs                 # 系统托盘菜单、主副屏切换与 `hud_bar` 自动联动
│               └── updater.rs              # Rust 侧 Ed25519 + SHA-256 校验与防 v0.1.0 回退 semver 校验
├── engine/                             # Python 3.12 托管内核（stdlib 优先，适配便携版内置 runtime）
│   ├── version.json                    # 版本 1.6.1-beta.1、通道 beta、纪元 epoch=2
│   ├── job_paging.py                   # BOSS 岗位列表翻页读取策略（顶部起读、自适应 settle、稳定身份去重、触底/停滞/时限/上限终止），一键自检与独立拉取岗位共用
│   ├── hosting_schedule.py             # 多时段定时运行持久化配置、时间窗评估、跨时段模式切换与手动停止防反手重启状态机
│   ├── manual_reminders.py             # 按账号持久化转人工/待接管提醒清空水位线（不删除历史归档与云端记录）
│   ├── hosting_sidecar/
│   │   ├── server.py                   # JSON-RPC 2.0 服务端、自检、更新、错误上报、自动回复与强制当前起点调度
│   │   └── protocol.py                 # NDJSON 协议编解码与 Windows Named Pipe 安全封装
│   ├── platform_client.py              # 云端 /platform/ 客户端、内存会话、DPAPI 登录偏好与离线重试队列
│   ├── chat_archive.py                 # D06 独立逐气泡归档、DPAPI 加密出队和逐条确认
│   ├── resume_parser.py                # 电子简历结构化字段、OCR 原文、规则结果与解析置信度
│   ├── resume_ocr.py                   # 双引擎本地 OCR（进程常驻内存 RapidOCR 优先 + Windows WinRT OCR 自动互补兜底）
│   ├── resume_image.py                 # 本机 OCR 临时 PNG 与永久人才池 WebP 内存编码
│   ├── updater.py                      # 双通道自动更新、防 v0.1.0 回退、SHA-256 校验与便携版热替换脚本
│   ├── portable_beta22.py              # 从安装外校验旧版碎片、保存完整快照并恢复或迁移 beta.22
│   ├── error_reporter.py               # 严格脱敏错误上报器与持久化离线重试队列
│   ├── adapters/boss_electron.py       # BOSS Electron Win32 UIA3 自动化（多 DPI 副屏安全裁剪、会话行岗位标题解析、BOSS 自身错误弹窗只读识别、会话切换校验与幂等唤醒）
│   ├── virtual_display.py              # Parsec VDD 虚拟副屏自动安装、启用与检测
│   ├── electron_greeting_loop.py       # 推荐牛人自动筛选与打招呼主循环（支持当前简历强制起步、防卡同一候选人与自动回复穿插）
│   ├── electron_auto_reply.py          # 原生 BOSS Electron 自动回复控制器（独立高频轮询 + 打招呼联动穿插 + 当前对话框强制回复 + 全量聊天归档 + 三阶梯自动交换）
│   ├── followup_reply.py               # 跟进回复引擎（左侧会话列表自动回顶与多页翻页、跨页去重、置顶防误截断、[送达]零点击跳过+对话内二次兜底、[已读]跟进与结束语跳过、招呼后与每日定时调度）
│   ├── anomaly_monitor.py              # 页面异常、人机验证、登录失效、BOSS 自身错误弹窗、黑屏监控与强制冻结
│   ├── llm_client.py                   # AI 复盘客户端、PII 脱敏、数据围栏与 401/402/403 熔断
│   ├── config_provider.py              # 非敏感配置（含 check_beta_updates）与 DPAPI 凭据隔离
│   ├── secrets_dpapi.py                # Windows DPAPI 加密存储与掩码工具
│   ├── state_paths.py                  # %LOCALAPPDATA%\BossHostingDesktop 隔离状态路径
│   ├── greeting_quotas.py              # 按账号与岗位保存目标及本地自然日招呼回执
│   ├── operation_counts.py             # 已确认招呼和回复按平台人员累计，SQLite 仅存操作标识、人员摘要和类型
│   ├── current_performance.py          # 维护当前会话租约与昨日整份快照的顺序
│   ├── ledger.py                       # SQLite 运行台账与统计
│   └── combined_reply/                 # 自动回复、静默队列与 RAG 问答子模块
├── scripts/
│   ├── stage-windows-sidecar.ps1       # 暂存 NSIS 与便携包共用的内置 Python、依赖和引擎
│   ├── test-windows-packages.ps1       # 在 Windows CI 中核对安装包与便携包的文件布局
│   ├── test-bundled-sidecar.ps1        # 用隔离状态目录检查内置 Sidecar 启动与版本 RPC
│   └── privacy_gate.py                 # 零凭据/零 PII/零内网私密路径门禁扫描脚本
├── tests/                              # Python 离线单元测试集（45+ 测试文件；含 test_beta24_zero_focus_ime.py 零抢焦输入法保护回归与 test_structured_resume_telemetry.py 简历解析/复核 WebP/7 天清理）
└── docs/
    ├── PROJECT-STATUS.md               # 本文件（实时项目说明书）
    ├── CONVERGENCE-CHECKLIST.md        # 旧服务（/console、/rag、/dashboard、kanban）收敛至 /platform/ 核对清单
    ├── PLAN.md                         # 初始总体架构与分阶段设计方案
    └── GATE0-ELECTRON-SELECTORS.md     # BOSS Electron UIA3 控件树探测基准
```

---

## 二、当前能力与双分支发版现状

### 1. 版本与双分支发版体系
- **同通道版本同步**。本机快测版的应用与内核统一为 `1.6.1-beta.1`，Windows 清单为 `1.6.1.1`，设置页显示完整版本与通道。
- **双分支策略**：
  - `main`：正式版稳定通道（`stable`），Windows CI 自动产出 `BossHostingDesktop-Setup-0.3.0-x64.exe`、`BossHostingDesktop-0.3.0-win64-portable.zip`、`.sha256` 校验文件及 `release-manifest.json`（含 `epoch: 2`）；
  - `beta`：测试版通道（`beta`），Windows CI 自动嵌入 `channel: "beta"` 并产出 `boss-hosting-desktop-windows-x64-beta` 测试包；
  - 非 `main` 分支手动运行打包验证时，预发布版本使用 `beta` 通道，与包内 Sidecar 的版本推断一致；
  - beta.23 分支 CI 的规范便携包随附中文恢复说明，另有独立手工分发候选制品。手工整包复用规范 ZIP 字节，工具包抽取已有入口及依赖，候选清单绑定构建提交与完整文件摘要。`beta` 分支打包须通过 Windows 隔离实包回归，候选装配须回读五件资产验证绑定。
  - 手动调度正式集成分支或推送 `main` 可验证并上传 Windows 制品。只有推送 `v*` 标签会执行 GitHub Release 步骤。带预发布后缀的版本标记为 Pre-release。
  - `0.3.0 stable` 打包须通过原有 Windows NSIS 和便携冒烟，以及旧包拆分恢复、长路径续跑、固定路径升级、错配拒绝和隔离侧车的实包回归。

### 2. 自动更新闭环与防历史 `v0.1.0` 回退保护

- 已发布 beta.22 的内置升级入口遇到引擎锁可能拆散旧目录。固定路径安装使用独立恢复工具和官方发行包。恢复工具使用 Windows 扩展路径读取旧包、保存快照并原子归档事务，支持含中文和空格的深目录。修复版脚本使用同卷原子重命名和旧组件摘要清单，成功后保留完整旧配对备份。操作说明见[便携版升级与恢复](BETA22-PORTABLE-RECOVERY.md)。
- **Beta 更新开关**：设置页新增「检测 Beta 版本更新」（`check_beta_updates`），默认不勾选（`false`），持久化保存在 `settings.json`。
- **后台非阻塞自动更新检查与准备**：`system.self_check` 在快检完成后于后台线程异步调用 `/platform/api/v1/desktop/updates/latest?channel=<stable|beta>&current_version=0.3.1-beta.25`（云端不可达时兜底查询 GitHub Releases API），不阻塞一键自检全绿与自动折叠流转，查到新版本后经 `event.update_status` 异步推送至前端。
- **关键防回退保护**：明确拦截历史预重置归档 `v0.1.0`（结合已知旧包 SHA-256、纪元截止时间 `2026-12-11T04:00:00Z` 与 `epoch >= 2` 校验），确保 `v0.0.1+` 绝不会误判旧 `v0.1.0` 为新版触发回退。
- **安全下载与热更新**。便携 Beta.21 及后续版本从官方发布校验文件取得 ZIP 的 SHA-256。脚本在隔离暂存目录检查文件清单和摘要，再运行暂存宿主的只读配对预检。预检通过后才获取安装锁并成对替换宿主与引擎，保留 `runtime/` 和引擎目录外的配置。替换或启动调用失败时恢复上一对文件。恢复受阻时保留备份及恢复说明，释放锁后可用同一脚本重试。安装版启动已校验的 NSIS 升级包。
- **Windows PowerShell 摘要兼容性**。应用脚本使用 .NET 流式计算 SHA-256，避免 Windows PowerShell 5.1 从 `pwsh` 继承模块路径时无法解析 `Get-FileHash`。暂存全量文件和安装卷上的宿主及引擎副本均须通过原有摘要比对。
- **便携重启位置回归**。测试对 PowerShell 记录的重启路径和预期安装位置执行严格的文件路径解析。Windows 长路径和 8.3 短路径解析到同一位置时通过。同名副本、其他位置的硬链接及缺失目标均被拒绝。
- **便携维护目录回归**。深目录快照、270 字符实包恢复和隔离侧车按文件系统目录身份核对位置。长名称与对应的 8.3 短名称可匹配，同名的不同目录仍会被识别为不同位置。
- **首次从 Beta.20 迁移**。按 [便携迁移手册](BETA21-PORTABLE-MIGRATION.md) 使用新版包中的 `engine/prepare_portable_migration.py`，确认旧运行时兼容并退出固定路径上的宿主和 Sidecar。Beta.20 生成的旧脚本可能在引擎复制受阻时留下错配文件。
- **宿主启动配对检查**。普通启动和 `--verify-installed-pair` 在初始化业务或 Sidecar 前检查恢复标记、运行时位置、引擎版本、通道和纪元，以及编译时绑定的第一方引擎文件摘要。两类 Windows 产物的打包测试都调用只读预检。

### 3. 错误报告上传闭环（对接 `POST /api/v1/error-reports`）
- **严格隐私脱敏**：`engine/error_reporter.py` 在入队和发送前剥离所有密码、Bearer Token、API Key（`sk-`/`rag_`/`ghp_`/`gho_`/`github_pat_`）、PEM 私钥、非回环 IP、手机号、身份证、邮箱、微信号、详细地址与简历全文。
- **全链路自动捕获 + 手动一键提交**：
  - 后端自动捕获：RPC 异常、Python 未捕获崩溃（`sys.excepthook` / `threading.excepthook`）、BOSS 岗位抓取异常、副屏安装/验证/切屏失败、人机验证冻结告警、自动更新失败；
  - 前端自动捕获与交互：`ErrorBoundary` 渲染崩溃兜底、`window.error` & `unhandledrejection` 拦截；侧栏顶栏、告警横幅、错误提示 Toast 与设置页均提供「提交错误报告」弹窗入口。
- **离线持久化重试队列**：离线或未登录时将已脱敏报告写入 `%LOCALAPPDATA%\BossHostingDesktop\error_reports_queue.json`，登录后、一键自检时或手动点击「补传离线报告」自动补传。

### 4. 核心业务能力
- **人员统计**。托管页显示当前拉呱人员的姓名、本机累计招呼次数和回复次数。平台地址和稳定人员 ID 确定归属，姓名来自本次登录。新操作在开始观察和收到成功回执时核对平台登录修订及 BOSS 工作台代次。一次完整回复计一次，多段回执、重复确认及切回原账号不会重复计数。统计表独立于候选人详情和姓名库。
- **当前会话昨日八项**。托管页显示北京时间昨日“全部职位”概览。每次采集可整份替换八项，未观测字段显示“未采集”，成功读到零显示 0。切号、掉线、租约到期或工作台来源变化时清空快照，重新采集后才能显示。只读状态和重采结果分别校验来源，上一会话的缓存、历史上传和离线重试均不能填充人员看板。
- **Beta.23 记录读取失败分类**。招呼、回复均在查询前后核验平台与 BOSS 原生账号。只有两次归属核验一致，页面才可展示记录数或空态。可见登录页、平台身份不可用、原生身份无法确认、账号变化、本地存储失败、宿主等待超时与 Sidecar 断连各有固定提示。未知异常仅显示通用重试提示。
- **Beta.23 原生账号控件范围**。扫描壳层和宿主时停在嵌入文档边界。独立识别的宿主仍可提供账号控件，内部业务页面中的同类控件无法为外层账号确权。
- **Beta.22 历史记录读取**。累计回复使用 SQLite 只读快照，查询前后均复核平台和 BOSS 原生账号。补名同时核对两类归属，每个请求使用一个姓名库只读快照。姓名库独占时跳过补名，仍返回可验证的原始记录，解锁后可在新请求中补名。宿主按完整 NDJSON 帧解码，保留跨管道分块的 UTF-8 姓名。
- **Beta.22 待人工归属与姓名核验**。旧待人工记录仅在显式归属匹配或历史引用能唯一核验账号时展示，回复记录页和待人工接口采用同一归属规则。旧记录 ID 与当前候选人、行内姓名或会话证据冲突时，使用可核验的当前姓名或留空。平台或原生账号切换时，记录页和托管候选人补名均清理上一账号的结果。
- **Beta.22 固定组合还原**。固定组合保留外部设置的普通窗位置。静止时优先在右侧放完整侧栏，右侧不足时使用两侧中余量较大的一侧。需要缩窄时可横向滚动到顶栏和导航，内容区保留纵向滚动。窗口移动和释放后的工作区纠偏沿用原有规则。
- **Beta.21 固定组合拖动**。拖动期间侧栏贴随 BOSS。松手后，固定组合按落点所在显示器的工作区纠偏，优先平移，必要时调整尺寸。系统贴靠和外部布局优先，未固定小窗继续外挂。
- **Beta.21 记录账号探测**。仅对匹配账号控件类名的节点读取实时可见性。隐藏控件不参与识别，可见身份冲突会拒绝读取。返回招呼和回复记录前继续复核平台及 BOSS 原生账号，切换范围或账号后丢弃迟到结果。
- **Beta.20 岗位额度编辑**。岗位卡区分岗位读取、映射待确认或保存中、额度读取和不可用状态。已明确绑定的卡片可编辑今日总目标，同名但未匹配的卡片提示核对映射。目标范围为 0–500，保存时保留今日完成数。
- **Beta.20 原生还原布局**。从原生最大化按钮或标题栏双击还原时，将 BOSS 与侧栏作为一组安放在工作区内。宿主保存最大化时的原生普通框，自己移动窗口后核对实际可见框，再更新普通框记录。外部布局修改了普通框时，即使布局宽度与联合布局完全相同，也保留外部位置。移动或缩放手势能跨越多次最大化采样；已还原窗口的旧事件和超过两秒的手势不会影响下一次还原。启动时已最大化的窗口继续等待系统过渡帧后的最终位置。
- **Beta.20 记录加载**。招呼和回复记录使用串行轮询，范围、页码或运行切换时忽略已失效的请求。读取失败显示重试入口，成功后恢复每 5 秒轮询。宿主对两条记录 RPC 使用 12 秒超时。Sidecar 限制原生账号探测为一个在途请求。记录读取可在单次探测的 3 秒预算内等待短时占用结束，然后发起独立观察，返回记录前再次核对账号归属。后台附带的账号读取遇到占用时快速退出。
- **Beta.19 消息正文与归档**。解析器按面板、列表和行保留控件归属，先排除联系人选择框、带其他会话或候选人标识的预览，以及正文内嵌的独立联系人记录。它优先读取绑定当前会话或明确标为聊天记录的列表。对于缺少标记的列表，使用可见位置、气泡及原生消息标识作进一步判断。来源仍有歧义时跳过本次正文和消息归档。列表无矩形时，用标题、编辑器和可见子项的位置定位正文，保留滚动到标题边缘的可见消息。
- **联系人姓名链接与日期分组**。联系人行缺少可访问名称时，行内姓名链接提供的外部身份仍约束同一行的预览。已确权消息中的资料链接和引用保留独立目标。同一聊天记录下的日期 List、Group 及其布局包装继承记录归属，按 UIA 树顺序归档。独立列表分别核验来源，来源并列且无法区分时跳过读取。
- **嵌套聊天记录容器**。同一聊天记录可能同时在外层区域和内层列表声明。沿唯一可见的布局子项逐层核对归属后，解析器使用同一个消息来源，保留平铺正文和跨日期正文的顺序。出现分叉、日期分组或消息行时结束这条包装链。
- **Beta.19 联系人集合的身份隔离**。读取当前姓名、候选人 ID 和会话 ID 时，解析器跳过独立联系人列表、菜单、树和表格及其子项。左侧选中行的文本和身份来自同一次子树读取。右侧集合内的选中项和左侧行内的嵌套集合均不能替代当前会话行。
- **Beta.19 分段回复与归档校验**。强制当前回复和独立监听使用启动本次操作时的平台会话版本。生成返回、写入草稿、点击发送及逐段回执时检查会话是否仍有效。切号再切回也会取消旧操作，保留已经确认提交的段落供核对。解析器从可见的右侧姓名字段读取各层包装下的显式会话 ID，分别核验控件自身与其姓名文本的归属，并排除正文、引用、隐藏控件、无关操作和其他面板。右侧多个 ID 或左右两侧 ID 冲突时，即使左侧选中行保持原 ID，也会停止回复并跳过冲突快照的气泡、会话元数据和姓名缓存。列表时钟或预览刷新时，经同一原生账号、选中候选人、消息前缀及新增回执验证，可继续后续段落。
- **Beta.19 独立复审修复**。知识检索在选取凭据时核对会话快照的平台归属，旧协议重试重新核对。托管摘要和事件按本次运行归属显示计数、岗位和词库，账号切换后仍可见托管控制状态。缺少原生会话 ID 时，逐段发送及回执核对左侧选中行和本轮消息，变化或无法核实时转人工。左右身份冲突时拒绝写入气泡、会话元数据和姓名。暂停期间失效的派发预留记为未发送，恢复后重新选定目标。登录掉线判定使用当前窗口内可见的登录文档，显式掉线和安全挑战仍触发告警。
- **Beta.19 运行与候选人身份**。额度授权后重新核对原生账号、候选人身份和招呼控件，再以新控件发起动作并核对同一候选人的回执。身份冲突撤销预留并记录人工复核。暂停或停止撤销预留，留下未发送记录，恢复后重新获取操作对象。自动回复在执行前重新核对原生会话与候选人身份。
- **Windows 安装包 Sidecar**。NSIS 和便携包共用已暂存的内置 Python、依赖和引擎。Windows CI 检查两类产物的目录布局，从产物内启动 Sidecar 并核对版本、无平台归属时两类记录 RPC 的拒绝响应，以及拒绝后的管道健康。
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
- **电子简历结构化上报与永久人才池 WebP 归档**：招呼循环对 `<canvas id="resume">` 直接走 `PrintWindow(PW_RENDERFULLCONTENT=2)` + 双引擎本地 OCR（常驻内存 RapidOCR 优先，缺包/异常/字段不全或未锚定时自动以 Windows WinRT OCR 互补兜底），以已确认身份的解析结果生成 `resume_profile_json` 并沿用 `POST /api/v1/telemetry/candidates/batch` 上报；凡身份核验通过的截屏简历均编码为 WebP（`resume.webp`，`image/webp`，`asset_purpose=talent_archive`，`retention_days=0` 永久保留，适配后端腾讯云 COS 对象存储）上传入人才池，身份未确认的采集绝不附带截图。缺失文本与经历保留空值。
- **D10 后台操作与输入保护**。主屏和已切换的副屏均优先使用 UIA 定位与原生控件动作。Windows 桌面共享焦点。会话行坐标和编辑器字符回退须确认 BOSS 已在前台、焦点目标明确、无可见输入法候选窗及近期用户输入。状态不明时暂缓，恢复前重读会话、草稿及风控。

- **昨日业绩采集（D01/D02 本地修复）**。桌面端复读左上日期控件和概览内容，确认刷新后才读取八项指标。按北京时间固定采集日期，跨午夜或校验失败时重新采集。支持扩展协议的平台可接收部分观测与失败状态。旧平台只接收八项均已确认的记录。

- **昨日业绩与人员操作隔离（#74）**。可观察的工作台切换或连续性丢失会清空昨日展示并废止旧采集与迟到操作回执。无原生账号 ID 时，可信账号控件文本仅在内存中以进程内带密钥摘要比较连续性。始终缺文本的工作台仍可正常采集；进程、窗口、控件、文本均不可区分的切号无法检测。人员计数仍由平台人员 ID 分隔，同人多号汇总并去重。租约到期后状态查询即时返回未采集。

---

## 三、当前待办与端云联调注意事项

**0.3.1-beta.25 本机快测**。消除副屏托管 15 秒触发 `focus_guard_yield_timeout`（`loop_paused reason=focus_guard_timeout`）双层根因并合入 `beta`：① **`engine/focus_guard.py`**：新增豆包输入法常驻悬浮状态条（DPI 归一化 `<=260x64` DIP 的 `OimeDirectUIWindow` 即时豁免）与通用状态栏类名过滤，并引入连续静止态追踪（同一 `(hwnd, rect)` 持续无变动超过 `4.0s` 自动解除阻塞），彻底消除常驻空闲输入法工具栏误判而保留真实候选框（`606x89`）保护；② **`engine/electron_greeting_loop.py`**：新增 `_is_zero_focus_background_mode()`（副屏运行或 `noactivate_window_scope` 后台模式），纯后台零抢焦托管不再因主屏打字或输入法可见等待 15 秒并暂停整个托管循环，仅需前台焦点兜底时才短时让行。全仓升至 `0.3.1-beta.25`（`app.manifest` `0.3.1.25`）。

**0.3.1-beta.24 本机快测**。根治副屏/后台自动回复打断主屏中文输入法焦点与组词态问题并同步合入 `beta`：① **真实运行日志取证与 `SetWinEventHook` + 10ms 轮询 + 豆包输入法实机逐步骤探针定位四重根因**——未加 `WS_EX_NOACTIVATE` 的相邻步骤 UIA `InvokePattern::Invoke()`（`_click_chat_row`、`_invoke_chat_submit`、`_click_uia_or_direct`、`open_chat_online_resume`）触发 Chromium `AXPlatformNodeWin` 激活窗口（`EVENT_SYSTEM_FOREGROUND` x3、`OimeDirectUIWindow` `EVENT_OBJECT_HIDE` + 主屏 `WM_IME_ENDCOMPOSITION`）；`beta.23` 方案 4 对后台失焦 `Chrome_RenderWidgetHostHWND` 投递 `WM_ACTIVATE(WA_ACTIVE)` 与冷态 `WM_LBUTTONDOWN` 绕过 `WM_MOUSEACTIVATE` 触发 `DesktopWindowTreeHostWin::Activate()` 抢焦；写入后 0ms 读回竞态（单次 `read_current_chat_dialog` 耗时 ~`578ms`）及 `WM_CHAR(0x0A)` 在 `contenteditable` 丢换行，导致 `0.28s` 后静默回退 `_chat_activate_on_write = True` -> `restore_foreground` + `editor.SetFocus()`；同时 `focus_guard.py` 未覆盖豆包输入法 `OimeDirectUIWindow` 且 `_match_group_chat_composer` 拒绝多行 `<br>`（`CT_CUSTOM = 50025`）子节点；② **双层 `WS_EX_NOACTIVATE` + `LegacyIAccessiblePattern` 零抢焦全链路闭环**：新增 `Win32BossBackend.noactivate_window_scope()` 同时保护顶层 `Chrome_WidgetWin_0` 与全部 `Chrome_RenderWidgetHostHWND` 渲染子窗，`write_chat_editor_direct(activate_window=False)` 优先走双层 `noactivate_window_scope` 下 `LegacyIAccessiblePattern.SetValue`（`10018`）-> `ValuePattern.SetValue`（`10002`）直写单行/多行中文草稿并点亮发送按钮（`PrintWindow` 青绿比 `0.001` -> `0.936`），`WM_CHAR` 兜底彻底移除后台 `WM_ACTIVATE(WA_ACTIVE)` 与冷态 `WM_LBUTTONDOWN`，`_send_chat_reply_segments_impl` 禁止在非 BOSS 前台或可见输入法组词态下升级 `_chat_activate_on_write = True`，相邻点击统一进入 `_noactivate_scope()` 并优先 `PAT_LEGACY`（`DoDefaultAction`），补齐 `focus_guard` 豆包/微信输入法候选窗识别与多行 `CT_CUSTOM`（`<br>`）编辑器识别；实机 `SetWinEventHook` 验证全程 `0` 次 `EVENT_SYSTEM_FOREGROUND`、`0` 次焦点抢占、`0` 次主屏输入法候选框消失或组词打断。

**0.3.1-beta.23 本机快测**。完成六项核心体验与底层稳定性升级并同步合入 `beta`：① **切回主屏 BOSS 前置与根治 Electron 右/底部黑边**：实机只读捕获 175% DPI 下 BOSS Electron（`Chrome_WidgetWin_0`）还原至 `(48, 32)` 再最大化时无边框 `WM_NCCALCSIZE` 将 `WS_CHILD` 原点负向偏移 `(-36, -20)`（`12 - 48 = -36`、`12 - 32 = -20`），而 Chromium GPU `ChildWindowWin::Resize` 传 `SWP_NOMOVE` 致使 `Intermediate D3D Window` 永久卡在 `(-36, -20)` 露出右/底部纯黑底色；双侧（Python `sync_chromium_window_frame` + Rust `sync_boss_chromium_render_surfaces`）消除恢复边距、补齐 `SWP_FRAMECHANGED`、自动将 `Intermediate D3D Window` / `Chrome_RenderWidgetHostHWND` 归零对齐至 `(0, 0, client_w, client_h)` 并强制 `RedrawWindow`，同时在切回主屏后安全卸载本进程虚拟副屏（绝不触碰物理外接屏）、等待 `WM_DISPLAYCHANGE` 稳定并将 BOSS 前置 + 伴生侧栏贴边同步；② **纯 Win32 零焦点后台回复输入落地**：定位旧链路 `editor.SetFocus()` 与 `CT_GROUP` 缺 `WM_ACTIVATE(WA_ACTIVE)/WM_SETFOCUS` 导致首轮空草稿后触发 `restore_foreground` 抢焦打断输入法的根因；经跨进程前台锁实测矩阵验证后，默认落地临时 `WS_EX_NOACTIVATE` + 仅消息投递 `WM_ACTIVATE(WA_ACTIVE)`/`WM_SETFOCUS` + 客户区点击 + UTF-16LE `WM_CHAR`（`\n` 映射 `0x0A`）零焦点输入路径，主窗口焦点与输入法 100% 零打断；③ **候选人判断摘要升级为 10 条招呼+回复融合总控记录**：按时间倒序融合招呼与回复/跟进/待接管/换微·换电·换简历记录，随 `本次/今日/累计` 口径联动，点击招呼项打开 `ResumeScreenshotModal`（默认勾选红绿关键词标注）、点击回复项打开 `ReplyConversationModal`；④ **全端默认选中「本次」**：`HostingTab`、`GreetingTab`、`ReplyTab` 冷启动、刷新与切号一律默认 `本次`，空态显示 `0` 与友好中文提示；⑤ **运行看板与悬浮看板分环节实时 `+1`**：初筛结束即 `列表判断 +1`（直跳同步 `已跳过 +1`）、打开简历成功即 `消耗查看次数 +1`、结果落盘即对应指标 `+1`、回复/接管落地即实时推送 `event.run_state`，SQLite `candidate_progress` 与 `assessments` 原子差额对账杜绝 `+2` 与 `-1` 回跳且中途终止准确留存已发生计数；⑥ **多岗位从上往下逐岗打满再切下一岗 + Pointer Events 拖拽排序**：移除单次 `sent` 轮询切岗，改为严格从上往下逐岗打满剩余目标或列表耗尽后再切下一岗；前端新增 `⋮⋮` 抓手 Pointer Events 拖拽排序并持久化 `platform_job_sort_order_json`，跨重启与重新拉取岗位保序（新岗位追加末尾）。

**0.3.1-beta.22 本机快测**。完成回复跟进两项核心修复并同步合入 `beta`：① **根治回复跟进左侧会话列表不翻页问题**：锁定三连根因——BOSS Electron 左侧虚拟会话列表默认不暴露 UIA `ScrollPattern`（导致 `_find_chat_conversation_list_scroller()` 返回 `None` 并在第一页后直接退出）、`scroll_chat_conversation_list()` 缺少后台 `WM_MOUSEWHEEL` 兜底且在到达 100% 时提前置 `at_end=True` 导致 `FollowUpController.run_once()` 跳过末页扫描；落地多策略左侧列表滚动闭环（`Win32BossBackend.scroll_render_point_wheel()` 严格限定左侧会话列表视口中心投递后台 `WM_MOUSEMOVE` + `WM_MOUSEWHEEL` 物理屏幕坐标、绝不误滚右侧聊天正文，`reset_chat_conversation_list_top()` 支持启动前回顶，`scroll_chat_conversation_list()` 按视口 65%–80% 步幅并支持无位移加大步长重试与 `ScrollItemPattern` 兜底），并在 `FollowUpController.run_once()` 实现跨页稳定指纹去重、排除顶部置顶会话干扰后的连续超出日期下界截断（支持 `today`/`yesterday`/`recent_3d`/`recent_7d`/`all`/自定义起止）、连续无新项/签名不变触底判定、最大页数与中途暂停/异常冻结检查以及面向 HR 的纯中文翻页进度；② **【送达】对话直接跳过（零点击 + 对话内二次兜底）**：`classify_chat_row_followup_state()` 与 `extract_chat_conversations()` 精确识别 `[送达]`/`【送达】`/独立状态标签（绝不误伤正文含「送达」的候选人消息），列表阶段零点击直接跳过（不点开、不补抓、不回复、不加微）并记入 `skipped`/`skipped_sent_unread` 与中文日志「跳过跟进：对方尚未查看（送达）」；`extract_current_chat_dialog()` 保留气泡 `delivery_status` 与 `last_recruiter_delivery_status`，在列表摘要截断导致点开会话后才发现我方最新气泡仍为「送达」时触发 `is_dialog_last_recruiter_message_delivered()` 二次兜底跳过且零发送；同步更新 `ReplyTab.tsx` 面向 HR 文案与统计芯片，新增 `tests/test_beta22_followup_scroll_and_skip_delivered.py`，全仓升至 `0.3.1-beta.22`（`app.manifest` `0.3.1.22`）。

**0.3.1-beta.21 本机快测**。完成四项核心体验与业务补齐并同步合入 `beta`：① **补齐「打招呼结果待确认」一键解除链路**：`engine/greeting_quotas.py` 新增 `list_pending()` / `resolve_pending()`，`engine/hosting_sidecar/server.py` 在 `system.health`、`run.status`、`event.run_state` 与新增 `run.pending_receipts` 中透传面向 HR 的待确认摘要（含发生时间、岗位名、零 PII），新增 `run.resolve_pending_receipt` RPC（支持 `sent` 记入配额与 `not_sent` 释放占位配额，同步清理挂起暂停态），并在 `run.start`/`run.resume` 冲突错误中附带结构化 `pending_receipts` 载荷；前端新增 `PendingReceiptCard.tsx`，固定置于托管页顶部内容流（绝不被折叠卡藏住、严禁放折叠卡标题栏）提供「已发出，记为已招呼」与「未发出，清除状态并继续」双按钮一键解除；② **修复问题反馈弹窗防原始英文码泄露**：`ErrorReportModal.tsx` 与 `App.tsx` 将报错条「反馈/上报」原始英文错误码（如 `greeting_receipt_pending`）静默收入 `context_json`，保持可见「补充说明（可选）」输入框干净无技术英文码；③ **跟进回复识别明确结束语后自动跳过**：`engine/followup_reply.py` 新增 `is_recruiter_closing_message()` / `is_closing_farewell_dialogue()`，仅当末尾有效消息为我方发出且末尾连续 1–2 条我方消息命中打扰告别类（`打扰您了`/`打扰了`/`不打扰您了` 等）、祝福告别类（`祝您工作顺利`/`祝好` 等）或婉拒收尾类（`暂不合适`/`年龄超出`/`有合适的再联系您` 等）时，在完成只读全量聊天记录归档上传后跳过发送跟进话术与加微请求并记录中文日志「跳过跟进：已礼貌结束沟通」，同时严格守护开场礼貌词（`打扰一下，方便发份简历吗`/`不好意思刚看到`/`抱歉久等了`）与候选人后续追问绝不误伤；④ **设置页默认全收起 + 托管页严格三阶段渐进展开**：`SettingsTab.tsx` 全部 8 张折叠卡片默认全收起（不恢复历史展开态）并统一「高级设置」外框样式；`HostingTab.tsx` 严格执行冷启仅展开第 1 项（`一键自检`）→ 自检全绿后仅展开第 2 项（`岗位映射填写`）→ 点击「开始托管」或接入运行态后展开第 3、4 项（`运行看板` + `候选人判断摘要`），用户随时可自由手点展开/收起。新增 `tests/test_beta21_pending_receipt_resolution.py`、`apps/desktop/tests/beta21_pending_receipt_and_error_modal.test.ts` 并扩展 `tests/test_reply_followup_engine.py`，全仓升至 `0.3.1-beta.21`（`app.manifest` `0.3.1.21`），同时安全备份并清理本机 `beta.19` 遗留的 1 条 `02:33:56` 卡住待确认令牌。

**0.3.1-beta.20 本机快测**。完成三项针对性根治与开关能力并同步合入 `beta`：① **根治 `greeting_receipt_pending` 与全链路中文映射**：通过只读核查 `%LOCALAPPDATA%\BossHostingDesktop\ledger.sqlite3` 与 `greeting-quotas.sqlite3` 锁定精确根因——配额托管分支在 `dispatch()`（Chromium UIA `DoDefaultAction`）因按钮点击触发 DOM 变更抛出瞬时 COM 异常时，直接 `raise _LoopHalt("greeting_receipt_pending")` 跳过 `_verify_greeting_receipt()` 与台账记录，叠加旧 `receipt_timeout_s=2.5s` 过短、未识别 `已沟通`/`已打招呼` 及浮层自动关闭后的唯一卡片翻转校验；修复为严格单次派发（绝不重发）+ 异常后仍核验真实回执 + 按钮质量评分避开 `点击祖先实体` + `focus_guard.self_input_scope()` 保护 + 延长回执轮询窗至 `5.0s` + 全链路脱敏诊断日志与前后端纯中文映射（零裸露 `greeting_receipt_pending`）；② **修复顶部悬浮窗（`HudBar`）175% 高 DPI 缩放与收起态渲染错位**：锁定四连根因（`tauri.conf.json` 旧 `minWidth=420/minHeight=40` 与 Win32 `SetWindowPos` 后未同步 Tauri/WebView2 客户区尺寸、无 `<=24px` 视口防穿帮守卫、`.hud-capsule__left` 缺少 `overflow: hidden` 导致 `待机中` 水平溢出覆盖 `查 0 招 0`、左侧状态与右侧 `tickerText` 重复输出 `待机中`）；全面重构 Rust/WebView2 物理像素尺寸同步、`HudBarApp` 视口高度守卫与文案去重、`app.css` `@media (max-height: 24px)` 兜底与零重叠单行 flex 布局（零 `transition: all`）；③ **设置页新增「BOSS 窗口丢失判断」开关（默认勾选）**：持久化 `boss_window_lost_check_enabled`（默认 `True`），关闭后立即清除已有 `window_lost` 告警横幅、跳过 `AnomalyMonitor` 与托管/回复/跟进循环中的 `window_lost`/`tray_hidden` 暂停与系统提醒，同时 100% 保持人机验证（`captcha`）、登录失效（`login_expired`）、频控限流（`rate_limited`）与 BOSS 原生错误弹窗冻结红线不受影响。新增 `tests/test_beta20_receipt_and_window_lost.py`、`apps/desktop/tests/beta20_hud_window_lost_and_receipt.test.ts` 与 `hud_bar.rs` 高 DPI 物理尺寸单测，全仓升至 `0.3.1-beta.20`（`app.manifest` `0.3.1.20`）。

**0.3.1-beta.19 本机快测**。通过运行中 BOSS Electron 实机只读 UIA 探测彻底定位并根治 `0.3.1-beta.18` 推荐页切岗误报 `target_job_not_in_dropdown`（`options=2 open_route=- elapsed=0s`）：① 锁定精确三连根因：`extract_recommend_header()` 按最大宽度且依赖 Chromium 全节点均返回 `True` 的 `_supports_invoke()` 误选中了 1652px 外层 `headerWrap` 容器（`act="点击祖先实体"`）而非内层 830px 真实岗位选择器（`act="点击"`）；叠加 `extract_recommend_job_dropdown_options()` 放开 `CT_GROUP`/`CT_TEXT` 并在展开前扫描到顶部客户关系提醒横幅与「去更新」按钮（恰好 2 项）及嵌套 `c-resume` 简历文档，导致 `dispatch_action()` 作用在外层容器静默空转后立刻把未展开前的 2 个横幅节点当作下拉选项短路跳过 `open_route`；且 `target_job_not_in_dropdown` 早退分支漏传 `open_route`/`option_route`/`elapsed_s`；② 在 `engine/adapters/boss_electron.py` 重构 `extract_recommend_header()` 为语义+显式点击+紧凑宽度评分（彻底排除 `点击祖先实体` 外层容器与横幅/子标签），加固 `extract_recommend_job_dropdown_options()` 跳过嵌套 `CT_DOCUMENT`（`c-resume`）、拒绝 `点击祖先实体`/裸 `CT_TEXT`/横幅提示并严格校验与选择器的水平对齐及宽高比，在 `select_recommend_job()` 新增展开前基线快照（`pre_open_noise_sigs` 绝不短路 `open_route`）、Escape 优先干净关闭与全链路诊断字段（含 `option_labels`），增强 `match_recommend_job_title()` 的全半角标点/空格/省略截断归一化；③ 在 `engine/electron_greeting_loop.py` 补全 `recommend_job_sync` / `recommend_job_sync_recovery` 的 `open_route`/`option_route`/`elapsed`/`option_labels` 日志。新增 `tests/test_beta19_recommend_job_switch.py`，全仓升至 `0.3.1-beta.19`（`app.manifest` `0.3.1.19`），完成 `--features custom-protocol` 本机快编覆盖安装与安装后核验。

**0.3.1-beta.18 本机快测**。完成回复明细完整聊天记录弹窗与三项 P0 根因彻底修复并合入 `beta`：① **回复明细点开查看完整聊天记录 + 根治「历史记录未含完整姓名/会话标识」误标**：查明 BOSS Electron 当前全部会话均走 `composite` 组合标识（无原生 `native_conversation_id`，`auto_sent_ledger` 136/136 含 `conv_id` 而 0/136 含 `conversation_key`），且旧 `_persist_sent_reply` 未落盘 `conversation_id`、`recordMeta.ts` 以 `!rec.conversation_key` 一刀切误标；新增 `reply.sqlite3::conversation_messages` 本地全量消息持久化、`ChatArchive.read_conversation_messages`、`platform_client.fetch_candidate_chat_history` 只读云端兜底与 `reply.conversation.detail` 多源合并去重 RPC，并在前端新增微信气泡式 `ReplyConversationModal.tsx`（支持从已回复与待人工卡片一键点开、展示已交换信息、联动默认红绿高亮的 `ResumeScreenshotModal`）；② **根治推荐页中途切岗卡死（`job_selector_dropdown_empty` → `recommend_job_mapping_mismatch`）**：定位 `extract_recommend_job_dropdown_options` 遍历文档未跳过 `recommend-list` 致 15 张候选人卡耗尽 `max_nodes=800` 截断下游下拉弹层、仅认 `CT_LIST_ITEM` 且未扫 `extra_roots` 门户容器，以及 `select_recommend_job` 在 `CT_GROUP` 上 `dispatch_action` 静默无异常却未弹开菜单时从不降级至混合 DPI 边界渲染点击；升级为跳过 `recommend-list` + 多控件类型/多文档扫描 + UIA Invoke → 混合 DPI 渲染点击 → 内部标题触发器三阶打开 + 切岗前置清理与点击未翻转兜底；③ **根治副屏切换永久死锁与最大化跨屏移动失败**：实机复现并定位 `engine/virtual_display.py::_session_lock = threading.Lock()` 非可重入锁在 `activate_virtual_display()` → `_Session.start()` → `_wait_monitor()` → `is_virtual_device()` → `_managed_virtual_devices()` 再次申请 `_session_lock` 造成的同线程永久自死锁（同步也堵塞 `_Session.release()`），以及 `boss_electron.py::move_window_to_monitor()` 对跨进程 Electron 最大化窗口发 `SW_RESTORE` 后未等待 `IsZoomed` 清除即 `SetWindowPos` 且落屏失败仍硬返回 `ok=True`；改为 `threading.RLock()`（实机验证 1.46s 激活并精确对齐 `2560x1600@175%`、2.17s 干净释放）、升级跨屏移动等待解除最大化 + 目标工作区居中复定位 + `SetWindowPlacement` 兜底 + 真实显示器核验，并修正 `tray.rs` 副屏状态同步。全仓升至 `0.3.1-beta.18`（`app.manifest` `0.3.1.18`）。

**0.3.1-beta.17 本机快测**。完成 P0 切副屏/30s 超时与历史记录无法读取双根治，并交付 5 项 HR 体验改造合入 `beta`：① **根治切副屏错误与 `schedule.config.save` 30s 超时**：定位 `SidecarServer.serve_connection()` 单线程串行分发、`_rpc_run_switch_display` 持 `_boss_ui_lock` 同步激活虚拟副屏且 Rust 超时仅 30s、`_rpc_schedule_config_save` 同步调 `check_hosting_schedule_tick()` 互锁以及 `2560x1600` 屏幕下 `_right_of_primary` 垂直偏移误回滚 4 项根因；改为 `ASYNC_RPC_METHODS` 后台线程并发分发（轻量 RPC 毫秒级响应绝不饿死）、虚拟副屏激活/对齐脱离 `_boss_ui_lock` 并放宽非重叠扩展屏判定、调度保存改事件异步唤醒、Rust/前端为 `run.switch_display` 授予 120s 预算并新增 `friendlyError.ts` 隐藏英文技术报错；② **根治招呼记录与回复记录读取不到**：除解除管道饿死外，修复前端 `recordsAccount=""` 初始化空串误触后端 `records_identity_changed` 导致轮询永久停滞，并修复 `scope="recent"` 选中 0 评估中断运行或重启后 `latest_run_id=None` 致空页的问题（同时默认切至「今日」视图，保留历史记录在清空提醒后可读）；③ **UI / 交互 / 去技术化 / 自检动画**：去除「第一步」「第二步」徽章、合并「托管操作」与「运行看板」为统一「运行看板」、将「定时运行」移至「岗位映射」底部「开始托管」正上方（不勾选即立即启动，勾选按时段启动或就绪等待）、顶栏移除「已吸附」与虫子图标并将「问题反馈」迁入设置页、全端清除面向 HR 的技术词、自检首项固定 1.0 秒「启动自检程序」并将 BOSS 遮罩进度条改为「慢 → 加速 → 慢」三段 S 型波动曲线。全仓升至 `0.3.1-beta.17`（`app.manifest` `0.3.1.17`）。

**0.3.1-beta.16 本机快测**。完成三项核心能力交付与线上根因修复并合入 `beta`：① **多时段定时运行**：新增 `engine/hosting_schedule.py`、`schedule.config.get` / `schedule.config.save` 与 Sidecar 后台 12 秒轻轮询调度器，在 `托管操作` 卡片启动/继续按钮正上方新增「定时运行」板块（总开关、`+ 添加时段`、多时段 `HH:MM–HH:MM`、`打招呼`/`回复` 复选框、非法校验与纯中文实时状态提示）；进入时段自动按配置模式启动、重叠时段逻辑或合并、跨时段平滑切换模式、离时段安全停止并记中文日志、尊重当日同段手动停止/暂停绝不反手重启、存在人机验证/窗口失联等冻结告警时绝不强启；② **全站转人工提醒一键「清空提醒」**：新增 `engine/manual_reminders.py` 与 `reminders.clear_manual(scope="all"|"greeting"|"reply")`，回复待接管通过 `handoffs.cleared_at` + 账号水位线持久化清空（不删聊天历史归档、后续新事件重置 `cleared_at=NULL` 正常再计数），招呼转人工通过账号清空水位线归零待处理提醒与顶部 `招呼` Tab 徽章（不删 `assessments` 历史与云端数据、重启保持已清空、新转人工事件自动再计入）；在 `HostingTab`（运行看板 + 摘要）、`GreetingTab`、`ReplyTab` 与 `HudBarApp` 统一提供「清空提醒」按钮（全放卡片内容区，严格遵守折叠卡标题栏极简规范）；③ **根治聊天页在线简历自动补录 `NameError` 与浮层无法自动关闭**：精确定位 `engine/adapters/boss_electron.py:6940`（`extract_chat_resume_overlay`）与 `:7080`（`open_chat_online_resume`）误调局部嵌套函数 `_bounds_available`（原仅定义于 `:14117` `_extract_chat_dialog_from_document` 内部）导致打开简历浮层后立即抛出 `NameError`，叠加 `finally` 二次调用 `extract_chat_resume_overlay` 再次抛错被静默吞掉、且 `close_chat_online_resume` 误调不存在的 `self.send_escape_key_to_renderer()`（应为 `self.backend.send_escape_key_to_renderer(hwnd)`）与 `open_chat_online_resume` 误调 `self.click_render_point_for_element` 的连环根因；提升 `_bounds_available` 为模块级函数，改造 `maybe_backfill_electronic_resume_on_exchange` 记录完整脱敏 `{type(exc).__name__}: {exc}` 并在 `finally` 无条件触发关闭，升级 `close_chat_online_resume()` 为三策略递增关闭（显式/右上角几何关闭按钮 UIA + 后台渲染点击 → 向全部渲染器含 OOP iframe 与顶层窗发后台 `VK_ESCAPE` → 重扫关闭按钮 + 安全空白遮罩点击）+ 每步关闭实效校验，并在 `open_chat_conversation()` 增加切换前置与失败重试期滞留简历浮层探测自救。全仓升至 `0.3.1-beta.16`（`app.manifest` `0.3.1.16`）。

**0.3.1-beta.15 本机快测**。完成五项界面体验、系统提醒与数据口径核心改进并合入 `beta`：① **全面去技术标注**：登录页 `DPAPI 已加密记住` → `已加密记住`、`本机加密保护 · 无明文落盘`；吸附栏去除 `（DPI xxx%）`；一键自检及各页面全面替换 `Win32 UIA3` / `PrintWindow` / `RAG` / `Parsec VDD` / `WebP` / `COS` / `DPAPI` / `RPC` / `OCR` / `JSON` 为招聘专员易懂的自然中文，并在前后端新增阶段/暂停原因翻译器（`lib/phaseLabel.ts` + `server.py::_phase_label`），杜绝界面暴露 `已暂停 (window_lost)` 等蛇形英文状态码（保留版本号、产品名及展开的诊断日志/导出日志/研发上报载荷）；② **窗口失联 Windows 系统提醒与单次去重闭环**：修复 `AnomalyMonitor` 先冻结运行再回调 `emit_health_alert` 导致 `is_hosting_active()` 误判清空 `send_toast` 的根因；在 Rust `alerts.rs` 新增 `AlertNotificationDeduper` 跨事件/IPC 单次去重与恢复重置机制，并加固 `Shell_NotifyIconW` 两段式 `NIM_ADD` + `NIM_MODIFY(NIIF_WARNING)`（移除静默吞错的 `NIIF_RESPECT_QUIET_TIME` 与 `HWND_MESSAGE` 隐患），新增 `notify_system_alert` / `clear_system_alert_state` Tauri 命令与前端 `WindowLostNotificationTracker` 联动，确保每次进入 `window_lost` 告警时必然触发一次 Windows 系统提醒、不随轮询刷屏、恢复后再次失联可再提醒；同步适配 `AnomalyAlertBanner` 窗口失联文案与「继续托管」按钮（保留人机验证零绕过红线文案）；③ **主侧边栏顶栏极简状态点**：移除主侧边栏顶栏左侧云朵 App 图标，仅保留清晰的 10px 红/黄/绿状态圆点 + `招呼托管`（登录窗/托盘/exe 图标保持不变）；④ **全站可折叠卡片标题栏极简化**：改造 `CollapsibleCard` 及托管/岗位映射/招呼/回复/设置/词库全部卡片，标题栏严格只保留 `[步骤徽章(如有)] + [icon] + [完整不截断大标题] + [右侧折叠箭头]`，将按钮、分段切换器与状态药丸全部迁入卡片内容区顶部工具条（`.card-body-toolbar`）；⑤ **消除运行看板统计歧义与后端口径修准**：运行看板顶部改为两列宽卡清晰展示「列表判断 x 次」与「消耗查看次数 x 次」，下方整齐排布「已招呼 / 已跳过 / 转人工 / 已回复 / 待接管」；修复 `server.py`（`_run_summary` / `_on_loop_progress` / `_compute_metrics_by_scope` / `_greeting_record_source`）与 `electron_greeting_loop.py` 中 `viewed` 与 `judged` 混算缺陷，确保 `本次 / 今日 / 累计` 三个维度下「列表判断」统计列表卡片评估总次数、「消耗查看次数」严格只统计实际点开电子简历浮层的次数（列表否决/年龄薪资筛选/已打招呼跳过绝不计入查看消耗）。全仓升至 `0.3.1-beta.15`（`app.manifest` `0.3.1.15`），完成全量定向门禁、`--features custom-protocol` 本机快编覆盖安装、配对/RapidOCR/隔离 Sidecar 与非破坏性实机核验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.14 本机快测**。完成两项核心体验升级并合入 `beta`：① **首次启动 BOSS 必全屏且外挂平台默认固定**：在 Rust `dock_geometry.rs` / `dock_manager.rs` 新增有界首次启动守卫 `BossFirstLaunchGuard`（`3.2s` 稳定观测窗、上限 4 次重试与 `250ms` 冷却防 Electron 冷启动回弹、遇用户交互手势或手动取消固定/收起立刻让权），覆盖桌面端主动唤起、冷启动/登录后首次接入及 BOSS 重启新 PID 全路径（最小化态先 `SW_RESTORE` 再于当前所在显示器执行 `SW_MAXIMIZE`，过滤无标题/工具窗，严禁强拉主屏），强制将侧边栏置为全屏内嵌固定展开（`pinned=true`、`collapsed=false`），并通过前端 `lib/dockSync.ts` + `App.tsx` 单向同源同步防止旧 `pinned=false` 覆盖 Rust，完整保留未登录居中独立登录窗（763×590）与顶部 7px 悬浮条/副屏不变量；② **仅同步虚拟副屏分辨率与 DPI 缩放为主屏一致，实体副屏零干涉**：在 `engine/virtual_display.py` 与 `engine/hosting_sidecar/server.py` 实现严格虚拟显示器识别（仅命中桌面端自管虚拟会话或 `Parsec Virtual Display` / `IddSampleDriver` / `Virtual Display Driver` / `MttVDD` / `SudoMaker` 等虚拟驱动且绝非主屏 `DISPLAY_DEVICE_PRIMARY_DEVICE` 才允许调参；所有实体/物理副屏与未知设备 100% 只读零干涉），在创建/启用/自检/切虚拟副屏时幂等对齐物理分辨率（缺精确项选最接近工作尺寸兜底）与 Windows DisplayConfig DPI 缩放（`GET_DPI_SCALE` / `SET_DPI_SCALE` 相对档位严格钳制 `[min, max]`），支持管理 `vdd_settings.xml` / `option.txt` 并保留兜底分辨率，API 异常安全降级并输出结构化状态日志与清晰区分文案。全仓升至 `0.3.1-beta.14`（`app.manifest` `0.3.1.14`），完成全量定向门禁、`--features custom-protocol` 本机快编覆盖安装、安装后配对/RapidOCR/隔离 Sidecar 与非破坏性实机核验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.13 本机快测**。完成八项需求改进及根因修复并合入 `beta`：① **根治双加微引导重复**：`WECHAT_INTENT_RE` 补全口语变体（`加个微`/`加微`/`加下微`/`加v`/`企微`/`v信`）并在分段/云端/跟进全链路执行幂等气泡内与跨气泡去重；② **口语化 HR 精简回复与顾虑追问去重**：收敛为 1–2 短气泡（上限 3、约 10–28 字）并去除连续重复顾虑追问；③ **回复来源精准区分与文案统一**：新增本地 SQLite `auto_sent_ledger` 持久记录托管已发分段，回填历史时自动归类 `auto_rag`/`auto_followup` 为「托管回复」、真实人工回复归类 `manual`/`manual_takeover` 为「人工回复」（候选人消息绝不误标 `manual_takeover`，保留「待人工」流程），前端统一渲染「托管回复 / 人工回复」；④ **已交换真实联系/简历信息提取与展示**：从聊天卡片/气泡提取并持久化 `exchanged_wechat`/`exchanged_phone`/`exchanged_resume`（SQLite `conversation_exchanges` + `ingest_chat` + RPC 透传），前端展示真实微信号/手机号/简历文件名，旧记录自动降级为布尔状态或「暂无」；⑤ **交换联系后电子简历云端查重与多页拼接回填**：触发微信/电话/简历交换时查询 `GET /api/v1/desktop/candidate-resume-status`（兼容 404 降级），缺失则自动打开在线简历执行多页拼接截屏、RapidOCR + 词库红绿高亮与 WebP 入库，并在 `finally` 中可靠关闭；⑥ **词库 `list_filters` 双阶段自动筛选**：阶段 1 在推荐页先清空旧筛选再勾选配置项（跳过年龄滑块、安全避让 VIP 弹窗/锁图标），阶段 2 在点开简历浮层前基于卡片年龄/期望薪资/VIP 性别做前置过滤；⑦ **顶部悬浮看板条贴顶 7px 自动缩边 + 左侧三色状态指示**：Rust `hud_bar.rs` + `dock_geometry.rs` 实现非悬停时原生窗口贴顶缩为 7px 细线（零遮挡浏览器/Orca 标签栏）、鼠标移入平滑展开且支持异常红警短暂弹开，左侧以绿（`running`）/黄（`paused`/`idle`）/红（`error`/`frozen`/`captcha` 或严重告警）实时映射状态；⑧ **根治副屏 30s 简历浮层卡顿（`overlay_stuck_same_candidate`）**：修复 175%/100% 混合 DPI 及负虚拟桌面 X/Y 坐标映射、多渲染器/停靠 HWND 后台点击与 `VK_ESCAPE` 关闭、`dismiss_resume_overlay_fallback` 窗口矩形容错、负 Y 坐标浮层提取及延迟 iframe `is_canvas_only` 判定。全仓升至 `0.3.1-beta.13`（`app.manifest` `0.3.1.13`），完成跨层契约联调、定向门禁与 `--features custom-protocol` 本机快编覆盖安装、配对校验与隔离 Sidecar 探针核验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.12 本机快测**。完成 Item #131 八项桌面端综合改版：① 超过 3 段回复基于动态规划字数均衡分段（保留 `？`/`！` 语义、同气泡中文逗号衔接、杜绝裸空格）并实现 `/api/v1/chats/ingest` 按 `segments` 逐条上传；② 一键自检卡片（`CollapsibleCard`）新增平滑 `grid-template-rows` + `opacity` 展开/折叠过渡动画，且原生 BOSS 遮罩在第 1 项「BOSS 官方客户端进程」亮起时即同步启动并覆盖全程至自检结束平滑关闭；③ 彻底移除闲置状态与自检后自动抓取日报/昨日业绩的后台调度器，仅保留用户显式手动 RPC 抓取；④ 将全部「回复跟进」配置/定时触发/启停入口统一收口到「回复」Tab →「回复设置」，彻底移除托管页重复入口；⑤ 跟进回复区分「对方已读未回」（询问顾虑 + 结合上下文与岗位条件轻补充 + 强调引导加微并主动发起换微）与「我方未回」（正常解答并寻找自然契机引导换微），完全兼容线上 `/api/v1/knowledge/query`；⑥ 回复记录新增并持久化「已换微信 / 已换电话 / 已换简历」多标签展示；⑦ 新增 `engine/record_linking.py` 安全双向串联「沟通过的人」与「已打过招呼的人」（优先 ID 精确匹配，兜底同账号精确非脱敏原名且无重名歧义），回复记录点击「已打招呼」一键看简历快照、招呼记录展示「已沟通」及联系交换标签；⑧ 精准识别 BOSS 交换申请卡片（`我想要和您交换微信，您是否同意`）与已交换结果卡片（`[交换微信]`/`的微信号`/`复制微信号`），绝不送入 RAG 误回「当然同意」，改用多样口语化收微引导话术池请对方主动加微并防重标记 `wechat_exchanged=True`。全仓升至 `0.3.1-beta.12`（`app.manifest` `0.3.1.12`）并完成 `--features custom-protocol` 本机快编覆盖安装、配对校验与实机核验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.11 本机快测**。现场实机无损诊断并根治 `0.3.1-beta.10` 启动后仅见系统托盘图标、无登录/主界面缺陷：① 锁定现场铁证为 `beta.10` 快编遗漏 `tauri/custom-protocol` 导致 `DEP_TAURI_DEV=true`、未嵌入 `assets/index-*.js/css`（exe 缩水 160 KB）、WebView2 指向 `http://localhost:1420` 停滞（子窗标题 `localhost`），叠加上 `main` 初始 `visible:false` + 无限 `bootstrap_hold` 死锁；② 在 `Cargo.toml` 声明 `custom-protocol = ["tauri/custom-protocol"]`、`build.rs` 增设 release 强制编译守卫（缺 `custom-protocol` 或缺 `../dist/assets/*.js` 编译即报错）与 `startup.rs` 校验；③ 全面加固窗口显隐不变量：新增 1.5s Rust 启动看门狗 + 450ms 前端保底显现与 `ErrorBoundary` 崩溃自显、非阻塞 `platformStatus()` 优先水合、已登录且 BOSS 关闭/最小化时在主屏有效工作区展示可见浮窗侧栏（杜绝 `SW_HIDE` 消失及离屏/0 宽）、托盘右键菜单首位新增「显示主窗口」且单击/双击托盘强制恢复置前、以及基于命名事件 `Local\BossHostingDesktop_ActivateWindow` 的单实例二次启动前台唤醒；全仓升至 `0.3.1-beta.11`（`app.manifest` `0.3.1.11`）并完成本机 `--features custom-protocol` 快编覆盖安装、三项基础核验及实机拉起窗口可见性实测。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.10 本机快测**。全面核查并修复桌面端截图简历弹窗「关键词标注」红绿框坐标缩放缺陷（后端 `engine/resume_ocr.py` 输出归一化 `[0.0, 1.0]` 坐标，实测 `%LOCALAPPDATA%\BossHostingDesktop\ledger.sqlite3` 确认全部 `resume_highlights` 为归一化浮点坐标，而原 `ResumeScreenshotModal.tsx` `getPositionedHighlights()` 误除以 `image_width`/`image_height` 导致所有红绿框被缩聚挤在左上角 `(0.02%, 0.02%)`；现改为自动识别归一化 `[0, 1]` 并直接乘 `100%` 定位、同时向后兼容像素坐标，保持「关键词标注」默认开启并在打开/切换候选人时自动重置为 `true`，补充 `.resume-hl-layer` `z-index` 与贴顶角标防裁切样式）；全仓升至 `0.3.1-beta.10`（`app.manifest` `0.3.1.10`）并完成本机快编成对覆盖安装与三项实机复验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.9 本机快测**。根治休息后切岗 UIA 句柄失效（COM `-2147220992`）导致的 `recommend_job_mapping_mismatch` 自暂停（`select_recommend_job()` 改为直读活树头部、遇 `-2147220992`/`uia3_action_dispatch_failed` 丢弃陈旧句柄并重新绑定窗口/文档与枚举下拉控件、降级经最新校验 `BoundingRectangle` 坐标点击，并在多轮重试间刷新推荐页；`electron_greeting_loop` 在切岗失败时严禁落入旧岗继续扫描/处理候选人，打招呼前偶发错岗优先关闭旧岗简历自动触发切岗纠偏核验，仅多轮耗尽后才安全暂停并展示清晰中文提示）；修复全量聊天记录上传 `_build_full_ingest_messages()` 与 `ingest_chat()` 中 `source`/`sent_status="observed"` 导致的 HTTP 422 枚举不匹配；全链路补全脱敏 `PlatformClientError` 诊断（明确输出 `status=<HTTP状态码> detail=<简短服务端错误码>`，覆盖聊天记录与简历截图上传）；为 `boss_history_cache_flush` 持久化 `403` 增加指数退避（120s 起步封顶 3600s）与重复 WARN 降噪，并在平台恢复或重新登录后自动解除退避冲刷；全仓版本号统一升至 `0.3.1-beta.9`（`app.manifest` `0.3.1.9`）并完成本机快编成对覆盖安装与三项实机复验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.8 本机快测**。承接 Wave 1（RapidOCR 关键词坐标提取与本地/云端 `resume_highlights` 透传、0 分跳过自相矛盾根治、真实云端词库版本、9 项自检顺序与拉岗耗时基线）与 Wave 2a（合并 `desktop-reply-followup` 跟进回复与全量历史同步/三阶梯自动交换、带红绿关键词高亮的截图简历弹窗 `ResumeScreenshotModal`、320px–420px 窄侧栏防裁切、一键自检步进动画与全绿汇总块、BOSS 原生 Win32 半透明拉岗遮罩与跟进回复 UI），完成 Wave 2b 收尾：全仓 8 处版本号/锁文件/清单及前端回退常量统一升至 `0.3.1-beta.8`（`app.manifest` `0.3.1.8`）；为本机安装目录内置 `runtime/python/python.exe` 补齐 `rapidocr-onnxruntime>=1.4.0` 依赖并保留 `runtime/`；执行本机 GNU 快编成对覆盖安装，并通过 `--verify-installed-pair`、隔离 Sidecar 健康与版本通道回归及覆盖后 `rapidocr_onnxruntime` 导入复验。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.7 本机快测**。完成一键自检极速精简（保留 8 项核心快检：`boss_proc` / `boss_login` / `uia3` / `screenshot` / `anomaly` / `boss_published_jobs` / `secondary_display` / `config`，冷启动约 1.5–3 秒）：① `fetch_published_jobs` 从「职位」（`/job/list`）读到开放中岗位时绝不再二次跳「数据」页下拉框（当前在职位页 0 次切页、其余页最多 1 次切页，仅在职位页失败或空时兜底），继续缓存至 `cached_open_jobs` 供第二步零切页复用；② 将 `yesterday_performance` 移出阻塞式一键自检，改为后台独立异步任务在空闲且未运行托管、未执行自检时加锁静默抓取并上报平台；③ 将 `desktop_update`（保留防 `v0.1.0` 回退保护）与离线重试队列 flush 改为后台非阻塞线程执行，发现新版本通过 `event.update_status` 异步推送前端，不拖慢自检全绿与自动折叠流转；全仓版本号同步升至 `0.3.1-beta.7`（`app.manifest` `0.3.1.7`）。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.6 本机快测**。完成前后端全部 9 项优化：后端解除自动回复前台检测与暂缓并根治 `other`/回执误转人工、同事沟通仅读第一条与打招呼全链路提速、全链路保留 BOSS 候选人准确原名并格式化待人工时间戳、补齐自检逐项实时进度推送与上架岗位缓存复用、提供 `metrics_by_scope` 三维度统计与多岗独立复选/纯自动回复挂机并停用旧回复映射库回退；前端全面引入可折叠大标题卡片、改造托管页三步自动流转（一键自检实时指示灯 → 岗位映射多岗独立复选与目标步进器 → 操作台「运行看板 / 托管操作 / 候选人判断摘要」严格排序）、移除顶部 8 项昨日业绩块并在运行看板右上角新增 `本次 / 今日 / 累计` 切换、彻底清除 `来源已脱敏` 原样展示准确姓名、美化待人工时间戳并彻底移除旧「回复映射库」卡片。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.5 本机快测**。修复自动回复连续触发 `foreground_input_deferred`（支持识别桌面端自身侧边栏前景安全拉回 BOSS、隔离自注入输入 `GetLastInputInfo()` 误判、发送前自动聚焦聊天输入框、放宽导航点击对空闲 Chromium `Document`/`Group` 的误拒，以及未读失败 75 秒单会话冷却退避与切回推荐页后重置 `batch_boundary` 计时）；补充 `boss_history` 载荷白名单规范化、脱敏错误诊断日志（`status`/`detail`，定位线上 `super_admin` 无 `organization_id` 触发 403 `organization_assignment_required` 服务端缺口）及待补传缓存队列刷新；优化 `extract_resume_overlay()` 空态跳过 `recommend-list`/`headerWrap`、`has_resume_rejection_prompt()` 直走活树免全树 `BuildUpdatedCache`、关闭失败快速兜底与 `_open_resume_overlay()` 去重扫描，显著降低单人筛选耗时。完整 Windows 制品仍走双分支打包流程。

**0.3.1-beta.4 本机快测**。修复 `<canvas id="resume">` 电子简历评估误拒（`resume_identity_unconfirmed`）与不关闭残留浮层、慢速滚动重定位超时（`resume_card_reacquire_unverified`）、Chromium 后台停泊渲染子窗点击失效、画布左侧目录与隐私页脚 OCR 解析截断、易变活跃标签重复入库，以及无原生 BOSS 账号控件时 `read_operation_session` 为空导致业绩采集直接中止、月报 `Edit` 月份取值与分离表头/表体（含越界可见行及尾空列）解析失效、职位页 `job_v2/list` 导航误读「未读」控件等问题；按当前已登录托管平台用户标识兜底会话标签。完整 Windows 制品仍走双分支打包流程。

**Beta.23 本地集成待验**。新合并提交的 Windows CI 打包、NSIS 和正式便携发布链，以及实际 BOSS 工作台与生产端云仍待验证。现有 CI 便携包可作为隔离的升级恢复夹具。

**Beta.22 升级准入待验**。官方 beta.23 便携包校验文件实测返回 HTTP 404。修复工具的可信分发、正式摘要链和图形宿主完整重启仍待正式制品就绪后验收。

**人员统计端云联调（#74）**。本工作树以合成 BOSS 适配器、平台 `5cdbdac`、回环 HTTP 和隔离 PostgreSQL 16 验证桌面端。端云部署验证另行安排。Beta.22 单独实机验收与本人账号归属排查已停止。历史候选人详情继续要求已有的平台与原生账号双重授权。

- 认证人员来自 Bearer 登录。基址为 `/api/v1/performance/current-session`。桌面从 `GET /state` 获取服务端 `revision`，用 `PUT /state` 提交 `expected_revision`、幂等 `request_id` 和 `active` 或 `disconnected`。激活成功后使用新 `revision` 和服务端 `session_id`。
- `POST /heartbeat` 使用独立递增的 `heartbeat_seq`，周期 15 秒，租约 45 秒。`POST /snapshot` 使用采集前分配的 `snapshot_seq`、北京时间昨日 `stat_date` 及 `metrics`。两种序号均从 1 开始。快照覆盖全部八个字段，值为非负整数或 null。服务端按同一有效租约和递增序号整份替换，重复序号幂等。409 拒绝过时会话，422 拒绝日期或字段错误。其他设备的更新修订会使旧意图失效。合成契约假设自然过期后的状态返回原修订与空会话；如果服务端同时推进修订，桌面保守等待新的本机会话。
- 心跳与快照均以响应中的布尔值 `applied` 确认服务端写入。重复或较小序号返回 HTTP 200 和 `applied: false`。心跳未获续租确认时，桌面立即清空本地快照并废止在途采集。网络恢复后重新观察工作台，核对原修订号及服务端会话，再发起新激活。平台已接受其他设备的新修订时，旧请求退出。重复快照在界面提示本次未写入，服务端和已确认的本地看板均保留先前数值。
- 本地租约到期后立即清空八项并废止旧采集。如果平台仍保留同修订的本机租约，桌面每隔至少 15 秒复查。平台自然到期后，按原修订比较并激活新租约，同一工作台可重新采集。复查发现不同租约或新修订，以及激活时发生修订冲突，均停止当前来源的恢复。
- 现有日业绩历史入库继续独立工作。当前会话端点直接请求，网络失败后等待新的会话观察和采集；平台人员看板应只使用当前投影。需要跨设备累计招呼、回复时，平台还需支持按认证人员和唯一操作 ID 幂等写入确认事件并按类型汇总。本地累计不推断其他设备或早期版本的次数。
- BOSS 端通过单一可见主窗和已登录工作台上唯一可定位的账号控件观察会话。工作台或控件实例变化、可观察到的登录页、掉线及身份冲突均使旧结果失效。若客户端原地换号并完整复用这些对象，且整个过程没有可观察的变更，桌面缺少区分两个登录的权威信号。该宿主行为尚未实机验证。

**Beta.23 Windows CI 待验**。在冻结提交上使用 Windows x64 MSVC 执行锁定依赖的全目标检查和全量宿主测试。用隔离状态目录验证 NSIS 全新安装、覆盖升级和便携 ZIP，再检查两类产物的内置 Sidecar 能启动且版本、通道和纪元一致。使用实际便携产物验证首次迁移、同路径重启和回滚后的版本对齐。

**Beta.22 实机待验**。Beta.21 在 175% DPI 的固定组合中已通过拖动松手纠偏。左贴靠、拉离、顶边最大化后，用原生按钮还原出现 333 像素右侧越界。Beta.22 已通过隔离原生窗口的坐标序列回放，实际 Electron 按钮、双击、Explorer 贴靠、不同物理 DPI 副屏和窄工作区待复验。Beta.21 累计回复曾在约 19.87 秒出现读取失败，复选后约 5.43 秒显示空态。现场计时包含工具操作与采样，失败原因尚未确认。记录页仍需用隔离账号复查耗时、姓名和分页、失败重试、并发与切号。岗位主动拉取、未匹配提示与额度编辑、托盘重启及重启后保持仍待验。

**Beta.19 实机待验**。Astra 审查及 item 108 实机验收待完成。使用隔离测试账号核对 BOSS 主副屏的原生账号、选中行和气泡标识在切聊、回执刷新、登录恢复及账号切换时的可用性，以及托盘、三种原生最大化入口、175% 多屏和使用时长平台回执。本轮采用合成 UIA、临时数据库和模拟传输。

**独立集成实机待验**。P1-2 的标题包装、无矩形消息列表、无名联系人行的预览隔离和同一聊天记录内的日期子列表均已通过独立合成复核。外层区域和内层列表重复声明聊天记录导致的漏读已在本地修复，并通过独立验收脚本的 198 组对照。冻结提交仍待复核。实机仍需以匿名、只读的 BOSS UIA 观察确认滚动和缩放时消息列表及子项的矩形、标题身份和联系人集合的归属，以及同名同岗切换时左右面板的刷新顺序。验证回执前后的列表预览、登录挑战及实际侧栏与 HUD 的切号刷新。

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

### 1.6.29 · 业绩修正版

- 月报按获取简历列读取，保留实际零值。获得简历联系方式不再作为简历数。电话和微信由网站合并统计，旧日报已核实值优先。
- 文档与账号控件同次查询，岗位两次独立复核保持不变。逐岗复用上一次已选中的控件，重新核对每次切换的岗位、月份和末行。前台只读检查期间减少后台重复扫描，继续检查异常、登录、弹窗、页面验证及心跳。
- 最近一轮无身份信息的耗时、岗位数及回执状态写入 last_check_metrics.json。网络抖动和大岗位列表仍可能增加耗时。

### 1.6.29 · 自检月报与进度

- 月报优先读取当前表格内屏幕外的日期，缺行先到底再逐段补齐。全部职位保留历史，分岗位仅在昨日完整指标全零时跳过。先保存月报再回退日报，按日期覆盖和上传回执显示同步结果。
- 更新登录与智能服务文案，逐岗显示月报核对进度，调整遮罩时间分配和指示灯动画。
- 本机 NSIS 升级与配对验证通过。实测自检 73.016 秒，网站逐日汇总覆盖当月 1 日至 23 日。已在本地修正版与网站后端修正历史换微电、占位账号重复汇总和简历列映射。未发布到 GitHub。

### 1.6.28 · 本地整合包（未发布）

- NSIS 和便携包共用已核对 SHA-256 与 Parsec 签名的副屏安装程序。安装及回滚按 runtime/vdd 目录处理。首次启用虚拟副屏仍需管理员授权。
- 合入 main 工作区的会话监测与断网恢复。每 5 分钟检查，网络异常后从 5 秒递增至最多 120 秒。已记住密码的有效会话满 11 小时主动续期。仅云端明确返回 401 session_expired 时才续期并重试一次，保留托管与业绩的归属校验。
- 沿用当前版本的内存会话和手动登录流程。退出、切换账号、切换服务器或离线时旧续期响应不能恢复原会话。不从旧版恢复磁盘令牌。11 小时为预设值，待跨夜及新电脑实测。

### 1.6.28 · 启动自检诊断说明

- 检查标题沿用简明中文，说明行展示内核握手、Electron 窗口 PID、UIA3 文档节点数和有效截图尺寸。缺失字段不显示示例值，等待登录与历史业绩同步期间保留实时提示。
- 云端岗位显示目录接口返回的有效岗位数，BOSS 岗位显示实际读取数量。智能服务按当前配置与授权展示，小八单聊可达性和上次通知回执分开表述。
- 已完成前端测试、后端定向回归、四种窗口宽度的模拟自检，以及 Windows x64 安装包解包和宿主内核配对校验。尚未使用真实 BOSS 账号验证。

### 1.6.27 · 启动自检与托管时长

- 启动自检使用简短的检查标题。说明展示 Electron 进程、工作台登录、界面读取、虚拟显示器等具体状态，保留异常处理提示和岗位实际数量。
- 企微提醒使用统一的通过或异常样式，账号绑定、服务在线、单聊可用时显示绿色通过。关闭提醒或接口不可用时不列入检查总数。接口异常可在「其他」重试。
- 自检进行中按实际可视高度跟随当前步骤，避开固定底栏。窗口缩放或折叠动画改变布局时重新计算。
- 运行看板展示已使用时长。固定底栏展示本轮剩余招呼人数、预计剩余时长和进度条。

### 1.6.26 · 托管底栏与推荐列表刷新

- 固定底栏显示已使用时长与招呼预计剩余时长。启动仍使用岗位编辑器中的草稿、配置校验与定时设置。看板数据在当前页面展开运行看板并短暂高亮，悬浮看板独立开关。「其他」改为卡片内标题。
- 完整自检在工作台就绪、在招岗位读取成功后采集昨日及本月可核验历史。跳过当天与未来日期。取消后台定时采集与全天回复间隙采集，仍保留显式的手动接口和已采集数据的网络补传。采集异常记录在日志中，保留岗位结果。
- 候选人明确婉拒，或在询问年龄后明确表示“我超了”，礼貌结束会话，不触发保底或交换联系方式。带新问题的回复继续走问答流程。
- 连续滚动无新候选人后尝试点击推荐页顶部“推荐”，下一轮复核岗位和筛选条件，保留已处理候选人。刷新未新增可处理卡片时不循环点击。
- 自动化验证使用模拟候选人和窗口，真实账号的列表刷新及历史上传需在客户端运行时验证。

### 1.6.25 · 托管连续性与招呼进度

- 启动自检后，空闲时同步昨日八项和 BOSS 本月可核验的历史。全天回复在空轮询间隙借用同一把界面锁，有未读消息、人工操作请求或安全告警时让出。按北京时间与当前操作会话区分同步状态。续期只允许同一账号且限明确过期，缺失值不补零。
- 撤回提示会阻止对旧问题的追发，单个会话的草稿、缺岗位和身份变化按次跳过，未确认的回复保留防重。简历识别不完整和筛选存疑计入跳过，安全验证、登录失效、整页异常和招呼回执不明保留保护。使用既有错误上报接口发送分类摘要，同类十分钟内限报一次。
- 运行看板、悬浮看板以确认招呼的间隔估算剩余用时，收起后绿条显示剩余时间占比。定时运行下的「其他」包含防息屏和交换提醒。
- 「启动自检」保留「一键自检」按钮。HostingTour 按本机用户 ID 记录完成标记，设置中可重置。新版两排四入口底栏仅在 `docs/prototypes/托管操作与新手引导.html` 演示。
- 待升级客户端进入对应 BOSS 账号后验证历史回填，以及核对实际异常暂停的触发日志。

### 1.6.24 · 托管状态、小八通知与跨日启动

- `engine/keep_awake.py` 在托管、暂停和定时等待期间请求系统与显示器保持唤醒，停止或退出时释放。托管页底部固定两排操作，终止取消已启动的定时计划并保留时段设置。
- 通过当前账号上报托管状态，增加小八通知过期会话恢复、同账号限时加密重试、去重和失败诊断，补查延迟出现的交换信息。待真实业务核对企微接收。
- 跨日启动重新核验当前账号与在招岗位，防止过期缓存导致选择为空。窗口丢失和未确认回执仍保留安全暂停或人工核验。
- 自检读取云端岗位与有效词库信息，开始招呼时加载具体词库。本轮不热切换。

### 1.6.23 · 读取遮罩跟随 BOSS 窗口
- 自检和岗位读取中的遮罩只跟随当前可见的 BOSS 窗口。最小化、收进托盘、切换虚拟桌面或窗口销毁时隐藏，不再利用过期坐标显示。恢复或替换主窗口时继续原有进度，读取结束后保持关闭。
- 遮罩跟随 BOSS 的窗口层级，切换应用时不遮挡前方窗口。保留鼠标穿透、不抢焦点和扫码登录页不遮挡的行为。

### 1.6.22 · 定时计划需手动启动
- 定时运行的勾选、时间和回复范围只保存草稿。点击开始托管后按账号启用，保留已确认的跨时段、跨重启计划。升级前的计划保留时间，需重新确认一次。
- 移除每个时段的招呼和回复复选框，沿用岗位开关与全局回复范围。开始托管区域随页面滚动，企微引导和重新检查保留在一键自检。

### 1.6.21 · 小八企微交换提醒
- 托管页附加非阻断的企微身份、通知服务和可发送单聊检查。提醒开关随平台账号保存，默认开启。
- 将当前对话已提取的手机或微信、岗位和最近两条候选人文字交给平台去重、路由。重试沿用平台账号隔离。常开电脑需要运行小八通知服务。


### `v1.6.1-beta.1` — `2026-12-20`（词库真实版本号全端对齐 + BOSS 岗位翻页弹性读取）

- **任务一：面向 HR 的词库版本一律显示网站真实标签 `vX.Y`**。根因：网站接口里整数 `version` / `published_version` 只是数据库修订计数（如 `2`），真实展示字段是 `version_label`（`v1.2@作者`，网页端徽标去掉 `@作者`）；桌面端多处把整数拼成了 `v2`。修复位置：
  - `engine/platform_client.py`：新增 `normalize_wordbook_version_label()`（对齐网页 `normalize_version_label`：去 `@作者`、`.>=10` 进位、纯整数/畸形一律视为缺失）；`_extract_wordbook_version_meta()` 缺失标签时兜底网站口径 `v1.0`，绝不再合成 `v<n>`；云端岗位目录（`get_selector_catalog`）的词库标签统一为规范标签；`fetch_effective_wordbook_markdown()` 的 `display_label` 个人草稿基线改用 `override_base_version_label`（来自标签或版本历史，未知时只写「个人草稿」），不再拼 `基 v<整数>`；`wordbook_versions.json` 本地缓存加载时丢弃旧版写入的 `v<整数>` 标签；同步摘要新增 `override_base_version_label`。
  - `apps/desktop/src/lib/wordbookNotice.ts`：新增 `normalizeWordbookVersionLabel()` / `describeActiveWordbookSource()`，`resolveWordbookVersionText()`、`formatWordbookVersionLabel()`、`mappingWordbookLabel()` 统一走规范化（`v1.2@作者`→`v1.2`、整数→`v1.0`）。
  - `BossJobMappingPanel.tsx`（岗位映射下拉的词库徽标，原 `v${wordbook.version}`）、`CloudJobSelectorCard.tsx`（个人覆写「基 v<整数>」与团队版/最新版徽标）、`GreetingTab.tsx`（招呼设置「云端岗位与实时词库」摘要与「生效词库来源」）、`HostingTab.tsx`（托管页顶部词库芯片 title）、`WordbookVersionNotice`（团队词库更新提醒）、`types/ipc.ts`、`lib/ipc.ts` 预览 Mock。回复页/记录页/悬浮窗/候选人摘要不展示词库版本号，已逐一核对。
  - 顺带修正遗留的默认版本号占位（`PlatformAuthGate.tsx` / `SettingsTab.tsx` 仍写着 `0.3.1-beta.25`）。应用版本号 `v${appVersion}`、更新卡片属真实应用版本，保持不变；协议 `v2`、`schema` 等内部标识未出现在 UI。
- **任务二：BOSS 岗位翻页弹性读取（一键自检与「拉取岗位」按钮同一套引擎）**。两个入口都经 `boss.fetch_published_jobs` → `BossElectronAdapter.fetch_published_jobs`，现统一委托新增的 `engine/job_paging.py::PagedJobReader`：
  - 顶部起读（UIA `ScrollPattern` 置 0%），按视口约 85% 的步长逐屏采集；无 `ScrollPattern` 时用 `ScrollItemPattern` 滚动下一张隐藏卡片，仍无法滚动时用后台 `WM_MOUSEWHEEL`（零抢焦，复用既有 `scroll_render_point_wheel`）；全程按稳定身份键（BOSS 岗位 ID，其次 标题+公司+城市+薪资+经验）顺序合并去重，同名不同城市/薪资不误合并。
  - 终止：触底（滚动百分比 ≥99.5%）、连续两页无新增且位置/尾项不变、页数 ≤80 / 岗位 ≤300 / 单次预算 90 秒；读取完成后恢复原滚动位置。读取不全（时限/上限/文档丢失）时在结果里标记 `paging.complete=false` 并提示稍后重拉；检测到 BOSS 异常弹窗/登录失效立即冻结并丢弃半成品。
  - 弹性节奏：首屏放得下（<4 张卡片或不可滚动）直接结束、零等待；多岗每页自适应 settle（连续两次读取一致即继续，上限 1.2 秒）+ 平稳页间隔（0.12→0.32 秒）。
  - 数据页「全部职位」下拉兜底路径（≥5 项才翻页）与推荐页切岗下拉（目标不在首屏时）同步用后台滚轮逐页翻页，第 7–12+ 个岗位也能切换；其余切岗逻辑未改。
  - 全链路超时：Tauri `boss.fetch_published_jobs` / `system.self_check` 与前端 RPC 由 120 秒提高到 240 秒；遮罩安全超时 30 秒提高到 180 秒；读取耗时基线样本上限提高到 240 秒；自检/拉取按钮状态文案改为「正在读取 BOSS 开放中岗位，岗位较多时会自动翻页，请稍候…」。
- **追加任务：推荐页切岗卡顿 30–43 秒与「下拉框已展开却读空」（`job_selector_dropdown_empty`）**。现场证据：同一 5 岗账号打满一个岗位后切下一岗，副屏连续 3 轮各卡 42 秒报 `job_selector_dropdown_empty`，截图显示下拉框其实已展开；`open_route=inner_bounds_1` 失败而 `inner_bounds_0` 成功。根因三层：①**把已展开的下拉当噪声**——点击前快照到的选项若既不含目标也不含当前岗位（如上一轮已展开），被记入 `pre_open_noise_sigs` 全部过滤，之后永远读到 0 项；②**重复点击反复开关**——`inner_bounds_0` 其实已展开却因读不到选项，再点 `inner_bounds_1` 把它点关；③**无时限的全树深搜**——每轮对推荐页与全部 `bound_documents` 逐个遍历至 1600 节点且只在遍历后才检查超时，`_poll_dropdown_options` 重复数轮即 30–43 秒。修复（`engine/adapters/boss_electron.py::select_recommend_job`）：
  - 新增 `detect_recommend_job_dropdown_open()`（以弹出层固有的「请输入职位名称」搜索框/「调整顺序」页脚为锚点的限时探测）与 `extract_open_dropdown_options_by_anchor()`（按搜索框与页脚之间的几何区域读取选项，不依赖选择器相对宽度/默认动作过滤，适配混合 DPI 与副屏）。点击前已展开→直接 `already_open` 使用，不再当噪声、不再点击；展开但读不出→`already_open_anchor`，仍读不出则用后台 Escape 关闭（绝不靠再点选择器切换）；内层触发器第二个按钮之前先探测，已展开绝不再点。
  - `extract_recommend_job_dropdown_options()` 新增 `deadline`（单次读取 ≤2.5 秒，超时返回已读到的部分）；探测 ≤1.2–1.5 秒；单次尝试 20 秒预算；翻页读取后重绑活句柄并在候选为空时重读，目标在第 7–12+ 项时后台滚轮逐页翻页（沿用零抢焦 `scroll_render_point_wheel`，主屏/副屏一致），切换后仍校验顶部当前岗位文本与候选人列表已刷新。
  - 新增 `tests/test_v161_recommend_dropdown_switch.py`（合成岗位名：已展开不重复点击、展开但几何不匹配经锚点读取、关闭时只点一次、14 岗目标在首屏外翻页切换含已展开场景、目标不存在时 Escape 收起且有界、读取与探测限时）。
  - 顺带印证：5 岗账号 `data_recruit_dropdown` 只返回 4 个而 `job_management` 返回 5 个——数据页下拉仅作兜底，本版已加滚轮翻页；主路径仍为「职位」页翻页读取。
- **验证（beta 极速档，不跑全量）**：新增 `tests/test_v161_job_paging_and_wordbook_versions.py`（词库标签归一化/兜底、目录与个人草稿标签、旧缓存清洗，2 岗快路径、6 岗翻页、12/30 岗多页、同名不同城市、异常冻结、停滞/时限终止、滚轮兜底、下拉翻页、超时预算）与前端 `apps/desktop/tests/v161_wordbook_version_and_paging.test.ts`；全仓版本、两套锁文件、`app.manifest`（`1.6.1.1`）、引擎通道（`beta`）、前端兜底统一升至 `1.6.1-beta.1`；本机快编覆盖安装（保留 `runtime/`）并通过 `--verify-installed-pair`。未改 `main`，未打包、未打 tag、未推送。
### `v1.6.0` — `2026-12-20`（双层根治副屏托管 15 秒触发 `focus_guard_yield_timeout` 自动暂停）

- **第 1 层（`engine/focus_guard.py` 消除输入法常驻状态条误报）**：实机 `EnumWindows` 验证豆包输入法同时使用 `OimeDirectUIWindow` 承载候选窗（`606x89` DIP）与常驻悬浮状态栏（`178x45` DIP，`168` DPI 下物理尺寸 `312x79`）；新增 `IsProcessDPIAware` + `GetDpiForWindow` DPI 归一化识别紧凑型 `OimeDirectUIWindow` 常驻状态条即时放行，扩充 `NON_COMPOSITION_CLASS_EXCLUDES` 状态栏类名过滤，并对连续静止超过 `4.0s` 的非候选空闲 IME 窗口自动解除阻塞，完整保留真实拼音候选窗与 `beta.24` 零抢焦保护。
- **第 2 层（`engine/electron_greeting_loop.py` 解除副屏/纯后台零抢焦 `focus_guard_timeout` 卡停）**：新增 `_is_zero_focus_background_mode()`（副屏运行或非前台 `noactivate_window_scope` 后台模式），`_pre_action_gate()` 与 `_wait_focus_guard()` 在纯后台零抢焦模式下不再因主屏用户打字或输入法可见等待 15 秒并 `loop_paused reason=focus_guard_timeout` 暂停整个托管。
- **验证与发布对齐**：在 `tests/test_focus_guard.py` 与 `tests/test_beta24_zero_focus_ime.py` 补齐回归单测，全仓版本清单、前端兜底与锁文件统一升至 `0.3.1-beta.25`（`app.manifest` `0.3.1.25`）。

### `v0.3.1-beta.24` — `2026-12-20`（真实日志取证 + `SetWinEventHook`/TSF/IME 实机探针根治副屏自动回复打断主屏中文输入法焦点）

- **阶段一：真实运行台账取证与全链路静态审计（`reply.sqlite3`、`operation-counts.sqlite3`、`engine/adapters/boss_electron.py`、`engine/focus_guard.py`）**：
  - 还原 `2026-12-20 14:15:38–14:16:57` 独立自动回复完整时间线（打开 4 个未读会话、发出 3 轮共 5 段消息，末轮刚确认回执后人工停止托管，交换微信立即 `cancelled:standalone_stopped` 退出，期间 0 次在线简历回填与 0 次交换点击），锁定抢焦发生在「切会话 → 写草稿（含静默回退）→ 点发送」主链。
- **阶段二：`SetWinEventHook` + `10ms` 轮询 + 真实豆包输入法（`OimeDirectUIWindow`）逐步骤隔离实测**：
  - 抓出四重精确根因：① 相邻步骤未挂 `WS_EX_NOACTIVATE` 直接调用 UIA `InvokePattern::Invoke()`（`PAT_INVOKE = 10000`），触发 `boss-zhipin.exe` 连续 3 次 `EVENT_SYSTEM_FOREGROUND` 并导致主屏 `OimeDirectUIWindow` `EVENT_OBJECT_HIDE` 与 `WM_IME_ENDCOMPOSITION` 清空拼音组词；② 向冷态后台 `Chrome_RenderWidgetHostHWND` 投递 `WM_ACTIVATE(WA_ACTIVE)` 或 `WM_LBUTTONDOWN` 绕过 `WM_MOUSEACTIVATE`，触发 Chromium `DesktopWindowTreeHostWin::Activate()` 抢夺前台；③ `write_chat_editor_direct` 0ms 读回竞态（UIA 扫描 ~`578ms`）叠加 `WM_CHAR(0x0A)` 在 `contenteditable` 丢弃换行，导致 `0.28s` 后 `_send_chat_reply_segments_impl` 静默置 `_chat_activate_on_write = True` 调用 `restore_foreground` + `editor.SetFocus()` 强抢主屏焦点；④ `focus_guard.COMPOSITION_CLASS_HINTS` 未收录豆包输入法 `OimeDirectUIWindow`，且 `_match_group_chat_composer` 拒绝含多行 `<br>`（`CT_CUSTOM = 50025`）子节点的聊天输入框。
- **阶段三（分支 A）：100% 零抢焦、零断输入法 Win32/UIA 闭环修复（`engine/adapters/boss_electron.py`、`engine/focus_guard.py`）**：
  - **双层 `WS_EX_NOACTIVATE` 作用域**：新增 `Win32BossBackend.noactivate_window_scope()` 与 `BossElectronAdapter._noactivate_scope()`，同时对顶层 `Chrome_WidgetWin_0` 与全部 `Chrome_RenderWidgetHostHWND` 子窗临时挂载并可靠恢复 `WS_EX_NOACTIVATE`（`0x08000000`）；`click_chat_point_direct` 后台最小化恢复改用 `SW_SHOWNOACTIVATE`（`4`）。
  - **零抢焦多行草稿直写与防静默抢焦升级**：`write_chat_editor_direct(activate_window=False)` 首选双层 `noactivate_window_scope` 下 `LegacyIAccessiblePattern.SetValue`（`10018`）→ `ValuePattern.SetValue`（`10002`）直写单/多行中文草稿并预留 `60ms` Blink AX 树刷新窗口；`WM_CHAR` 兜底路径移除 `WM_ACTIVATE(WA_ACTIVE)` 与后台冷态 `WM_LBUTTONDOWN`；`_send_chat_reply_segments_impl` 严格禁止在 `foreground_window() != boss_hwnd` 或 `composition_visible()` 为真时升级 `_chat_activate_on_write = True`。
  - **相邻动作全面切至 `_noactivate_scope` + `PAT_LEGACY` 优先与多行 `<br>` 识别**：`_click_chat_row`、`_invoke_chat_submit`、`_click_uia_or_direct`、`open_chat_online_resume`、`dispatch_action`、`dispatch_action_once` 全部纳入 `_noactivate_scope()` 并优先 `LegacyIAccessiblePattern.DoDefaultAction`；`_match_group_chat_composer` 与 `_read_chat_editor_raw` 支持含 `CT_CUSTOM`（`50025`，`<br>`）与行级 `CT_GROUP` 的多行富文本草稿；`focus_guard.py` 新增豆包输入法（`oime`/`doubao`）、微信输入法（`wetype`/`wxime`）候选窗识别并过滤通知/托盘/剪贴板辅助窗与 `<=2x2` 退化矩形。
  - **实机 E2E 与门禁验证**：副屏真实 BOSS Electron 聊天页完整走通「导航/切会话/读历史 → 写入多行中文草稿并点亮发送按钮（`PrintWindow` 青绿像素占比 `0.001` → `0.936`）→ 相邻标签点击 → 零焦点清空」，`SetWinEventHook` + 10ms 轮询实测 `0` 次 `EVENT_SYSTEM_FOREGROUND`、`0` 次焦点抢占、`0` 次豆包输入法候选窗掉落；新增 `tests/test_beta24_zero_focus_ime.py`，全仓升至 `0.3.1-beta.24`（`app.manifest` `0.3.1.24`）。

### `v0.3.1-beta.23` — `2026-12-20`（切回主屏前置去黑边、纯 Win32 零焦点回复输入落地、10 条招呼+回复总控摘要、全端默认本次、分环节实时 +1 与多岗拖拽顺序打招呼）

- **需求 1：切回主屏 BOSS 前置 + 根治 Electron 右/底部黑边（`engine/adapters/boss_electron.py`、`engine/hosting_sidecar/server.py`、`apps/desktop/src-tauri/src/dock_manager.rs`、`lib.rs`、`tray.rs`）**：
  - **实机确切根因**：175% DPI（`2560x1600`，`DWM` 最大化边框内缩 `12px`）下，`move_window_to_monitor` / `recall_window_to_primary` 将最大化 BOSS 先还原至 `(48, 32)` 再 `SW_MAXIMIZE` 且缺 `SWP_FRAMECHANGED`，无边框 Electron `WM_NCCALCSIZE` 状态切换使子窗口客户区原点偏移 `(12 - 48, 12 - 32) = (-36, -20)`；Chromium 主进程重置了 `Chrome_RenderWidgetHostHWND` 原点，但 GPU 进程 `ChildWindowWin::Resize` 固定携带 `SWP_NOMOVE`，导致 `Intermediate D3D Window` 维持 `(-36, -20)` 偏移，在右侧（`36px` 物理 / ~`20.5 DIP`）与底部（`20px` 物理 / ~`11.4 DIP`）漏出纯黑底色。
  - **修复与主屏前置**：移除还原正边距并补齐 `SWP_FRAMECHANGED`；Python `Win32BossBackend.sync_chromium_window_frame()` 与 Rust `win_imp::sync_boss_chromium_render_surfaces()` 双端自动检测并将偏移的 `Intermediate D3D Window` / `Chrome_RenderWidgetHostHWND` 归位至 `(0, 0, client_w, client_h)`（尺寸滞后时执行 1px 微调还原重建 SwapChain）及 `RedrawWindow` 全树重绘；切回主屏（`_rpc_run_switch_display(primary)` / `_rpc_system_recall_boss` / HUD 切回 / 托盘切回）后仅在检测到本进程激活的虚拟副屏时调用 `close_virtual_display_only()` 卸载并等待显示变更稳定，随后经宿主 `focus_boss_on_primary` 将 BOSS 可靠前置并同步展开/吸附伴生侧栏。
- **需求 2：纯 Win32 零焦点后台回复输入排查与默认落地（`engine/adapters/boss_electron.py`、`engine/focus_guard.py`）**：
  - **抢焦根因与实测结论**：定位旧 `write_chat_editor_direct` 无条件调用 UIA `editor.SetFocus()`，且在失焦 Chromium `CT_GROUP`（`<div contenteditable>`）上因未先投递 `WM_ACTIVATE(WA_ACTIVE)` + `WM_SETFOCUS` 消息导致首轮 `WM_CHAR` 被丢弃，0.15s 后触发 `_chat_activate_on_write = True` -> `restore_foreground` 抢夺系统焦点与输入法。经独立前台进程锁实测验证：临时挂载 `WS_EX_NOACTIVATE` + `PostMessageW` 投递 `WM_ACTIVATE(WA_ACTIVE=1)`/`WM_SETFOCUS`（零 Win32 `SetFocus()` API、零 `SetForegroundWindow`、零 `AttachThreadInput`、零 `SendInput`、零剪贴板）+ 客户区坐标点击 + UTF-16LE `WM_CHAR`（换行符统一发送 `0x0A` 防误触回车发送）在 `CT_GROUP`、`role="textbox"` 与 `<textarea>` 三类编辑器上均 100% 写入中文含标点换行、触发前端 `input` 事件点亮发送按钮，且前台窗口句柄、线程焦点与输入法上下文 100% 零打断；已落地为 `0.3.1-beta.23` 默认后台回复写入路径（含读回校验、备用渲染句柄零焦点重试、IME 候选窗避让与 `AllowSetForegroundWindow(target_pid)` 最小权限收窄）。
- **需求 3：候选人判断摘要升级为 10 条 HR 总控记录（`engine/hosting_sidecar/server.py`、`HostingTab.tsx`、`App.tsx`、`types/ipc.ts`、`lib/ipc.ts`、`styles/app.css`）**：
  - `_build_recent_hr_records_by_scope()` 按 `session` / `today` / `total` 三口径融合最近 **10 条**招呼记录（`已招呼`/`已跳过`/`转人工`）与回复记录（`已回复`/`跟进回复`/`待接管` 及 `已换微信`·`已换电话`·`已换简历` 标签），严格按时间倒序排列并解析原样未脱敏 BOSS 候选人姓名；点击招呼条目直接打开 `ResumeScreenshotModal`（默认勾选红绿关键词标注），点击回复条目直接打开 `ReplyConversationModal`（完整聊天记录 + 关联简历截图）；卡片工具栏保留「最近 X 条」「清空提醒」及「招呼记录 >」「回复记录 >」跳转，卡片标题栏维持极简。
- **需求 4：全端「本次 / 今日 / 累计」统一默认选中「本次」（`HostingTab.tsx`、`GreetingTab.tsx`、`ReplyTab.tsx`）**：
  - `GreetingTab` 与 `ReplyTab` 默认范围由 `'today'` 统一改为 `'recent'`（`本次`），`HostingTab` 维持默认 `'session'`（`本次`），并在账号切换时自动重置回 `本次`；未启动或空运行态下正常展示 `0` 与友好中文空态，绝不报错或自动跳回 `今日`。
- **需求 5：运行看板与悬浮看板分环节实时 `+1` 与严格防重记账（`engine/electron_greeting_loop.py`、`engine/hosting_sidecar/server.py`）**：
  - 初筛完成立即幂等写入 `candidate_progress(started_at)` 并推送 `列表判断 +1`（列表跳过同步 `已跳过 +1`）；点开电子简历浮层成功立即幂等写入 `candidate_progress(electronic_opened_at)` 并推送 `消耗查看次数 +1`；打招呼/跳过/转人工落盘立即推送结果 `+1`；自动回复与跟进回复在发送成功或转待接管时经 `_on_reply_subsystem_event` 实时广播 `event.run_state`。`_compute_metrics_by_scope()` 对未进 `assessments` 的在途/中途终止 `candidate_progress` 行与内存增量做原子差额对账，确保 `本次 <= 今日 <= 累计` 恒成立、同一候选人绝不 `+2` 或 `-1` 回跳，且打开简历后中途点「终止」准确留存已发生的 `列表判断 +1` 与 `消耗查看次数 +1`。
- **需求 6：多岗位按列表顺序从上往下依次打满再切下一岗 + Pointer Events 拖拽排序（`BossJobMappingPanel.tsx`、`HostingTab.tsx`、`styles/app.css`、`engine/electron_greeting_loop.py`、`engine/platform_client.py`、`engine/hosting_sidecar/server.py`）**：
  - 前端为每张岗位卡片新增 `⋮⋮` 拖拽抓手（纯 Pointer Events `onPointerDown/Move/Up/Cancel` + `setPointerCapture` + 键盘上下方向键无障碍支持，零 HTML5 `draggable`、零 `transition: all`，仅抓手触发不干扰下拉框/输入框/复选框/步进器），提供拖拽高亮与插入位置指示线，松手立即通过 `platform.job_configs.save(order_only=true)` 持久化至 `platform_job_sort_order_json`，跨重启与重新「拉取岗位」保留已排顺序（新岗位追加末尾）。
  - 后端 `_choose_quota_job()` 与打招呼主循环移除单次 `sent` / 休息间隔后的轮询切岗，改为严格按列表从上往下逐岗打满剩余目标人数（或该岗推荐列表无更多符合未读候选人时记录清晰中文日志）后再切换至下一勾选岗位。
- **验证与升版**：新增 `tests/test_beta23_desktop_upgrades.py`、`apps/desktop/tests/beta23_hr_summary_metrics_and_drag.test.ts` 与 `dock_manager.rs` Chromium 子表面归位单测；全仓升至 `0.3.1-beta.23`（`app.manifest` `0.3.1.23`）。

### `v0.3.1-beta.22` — `2026-12-20`（根治回复跟进左侧会话列表不翻页问题与【送达】对话直接跳过）

- **需求 1：回复跟进聊天列表自动翻页闭环（`engine/adapters/boss_electron.py`、`engine/followup_reply.py`、`engine/config_provider.py`）**：
  - **精确根因**：`_find_chat_conversation_list_scroller()` 仅依赖 UIA `ScrollPattern`（BOSS Electron Chromium 左侧虚拟列表通常不暴露或拒绝响应 `ScrollPattern`）且无后台 `WM_MOUSEWHEEL` 兜底，导致 `scroll_chat_conversation_list()` 首屏结束后立即返回 `scroller_not_found` 退出；同时旧逻辑在滚动到达 100% 时直接返回 `at_end=True` 并被 `run_once()` 立即 `break`，导致末页漏扫。
  - **多策略左侧列表滚动**：新增 `Win32BossBackend.scroll_render_point_wheel()`（不抢焦、不移动真实光标，先投递客户区 `WM_MOUSEMOVE` 再按物理屏幕坐标向渲染子窗投递 `WM_MOUSEWHEEL`），新增 `_resolve_chat_list_viewport()` 严格锁定左侧 42% 会话列表视口中心（绝不误滚右侧聊天正文）；升级 `reset_chat_conversation_list_top()` 与 `scroll_chat_conversation_list()`（优先响应正常的 UIA `ScrollPattern`，自动无缝回退后台 `WM_MOUSEWHEEL` 按视口高度 65%–80% 步幅翻页，再兜底 `ScrollItemPattern`，并支持无位移时 `boost=True` 加大步长重试）。
  - **健壮翻页状态机**：`FollowUpController.run_once()` 补齐启动前自动回顶、跨页稳定会话键去重、排除顶部置顶会话干扰后的连续严格早于日期下界截断（`is_chat_list_date_in_range()` 扩展支持 `today`/`yesterday`/`recent_3d`/`recent_7d`/`all`/自定义 `YYYY-MM-DD..YYYY-MM-DD` 并输出 `before_range_start` / `after_range_end`）、连续 2 次无新项或签名不变触底判定（中文日志「已翻页至列表底部」/「已到达设定日期范围之前」）、最大翻页上限与每页/每行/每步取消及异常冻结检查（尊重 `boss_window_lost_check_enabled`），以及面向 HR 零英文黑话的 `event.followup_progress` 翻页进度透出。
- **需求 2：【送达】对话列表零点击跳过 + 对话框内二次兜底（`engine/adapters/boss_electron.py`、`engine/followup_reply.py`、`apps/desktop/src/components/ReplyTab.tsx`）**：
  - **列表阶段零点击跳过**：`classify_chat_row_followup_state()`、`parse_chat_contact_row_texts()` 与 `extract_chat_conversations()` 精确识别 `[送达]`/`【送达】`/`［送达］` 前缀及独立「送达/已送达」状态标签，严防把候选人正文含「送达」（如「快递什么时候送达」「送达地址在哪里」）误判为状态标签；识别为 `sent_unread` 后在列表阶段直接跳过，零点击、不补抓、不回复、不发起加微，计入 `skipped` / `skipped_sent_unread` 并记录中文日志「跳过跟进：对方尚未查看（送达）」。
  - **对话框内二次兜底**：`extract_current_chat_dialog()` 与 `merge_chat_dialog_snapshots()` 保留每条我方气泡的 `delivery_status`（`delivered`/`read`/`unread`/`sending`）与 `last_recruiter_delivery_status`；`FollowUpController` 在点开对话后通过 `is_dialog_last_recruiter_message_delivered()` 二次复核，若因列表摘要截断才发现我方最新消息仍标「送达」，同样立即跳过且零发送、零加微。
  - **前端文案同步**：`ReplyTab.tsx`、`types/ipc.ts`、`lib/ipc.ts` 移除过时的「只读补抓手机聊天记录」描述，统一为「自动跳过【送达】未读对话，并自动向下翻页扫描设定日期范围内的【已读】未回（询问顾虑并引导加微）与待回复对话」，并在进度条展示「已翻页」「跳过送达」芯片（保持极简与零 `transition: all`）。
- **验证与升版**：新增 `tests/test_beta22_followup_scroll_and_skip_delivered.py` 并更新 `tests/test_reply_followup_engine.py`、`apps/desktop/tests/wave2a_ui_features.test.ts` 与全仓版本对齐单测；全仓升至 `0.3.1-beta.22`（`app.manifest` `0.3.1.22`）。

### `v0.3.1-beta.21` — `2026-12-20`（补齐「打招呼结果待确认」一键解除、问题反馈防英文码、跟进结束语跳过、设置页全收起与托管页三阶段渐进展开）

- **「打招呼结果待确认」一键解除闭环**：
  - **后端（`engine/greeting_quotas.py`、`engine/hosting_sidecar/server.py`）**：新增 `GreetingQuotas.list_pending()` / `resolve_pending()`；在 `system.health`、`run.status`、`event.run_state` 与新 RPC `run.pending_receipts` 中透传当前账号待确认回执摘要（`token`、`day`、`opened_at`、`opened_time`、`job_title`，零 PII/零原始哈希）；新增 `run.resolve_pending_receipt` RPC（接受 `{ token?, resolution: "sent" | "not_sent" }`，调用官方 `GreetingQuotas` 方法确认已发出计入配额或确认未发出释放占位配额，并同步清理挂起的 `greeting_receipt_pending` 暂停状态）；`run.start` 与 `run.resume` 遇 `greeting_receipt_pending` 时返回带 `code` / `pending_receipts` / `pending_count` 的结构化冲突载荷。
  - **前端（`PendingReceiptCard.tsx`、`HostingTab.tsx`、`lib/ipc.ts`、`types/ipc.ts`、`styles/app.css`）**：在托管页顶部内容流（绝不被折叠卡藏住、严禁置于折叠卡标题栏）展示温和醒目的中文确认卡片，提供「已发出，记为已招呼」与「未发出，清除状态并继续」双按钮一键解除阻断，零 `transition: all`。
- **问题反馈弹窗去技术英文码（`ErrorReportModal.tsx`、`App.tsx`）**：
  - 从报错条点击「反馈/上报」打开问题反馈弹窗时，不再将 `greeting_receipt_pending` 等原始英文错误码预填进可见「补充说明（可选）」输入框；原始技术详情仅静默附带在 `context_json` 诊断载荷中上报。
- **跟进回复识别明确礼貌结束语自动跳过（`engine/followup_reply.py`）**：
  - 新增 `is_recruiter_closing_message()` 与 `is_closing_farewell_dialogue()`，覆盖打扰告别类（`打扰您了`/`打扰了`/`打扰到您了`/`不打扰您了`/`抱歉打扰` 等）、祝福告别类（`祝您工作顺利`/`祝您找到满意`/`祝好`/`再见` 等）与婉拒收尾类（`暂时不太合适`/`暂不合适`/`年龄超出`/`有合适的再联系您` 等），仅当末尾消息为我方发出且末尾连续 1–2 条命中结束语时，在保留完整只读聊天记录归档上传后跳过发送跟进话术与加微请求并记录中文日志「跳过跟进：已礼貌结束沟通」；严防误伤「打扰一下，方便发份简历吗」「不好意思刚看到」「抱歉久等了」及候选人后续追问场景。
- **设置页默认全收起 + 托管页严格三阶段渐进展开（`SettingsTab.tsx`、`HostingTab.tsx`、`styles/app.css`）**：
  - 设置页全部 8 张折叠卡片（`平台账号`、`云端知识库与智能分析`、`操作安全与输入避让`、`高级设置（一般无需修改）`、`虚拟副屏与离线队列`、`版本更新`、`问题反馈`、`运行日志与诊断导出`）默认全部收起并统一「高级设置」卡片外框与内边距样式；
  - 托管页 4 张折叠卡片严格三阶段渐进展开：冷启仅展开第 1 项（`一键自检`）→ 自检全绿后仅展开第 2 项（`岗位映射填写`）→ 点击「开始托管」或接入已有运行态后展开第 3、4 项（`运行看板` + `候选人判断摘要`），用户随时可手动自由展开/收起任意卡片。
- **验证、本机清理与升版**：新增 `tests/test_beta21_pending_receipt_resolution.py`、`apps/desktop/tests/beta21_pending_receipt_and_error_modal.test.ts` 与 `tests/test_reply_followup_engine.py` 结束语回归单测；全仓升至 `0.3.1-beta.21`（`app.manifest` `0.3.1.21`）；备份并安全清理本机 `02:33:56` 遗留卡住令牌（保留全部 47 条 `sent` 记录）。

### `v0.3.1-beta.20` — `2026-12-20`（根治 `greeting_receipt_pending`、修复悬浮窗高 DPI 渲染错位与新增「BOSS 窗口丢失判断」开关）

- **任务 1：根治 `greeting_receipt_pending` 与面向 HR 纯中文映射**：
  - **现场精确根因**：只读核查 `ledger.sqlite3` 与 `greeting-quotas.sqlite3` 发现配额打招呼分支在 `dispatch()`（Chromium UIA `DoDefaultAction`）因点击触发按钮即时 DOM 变更抛出异常时直接 `raise _LoopHalt("greeting_receipt_pending")`，彻底跳过 `_verify_greeting_receipt()` 与 `assessments`/`candidates` 写入（仅留 `pending` 令牌与 `resume_attempts`），且未打印派发异常详情；同时旧回执超时仅 `2.5s`、未覆盖 `已沟通`/`已打招呼` 文案及浮层自动关闭后的唯一候选人卡片翻转校验。
  - **修复落地**：`engine/adapters/boss_electron.py` 扩展 `GREETING_BUTTON_NAMES` 支持 `已沟通`/`已打招呼` 并在 `extract_resume_overlay()` 按显式点击动作/侧边栏区域/紧凑尺寸择优，避开 `点击祖先实体` 包装节点；`engine/electron_greeting_loop.py` 升级 `_prepare_greeting_dispatch()` 自动优先 `InvokePattern`（当 Legacy 为祖先实体）并纳入 `focus_guard.self_input_scope()`，配额分支在 `dispatch()` 异常后严守单次点击不重发红线并继续执行 `_verify_greeting_receipt()`（支持 `5.0s` 超时、原地/刷新浮层/唯一卡片翻转校验与脱敏路由日志）；`phaseLabel.ts`、`friendlyError.ts`、`recordReasons.ts`、`HostingTab.tsx` 与 `server.py` 全面汉化，界面零裸露英文 `greeting_receipt_pending`。
- **任务 2：修复顶部悬浮窗（`HudBar`）175% DPI 缩放渲染错位与文字截断/重叠**：
  - **精确根因**：`tauri.conf.json` 旧 `minWidth=420/minHeight=40` 与仅调 Win32 `SetWindowPos` 未同步 Tauri/WebView2 客户区尺寸导致缩条后 WebView2 仍停留在展开态并被拦腰截断；`.hud-capsule__left` 缺 `overflow: hidden` 且 `.hud-status-label` 未固定 `flex-shrink: 0` 导致 `待机中` 与 `查 0 招 0` 水平重叠；待机态左侧状态与右侧阶段栏重复渲染 `待机中`。
  - **修复落地**：`tauri.conf.json` 放宽 `hud_bar` 最小尺寸至 `64×4`、`dock_geometry.rs`/`hud_bar.rs`/`dock_manager.rs` 按真实 DPI 缩放因子（100%–200%）精准换算物理宽高并同步 `hud_win.set_size`/`set_position` 与折叠前先行推送状态事件；`HudBarApp.tsx` 增加 `viewportHeight <= 24px` 瞬时折叠守卫并消除与左侧状态重复的右侧 `待机中`；`app.css` 新增 `@media (max-height: 24px)` 立即隐藏全部文字/按钮与零重叠单行 flex 布局（零 `transition: all`）。
- **任务 3：设置页新增「BOSS 窗口丢失判断」开关（默认勾选）**：
  - **全链路落地**：`config_provider.py` 新增默认 `True` 的 `boss_window_lost_check_enabled` 持久化字段；`anomaly_monitor.py`、`server.py`、`electron_greeting_loop.py`、`electron_auto_reply.py`、`followup_reply.py` 在关闭开关时跳过 `window_lost`/`tray_hidden` 告警、弹窗提醒与暂停（托管循环改为后台温和等待继续），保存关闭时即时清除已有 `window_lost` 告警，同时 100% 保持人机验证、登录失效、频控上限与 BOSS 原生错误弹窗冻结红线；`SettingsTab.tsx`、`App.tsx`、`types/ipc.ts`、`lib/ipc.ts` 提供实时持久化开关与面向 HR 的中文说明。
- **验证与升版**：新增 `tests/test_beta20_receipt_and_window_lost.py`、`apps/desktop/tests/beta20_hud_window_lost_and_receipt.test.ts` 与 `hud_bar.rs` 高 DPI 单测；全仓升至 `0.3.1-beta.20`（`app.manifest` `0.3.1.20`）。

### `v0.3.1-beta.19` — `2026-12-20`（根治推荐页切岗误报 `target_job_not_in_dropdown` 与完善切岗诊断）

- **实机 UIA 精确根因**：
  - `extract_recommend_header()` 在 BOSS Electron 实机 `headerWrap` 中因所有 `CT_GROUP` 均报告 `InvokePattern=True` 且按最大宽度优先，误选中 1652px 外层整行容器（`act="点击祖先实体"`）而非内层 830px 真实岗位下拉选择器（`act="点击"`）；
  - `extract_recommend_job_dropdown_options()` 在点击展开前将 `headerWrap` 下方的客户关系提醒横幅与「去更新」按钮（恰好 2 项）及嵌套 `c-resume` 文档控件误识别为下拉选项，使 `select_recommend_job()` 在外层容器静默空转后立即短路跳过三阶 `open_route` 并误报 `target_job_not_in_dropdown`；
  - `select_recommend_job()` 的 `target_job_not_in_dropdown` 返回字典遗漏 `open_route`/`option_route`/`elapsed_s`/`option_labels`，导致日志恒打印 `open_route=- option_route=- elapsed=0s`。
- **修复与验证落地**：
  - `engine/adapters/boss_electron.py`：重构 `extract_recommend_header()` 优先选择无子标签/横幅且具备显式 `点击` 动作的最紧凑 `CT_GROUP`（实机验证准确命中 830px 真实选择器，展开前下拉候选归零 `0`）；加固 `extract_recommend_job_dropdown_options()` 跳过嵌套 `CT_DOCUMENT`（`c-resume`）、过滤 `点击祖先实体`/裸 `CT_TEXT`/横幅文案并收紧相对选择器的水平对齐与宽幅校验；在 `select_recommend_job()` 引入展开前噪声快照隔离（`pre_open_noise_sigs`）、Escape 干净收起与完整诊断字段（`open_route`/`tried_open_routes`/`option_route`/`elapsed_s`/`option_labels`）；增强 `match_recommend_job_title()` 兼容空格、全半角标点与省略号截断；
  - `engine/electron_greeting_loop.py`：`recommend_job_sync` 与 `recommend_job_sync_recovery` 完整透传 `open_route`/`option_route`/`elapsed_s` 并在未命中时输出脱敏岗位选项摘要 `option_labels`；
  - 新增 `tests/test_beta19_recommend_job_switch.py` 覆盖真实 BOSS UIA 结构、展开前横幅与嵌套简历隔离、双向切岗与诊断输出；全仓升至 `0.3.1-beta.19`（`app.manifest` `0.3.1.19`），通过定向 Python/前端/Rust/隐私门禁并完成 `--features custom-protocol` 覆盖安装与验收。

### `v0.3.1-beta.18` — `2026-12-20`（回复明细完整聊天记录弹窗、根治组合键误标、推荐页切岗卡死与虚拟副屏死锁）

- **任务 1：回复明细点开个人查看完整聊天记录 + 根治「历史记录未含完整姓名/会话标识」误标**：
  - **精确根因**：BOSS Electron 当前全部会话均走 `composite` 组合标识（实查 `reply.sqlite3::auto_sent_ledger` 136/136 含 `conv_id` 与姓名、0/136 含 `native_conv_id`/`conversation_key`），而 `sent_reply_chat_linkage()` 仅在存在 `native_conversation_id` 时生成 `conversation_key`，`_persist_sent_reply()` 未保存 `conversation_id`，前端 `recordMeta.ts` 仅凭 `!rec.conversation_key` 即把所有正常新回复误判为 `legacyMissing`；
  - **后端落地**：`engine/electron_auto_reply.py` 新增 `conversation_messages` 表与 `record_conversation_messages()` / `lookup_conversation_id_map()`，在 `sync_opened_dialog_history()` 与 `_persist_sent_reply()` 持久化 `conversation_id` 及完整消息气泡；`engine/chat_archive.py` 新增只读 `read_conversation_messages()`；`engine/platform_client.py` 新增 4s 短超时只读降级 `fetch_candidate_chat_history()`；`engine/hosting_sidecar/server.py` 新增 `reply.conversation.detail` RPC，按时间正序合并去重本地抓取消息、`ChatArchive`、`sent_replies`、`auto_sent_ledger`、`handoffs` 与可选云端历史，并透传已交换信息与关联简历记录（`resume_record_id` / `has_resume_image` / `resume_record`），同时在 `reply.records.list` / `_flatten_takeovers` 补全 `conversation_id`；
  - **前端落地**：新增微信聊天气泡样式弹窗 `apps/desktop/src/components/ReplyConversationModal.tsx`（左侧候选人、右侧我方并标「托管回复 / 人工回复」与北京时间、顶部展示已交换信息与一键「查看简历截图」直达默认红绿高亮 `ResumeScreenshotModal`）；`ReplyTab.tsx` 为已回复与待人工卡片均接入点击候选人姓名与「查看聊天记录」入口；`recordMeta.ts` 修复 `legacyMissing` 判定并将极少数真正缺失姓名的旧记录提示软化为「早期记录信息较少」。
- **任务 2：根治推荐页打招呼中途切岗卡死（`job_selector_dropdown_empty` → `recommend_job_mapping_mismatch`）**：
  - **精确根因**：① `extract_recommend_job_dropdown_options()` 遍历推荐页时未跳过 `recommend-list`，15 张候选人卡片（约 900+ UIA 节点）在到达文档尾部的下拉弹层前即耗尽 `max_nodes=800` 截断；② 仅认 `CT_LIST_ITEM` 且未扫描 `extra_roots` 跨文档弹层容器；③ `select_recommend_job()` 在外层 `CT_GROUP` 选择器上调用 `dispatch_action()` 静默返回无异常但未真正弹开下拉框时从不降级，多轮 recovery 重复相同无效点击；
  - **修复落地**：在 `engine/adapters/boss_electron.py` 为 `extract_recommend_job_dropdown_options()` 增加 `recommend-list` 子树跳过、`max_nodes=1600`、多控件类型（`CT_LIST_ITEM`/`CT_MENU_ITEM`/`CT_BUTTON`/`CT_GROUP`/`CT_TEXT`）与 `extra_roots` 门户容器扫描及自适应几何校验；在 `select_recommend_job()` 增加切岗前残留浮层清理、三阶下拉展开策略（UIA Invoke → 混合 DPI 渲染点击 → 内部标题/箭头触发器点击）、选项点击未翻转兜底与详细诊断字段，并同步在 `engine/electron_greeting_loop.py` 输出切岗诊断日志。
- **任务 3：根治副屏切换问题（实机捕获 Parsec VDD 自死锁 + 最大化窗口跨屏移动）**：
  - **精确根因**：① `engine/virtual_display.py` 全局 `_session_lock = threading.Lock()`（非可重入），`activate_virtual_display()` / `ensure()` 持锁调用 `_Session.start()` → `_wait_monitor()` → `is_virtual_device()` → `classify_display_device()` → `_managed_virtual_devices()` 再次申请 `_session_lock`，造成同线程永久自死锁（`_Session.release()` 调 `_wait_no_virtual()` 亦同）；② `engine/adapters/boss_electron.py::move_window_to_monitor()` 对跨进程最大化 Electron 窗口发 `SW_RESTORE` 后未等待 `IsZoomed` 清除即 `SetWindowPos`，且未核验真实落屏即硬返回 `ok=True`；
  - **修复落地**：将 `_session_lock` 升级为 `threading.RLock()` 并在 DPI 变更及新副屏激活后补充短时稳定等待（本机实测 1.46s 点亮并精准对齐 `2560x1600@175%`、2.17s 干净卸载恢复单屏）；升级 `move_window_to_monitor()` 与 `recall_window_to_primary()` 等待 `IsZoomed` 解除、目标工作区安全复定位、必要时 `SetWindowPlacement` 原子兜底及真实显示器核验（落屏失败返回 `ok=False` 与中文指引）；修正 `apps/desktop/src-tauri/src/tray.rs` 副屏状态优先采信 RPC 真实返回。
- **测试、升版与本机覆盖安装**：
  - 新增 Python 单测 `tests/test_beta18_chat_jobswitch_display.py` 与前端单测 `apps/desktop/tests/beta18_reply_modal_and_meta.test.ts`；全仓升至 `0.3.1-beta.18`（`app.manifest` `0.3.1.18`），快进本地 `beta` 分支并完成本机覆盖安装与隔离真实库实测验证。

### `v0.3.1-beta.17` — `2026-12-20`（根治切副屏 30s 超时与记录读取不到、合并运行看板、全端去技术化与 S 型自检遮罩曲线）

- **P0 修复 1（需求 4）：根治「切换副屏错误」与 `RPC 'schedule.config.save' timed out after 30s`**：
  - **精确根因**：① `engine/hosting_sidecar/server.py` `serve_connection()` 原为单线程同步循环，`run.switch_display` 等慢操作阻塞整个 Named Pipe，导致同管道排队的 `schedule.config.save`（30s）与 `run.greeting_records`/`reply.records.list`（12s）队头饿死超时；② `_rpc_run_switch_display` 在整个 `_switch_to_secondary_display` 期间持有 `_boss_ui_lock` 且未纳入 Rust `LONG_RPC_TIMEOUT_SECS`（120s），叠加 `virtual_display.py::_Session.start()` 严苛的 `_right_of_primary`（`abs(top - ptop) <= 2`）在 `2560x1600` 屏幕上易触发 6 秒回滚失败；③ `_rpc_schedule_config_save` 同步调用 `check_hosting_schedule_tick()`，在活跃时段内直接走 `_rpc_run_start()` 争抢 `_boss_ui_lock`；
  - **修复落地**：引入 `ASYNC_RPC_METHODS` 线程池并发分发慢 RPC，轻量 RPC 始终毫秒级直出；虚拟副屏激活/对齐脱离 `_boss_ui_lock`，仅窗口移动使用 2s 有界锁；新增 `_usable_secondary_monitor` 容忍非重叠扩展屏；`_rpc_schedule_config_save` 改为 `_hosting_sched_wake` 异步唤醒；Rust `sidecar.rs` 与前端 `ipc.ts` 将 `run.switch_display` 纳入 120s 预算；新增 `apps/desktop/src/lib/friendlyError.ts` 翻译所有英文技术报错为 HR 友好中文（原始明细保留在诊断日志与反馈载荷）。
- **P0 修复 2（需求 5）：根治「招呼记录」与「回复记录」读取不到**：
  - **精确根因**：① 管道单线程阻塞导致 12s 记录超时；② `GreetingTab`/`ReplyTab` 在 `recordsNative` 尚未返回时发送 `records_account: ""`，触发后端 `"" != account_key` 误抛 `records_identity_changed` 且 `useRecordPage` 报错后永久停轮询；③ 本机最新一次运行（0 评估仅含控制记录）或重启后 `latest_run_id=None` 使默认 `scope="recent"` 返回空列表；
  - **修复落地**：前后端均兼容未就绪空串 `records_account`（仍严格拦截非空错配账号并双重校验当前平台身份）；`run.greeting_records` 在 `recent` 模式下定位最近一条含实际评估记录的运行，`reply.records.list` 在重启无内存 `latest_run_id` 时回溯最近一次回复运行/今日记录；两页默认展示「今日」记录。
- **UI / 交互 / 去技术化 / 动画（需求 1、2、3、6、7）**：
  - 移除「第一步」「第二步」徽章与文案；合并「托管操作」与「运行看板」为分层清晰的统一「运行看板」卡片；
  - 将「定时运行」移至「岗位映射填写」底部、「开始托管」按钮正上方（未勾选即立即启动，勾选则保存多时段并在时段内即刻启动或进入等待下个时段就绪态）；
  - 顶栏移除「已吸附」胶囊与虫子图标，在设置页新增独立「问题反馈」卡片，全端清理面向用户的技术词（`已吸附`/`全屏内嵌固定`/`虚拟副屏驱动`/`Bug`/`RPC`/`IPC`/`Sidecar`/`凭据`/`缓存`/`句柄`）；
  - 一键自检首项固定为 1.0 秒「启动自检程序」（`bootstrap_self_check`），Rust `fetch_overlay.rs` 遮罩进度条升级为「慢（0→13%）→ 加速（13→81%）→ 慢（81→91%→95.5% 渐近）」三段 S 型自适应波动曲线。
- **测试、升版与本机覆盖安装**：
  - 新增 Python 单测 `tests/test_beta17_display_records_selfcheck.py`、前端单测 `apps/desktop/tests/beta17_ui_and_selfcheck.test.ts` 与 Rust `fetch_overlay.rs` 三段 S 型曲线单测；全仓升至 `0.3.1-beta.17`（`app.manifest` `0.3.1.17`），快进本地 `beta` 分支并完成本机覆盖安装验证。

### `v0.3.1-beta.16` — `2026-12-19`（多时段定时运行、全站转人工清空提醒按钮与聊天页在线简历 `NameError`/无法关闭根治）

- **需求 1：托管按钮上方新增「定时运行」多时段板块与后台调度**：
  - `engine/hosting_schedule.py`、`engine/state_paths.py`、`engine/hosting_sidecar/server.py`：新增按账号持久化存储（`hosting_schedule.json`）、`schedule.config.get` / `schedule.config.save` RPC 与 12 秒后台轮询调度器；支持多时段（含跨零点与重叠时段逻辑或合并）、纯招呼 / 纯回复 / 招呼+回复模式自动启动与跨时段平滑切换、出时段安全自动停止并记中文日志、尊重同日同段手动停止/暂停不与用户打架、异常冻结告警下绝不强行自动启动；
  - `apps/desktop/src/components/HostingTab.tsx`、`lib/hostingSchedule.ts`、`types/ipc.ts`、`lib/ipc.ts`、`styles/app.css`：在 `托管操作` 卡片内容区启停按钮正上方新增「定时运行」板块（总开关、`+ 添加时段`、多行 `HH:MM–HH:MM`、`打招呼`/`回复` 复选框、防双不勾与同起止校验、开启态纯中文状态提示），遵守窄侧栏与折叠卡标题栏极简规范。
- **需求 2：全站所有转人工/待接管提示新增持久化「清空提醒」按钮**：
  - `engine/manual_reminders.py`、`engine/electron_auto_reply.py`、`engine/hosting_sidecar/server.py`：新增 `reminders.clear_manual`（`scope: "all" | "greeting" | "reply"`）；回复待接管通过 `handoffs.cleared_at` 列与账号水位线持久化清空（不删历史归档，新待接管自动置 `cleared_at=NULL` 重新计入）；招呼转人工持久化记录 `greeting_review_cleared_at` 水位线（不删 `assessments` 历史与云端数据，重启保持已清空，新转人工正常重新计数并恢复徽章）；
  - `apps/desktop/src/App.tsx`、`HostingTab.tsx`、`GreetingTab.tsx`、`ReplyTab.tsx`、`HudBarApp.tsx`：在运行看板、候选人判断摘要、招呼记录转人工提醒栏、回复页当前待人工卡片内容区工具栏及悬浮看板条统一提供「清空提醒」按钮并实时清零顶部 `招呼`/`回复` Tab 角标。
- **需求 3：根治聊天页打开在线简历后 `NameError` 与浮层无法自动关闭**：
  - **精确根因**：`engine/adapters/boss_electron.py:6940`（`extract_chat_resume_overlay`）与 `:7080`（`open_chat_online_resume`）调用了未在模块级定义的 `_bounds_available(...)`（仅在 `:14117` `_extract_chat_dialog_from_document` 内作为局部嵌套函数定义），导致打开聊天页在线简历后即抛 `NameError`；连带导致 `maybe_backfill_electronic_resume_on_exchange` 中 `opened_overlay` 为 `None` 且 `finally` 调 `extract_chat_resume_overlay()` 再次抛同一 `NameError` 被 `contextlib.suppress` 静默吞掉；同时修补 `open_chat_online_resume`（`:7066` 误调 `self.click_render_point_for_element`）与 `close_chat_online_resume`（`:7106`/`:7113` 误调不存在的 `self.send_escape_key_to_renderer()`）缺失 `self.backend` 前缀问题；
  - `engine/adapters/boss_electron.py`、`engine/electron_auto_reply.py`：将 `_bounds_available` 提升为模块级工具函数；改进补录异常日志输出脱敏后的 `{type(exc).__name__}: {exc}`，并在 `try...finally` 中以 `open_attempted` 追踪确保任一步异常必触发关闭；升级 `close_chat_online_resume()` 为三策略递增关闭（显式/右上角几何关闭按钮 UIA + 后台混合 DPI 渲染点击 → 向全部直接渲染器含 OOP iframe 与顶层窗发 `VK_ESCAPE` → 重扫关闭按钮 + 避开左导航的安全空白遮罩点击）并每步实效验证浮层消失；在 `open_chat_conversation()` 增加切换前及失败重试期的滞留简历浮层探测与自动关闭自救。
- **测试、升版与本机快测覆盖安装**：
  - 新增 Python 单测（`tests/test_beta16_schedule_reminders_resume.py`）与前端单测（`apps/desktop/tests/beta16_schedule_and_clear_reminders.test.ts`）；全仓版本与双锁文件统一升至 `0.3.1-beta.16`（`app.manifest` `0.3.1.16`），快进本地 `beta` 分支（`main` 零改动），完成 `--features custom-protocol` 本机快编覆盖安装（保留 `runtime/`）、安装后校验与非破坏性实机核验。

### `v0.3.1-beta.15` — `2026-12-19`（去技术标注、窗口失联系统提醒、顶栏仅留状态点、卡片标题极简化与看板统计口径澄清）

- **需求 1：去掉面向用户的技术标注类型文本**：
  - `apps/desktop/src/components/PlatformAuthGate.tsx`、`App.tsx`、`HostingTab.tsx`、`BossJobMappingPanel.tsx`、`SettingsTab.tsx`、`GreetingTab.tsx`、`ReplyTab.tsx`、`JobsTab.tsx`、`CloudJobSelectorCard.tsx`、`OnboardingBanner.tsx`、`ResumeScreenshotModal.tsx`、`ErrorReportModal.tsx`、`lib/selfCheckQueue.ts`、`lib/recordReasons.ts`、`lib/phaseLabel.ts`、`lib/ipc.ts`、`engine/hosting_sidecar/server.py`、`engine/anomaly_monitor.py`：清理登录页 `DPAPI`、吸附状态栏 `（DPI xxx%）`、自检项 `Win32 UIA3` / `PrintWindow` / `RAG` / `Parsec VDD` 及各页面可见术语，并新增前后端统一的阶段/暂停原因中文翻译，杜绝界面直接暴露 `已暂停 (window_lost)` 等蛇形英文状态码（保留版本号、产品名与诊断日志/上报载荷中的排错技术细节）。
- **需求 2：窗口失联弹出警告时同步触发单次 Windows 系统提醒**：
  - `engine/hosting_sidecar/server.py`：修复 `emit_health_alert` 在 `AnomalyMonitor` 先冻结运行后误判 `is_hosting_active()==False` 覆盖 `send_toast=False` 的缺陷；
  - `apps/desktop/src-tauri/src/alerts.rs`、`lib.rs`：新增 `AlertNotificationDeduper` 跨事件/IPC 去重与恢复重置机制，改进 `spawn_windows_toast` 为无静默吞错的 `NIM_ADD` + `NIM_MODIFY(NIIF_WARNING)` 两段式托盘通知并新增 `notify_system_alert` / `clear_system_alert_state` 命令；
  - `apps/desktop/src/lib/windowLostNotify.ts`、`App.tsx`、`AnomalyAlertBanner.tsx`：接入 `WindowLostNotificationTracker` 状态跃迁去重触发，并适配窗口失联警告卡文案与「继续托管」按钮（保留人机验证零绕过文案）。
- **需求 3：主侧边栏顶栏去掉 App 图标，仅显示状态圆点**：
  - `apps/desktop/src/App.tsx`、`styles/app.css`：移除主侧边栏顶栏左侧 `BrandCloudIcon`，仅展示 10px 红/黄/绿状态点 + `招呼托管`（保留登录窗、托盘及 exe 图标）。
- **需求 4：全站可折叠卡片标题栏极简化**：
  - `apps/desktop/src/components/CollapsibleCard.tsx`、`HostingTab.tsx`、`BossJobMappingPanel.tsx`、`GreetingTab.tsx`、`ReplyTab.tsx`、`SettingsTab.tsx`、`JobsTab.tsx`、`CloudJobSelectorCard.tsx`、`styles/app.css`：全站所有可折叠卡片标题栏统一只保留 `[步骤徽章(如有)] + [icon] + [完整不截断大标题] + [右侧折叠箭头]`，将按钮、分段切换器与状态药丸全部迁入内容区顶部工具条（`.card-body-toolbar`）。
- **需求 5：消除运行看板数据统计歧义并修准前后端统计口径**：
  - `apps/desktop/src/components/HostingTab.tsx`、`HudBarApp.tsx`、`lib/ipc.ts`、`types/ipc.ts`、`styles/app.css`：运行看板顶部改为两列宽卡展示「列表判断 x 次」与「消耗查看次数 x 次」，下方单行 5 格排列「已招呼 / 已跳过 / 转人工 / 已回复 / 待接管」；
  - `engine/hosting_sidecar/server.py`、`engine/electron_greeting_loop.py`：修准 `本次 / 今日 / 累计` 三维度 `judged`（列表判断总次数）与 `viewed`（实际点开电子简历次数 = `electronic_opened_at IS NOT NULL` / `electronic_opened`）分离计数，列表阶段直接跳过绝不计入消耗查看次数。
- **测试、升版与本机快测覆盖安装**：
  - 新增 Rust 单测（`alerts.rs` 2 项）、前端单测（`apps/desktop/tests/beta15_ui_polish_and_metrics.test.ts`）与 Python 单测（`tests/test_beta15_metrics_and_alerts.py`）；全仓版本与双锁文件统一升至 `0.3.1-beta.15`（`app.manifest` `0.3.1.15`），快进本地 `beta` 分支（`main` 零改动），完成 `--features custom-protocol` 本机快编覆盖安装（保留 `runtime/`）、安装后校验与非破坏性实机复核。

### `v0.3.1-beta.14` — `2026-12-19`（首次启动 BOSS 必全屏且外挂默认固定 + 仅同步虚拟副屏分辨率与 DPI 缩放、实体副屏零干涉）

- **核心功能 1：首次启动 BOSS 必全屏（当前显示器最大化）且外挂平台默认固定展开**：
  - `apps/desktop/src-tauri/src/dock_geometry.rs`、`dock_manager.rs`：新增 `is_ready_boss_main_window`、`BossFirstLaunchGuard`（`3200ms` 观测窗 / 最多 4 次重试 / `250ms` 冷却防 Electron 冷启动回弹）及 `DockStateMachine::force_pin_expanded_for_first_launch()`；支持识别并先 `SW_RESTORE` 再 `SW_MAXIMIZE` 最小化态 BOSS（保持于当前显示器，严禁拉回主屏），过滤无标题与 `WS_EX_TOOLWINDOW` 窗体；覆盖登录后首次接入、主动唤起（优先复用已有窗口避免双实例弹窗）及 BOSS 重启新 PID 全路径；稳态后或检测到拖拽/手动取消固定/收起立刻让权不抢夺窗口；
  - `apps/desktop/src/lib/dockSync.ts`、`App.tsx`、`lib/ipc.ts`、`engine/adapters/boss_electron.py`：建立 Rust → React / 顶部固定按钮（`aria-pressed` / `data-dock-pinned`）/ `localStorage` 单向同源同步，防止初始化发旧 `pinned=false` 覆盖宿主状态；Python `wake_from_tray()` 补全无标题闪屏跳过与当前显示器最大化；保留未登录独立居中登录窗、顶部 7px 悬浮条与副屏托管不变量。
- **核心功能 2：仅同步虚拟副屏分辨率与缩放为主屏一致，实体副屏零干涉**：
  - `engine/virtual_display.py`：新增 `display_device_metadata()`、`classify_display_device()`、`is_confirmed_virtual_display()`、`select_best_display_mode()`、`compute_dpi_scale_plan()`、`ensure_vdd_config_resolution()` 与 `sync_virtual_display_to_primary()`，通过 Windows `QueryDisplayConfig` + `DISPLAYCONFIG_DEVICE_INFO_GET_DPI_SCALE`/`SET_DPI_SCALE`（严格钳制 `[min_rel, max_rel]`）实现仅针对已确认虚拟副屏的幂等分辨率与 DPI 对齐；主屏（`DISPLAY_DEVICE_PRIMARY_DEVICE`）与全部实体/未知副屏严格 100% 只读零干涉；支持安全降级与结构化状态码（`virtual_display_aligned` / `virtual_display_already_aligned` / `physical_monitor_untouched` / `virtual_display_align_fallback`）；
  - `engine/hosting_sidecar/server.py`：在一键自检「副屏 / 虚拟副屏检测」与虚拟副屏切换链路接入幂等对齐，并在文案中清晰区分「实体副屏不干涉」与「虚拟副屏已对齐主屏」。
- **测试、升版与本机快测覆盖安装**：
  - 新增 Rust 单测（`dock_geometry.rs` 4 项、`dock_manager.rs` 1 项）、前端单测（`apps/desktop/tests/beta14_first_launch_dock_sync.test.ts` 4 项）与 Python 单测（`tests/test_beta14_boss_launch_and_vdd_sync.py` 9 项）；全仓版本与双锁文件统一升至 `0.3.1-beta.14`（`app.manifest` `0.3.1.14`），快进本地 `beta` 分支（`main` 零改动），完成 `--features custom-protocol` 本机快编覆盖安装（保留 `runtime/`）、安装后校验与非破坏性实机复核。

### `v0.3.1-beta.13` — `2026-12-19`（八项综合改版与根因修复：双加微去重、口语精简、托管/人工回复溯源与改名、已交换真实联系/简历信息、交换后简历查重回填、推荐双阶段筛选、顶部 7px 自动缩边三色悬浮条与副屏浮层卡顿根治）

- **需求 1 & 2：根治双加微引导重复 + 口语化 HR 精简表达**：
  - `engine/combined_reply/backend/scripts/segmentation.py`、`cloud.py`、`engine/followup_reply.py`：扩展 `WECHAT_INTENT_RE` 覆盖口语加微变体（`加个微`/`加微`/`加下微`/`加v`/`企微`/`v信` 等），建立幂等 `deduplicate_reply_segments()` 消除同气泡与跨气泡重复加微引导及连续重复顾虑追问；收敛回复至口语化 HR 1–2 短气泡（上限 3、约 10–28 字）。
- **需求 3：回复来源持久化溯源 + 看板文案统一「托管回复 / 人工回复」**：
  - `engine/electron_auto_reply.py`、`engine/record_linking.py`、`engine/platform_client.py`、`engine/hosting_sidecar/server.py`：新增 SQLite `auto_sent_ledger` 记录托管已发气泡，回填归档时准确区分 `auto_rag`/`auto_followup`（托管回复）与真实 HR 人工输入 `manual`（人工回复），并确保候选人消息永不误标 `manual_takeover`；
  - `apps/desktop/src/lib/recordMeta.ts`、`ReplyTab.tsx`、`types/ipc.ts`：统一将 `auto_rag`/`auto_followup`/`fallback`/`自动 RAG` 展示为「托管回复」，将 `manual`/`manual_takeover`/`人工接管` 展示为「人工回复」，并保留「待人工」接管流程。
- **需求 4：已交换真实微信 / 电话 / 简历文件名提取、持久化与看板展示**：
  - `engine/combined_reply/backend/scripts/reply_records.py`、`engine/electron_auto_reply.py`、`engine/chat_archive.py`、`engine/record_linking.py`、`engine/hosting_sidecar/server.py`：提取真实微信号、手机号及附件简历文件名并写入 SQLite `conversation_exchanges`、透传至 `ingest_chat` 与 `reply.records.list` / `run.greeting_records` RPC；
  - `apps/desktop/src/lib/recordMeta.ts`、`ReplyTab.tsx`、`GreetingTab.tsx`：前端展示真实 `exchanged_wechat` / `exchanged_phone` / `exchanged_resume`，兼容状态占位符与旧布尔字段降级显示，空态明确展示「暂无」。
- **需求 5：联系交换后云端简历查重与多页电子简历自动回填**：
  - `engine/platform_client.py`、`engine/electron_auto_reply.py`、`engine/adapters/boss_electron.py`：在微信/电话/简历交换触发后调用 `GET /api/v1/desktop/candidate-resume-status`（404 安全降级），未入库时自动打开在线简历完成多页拼接、RapidOCR 与词库红绿关键词高亮及 WebP 上传，并在 `finally` 中强制关闭浮层避免滞留。
- **需求 6：词库 `list_filters` 推荐页双阶段自动筛选**：
  - `engine/hr_job.py`、`engine/adapters/boss_electron.py`、`engine/electron_greeting_loop.py`：阶段 1 打开推荐筛选面板先清空旧条件再勾选目标项（跳过年龄滑块、遇 VIP 弹窗/锁图标安全降级），阶段 2 在点开简历前于列表卡片阶段预判年龄、期望薪资与 VIP 性别条件。
- **需求 7：顶部悬浮看板条贴顶 7px 自动缩边 + 左侧三色状态指示**：
  - `apps/desktop/src-tauri/src/hud_bar.rs`、`dock_geometry.rs`、`dock_manager.rs`、`lib.rs`：新增 `HudBarController` 与原生 Win32 光标区域轮询，平时将 `hud_bar` 原生窗口缩为贴顶 7px 细线避免遮挡上方标签栏，鼠标移入展开完整胶囊并支持严重红警短暂弹开；
  - `apps/desktop/src/components/HudBarApp.tsx`、`lib/ipc.ts`、`styles/app.css`：左侧统一展示三色状态指示（绿 `running` / 黄 `paused`・`idle` / 红 `error`・`frozen`・`captcha` 及严重告警），同步补充 `beta13_hud_and_reply_ui.test.ts`。
- **需求 8：根治副屏 30s 简历浮层卡顿（`overlay_stuck_same_candidate`）**：
  - `engine/adapters/boss_electron.py`、`engine/electron_greeting_loop.py`：修复 175%/100% 混合 DPI 与负虚拟桌面 X/Y 坐标转换、多渲染器/停靠 HWND 后台点击与 `VK_ESCAPE` 派发、`dismiss_resume_overlay_fallback` 对 `win.rect` 变化的容错、负 Y 坐标下 `extract_resume_overlay` 裁剪与延迟加载 iframe `is_canvas_only` 判定。
- **全仓版本升至 `0.3.1-beta.13`、跨层契约联调、定向门禁与本机覆盖安装**：
  - 对齐 `recordMeta.ts` 对 `manual_takeover` 与后端状态占位符（`已交换简历`/`已交换微信`/`已交换电话`）的解析及 `HudBarApp.tsx` `captcha`/轮询告警同步；全仓 16 处版本号/双锁文件/测试断言与 `app.manifest`（`0.3.1.13`）统一同步，快进本地 `beta` 分支（`main` 零改动），通过定向 Python/前端/Rust 门禁、`privacy_gate`（0 findings）及 `--features custom-protocol` 本机快编覆盖安装、配对校验与隔离 Sidecar 探针核验。

### `v0.3.1-beta.12` — `2026-12-18`（Item #131 八项综合改版：均衡分段与分条归档、自检动画与首项遮罩、移除闲置自动抓数、跟进 UI 收口与话术改版、联系交换标签、安全双向串联与换微申请卡防误回）

- **需求 1：超过 3 段回复均衡智能分段 + 老聚合归档分条上传**：
  - `engine/combined_reply/backend/scripts/segmentation.py`、`engine/electron_auto_reply.py`：重构 `split_reply_text()` 保留 `？`/`！` 语气边界，新增 `join_reply_clauses()` 与基于动态规划字数均衡划分的 `balance_reply_segments(max_segments=3)`，避免前两段极短第三段堆砌或压成 1 段，同气泡多句严格使用中文标点衔接（严禁裸空格）；
  - `engine/combined_reply/backend/scripts/cloud.py`：`_dispatch_chat_ingest()` 与 `commit_deferred_side_effects()` 支持 `reply_segments` / `sent_reply_segments`，多段回复逐条生成独立 `recruiter` 消息上传至 `/api/v1/chats/ingest`，向下兼容单段。
- **需求 2：一键自检平滑折叠/展开动画 + 第 1 项亮起即启动遮罩**：
  - `apps/desktop/src/components/CollapsibleCard.tsx`、`apps/desktop/src/styles/app.css`：改为 `grid-template-rows: 0fr ↔ 1fr` + `overflow: hidden` + `opacity` 显式属性平滑过渡（遵循 `prefers-reduced-motion` 且零 `transition: all`）；
  - `engine/hosting_sidecar/server.py`、`apps/desktop/src-tauri/src/fetch_overlay.rs`：自检第 1 项 `boss_proc` 开始时即发射 `event.boss_jobs_fetch_state(phase="started")`，发现窗口后通过 `phase="update_target"`（`preserve_progress=true`）无重置贴合窗口，内层拉岗复用外层遮罩不早关，直至自检结束/失败/取消在 `finally` 中平滑关闭。
- **需求 3：彻底去掉闲置时自动抓取日报/昨日业绩数据**：
  - `engine/hosting_sidecar/server.py`：移除 `_periodic_flush_loop` 闲置自动触发与自检结束自动调度，`schedule_background_yesterday_performance_sync()` 禁用返回 `False`，保留用户显式手动调用 `boss.sync_yesterday_performance` / `boss.fetch_daily_performance` RPC 能力。
- **需求 4 & 5：回复跟进统一收口到「回复设置」+ 区分已读未回与我方未回改版**：
  - `apps/desktop/src/components/ReplyTab.tsx`、`BossJobMappingPanel.tsx`、`HostingTab.tsx`：将「跟进回复」卡片及「招呼结束后跟进 / 每日定时 HH:MM 跟进」全部统一收口至「回复」Tab →「回复设置」，彻底移除托管页与回复记录页中的重复入口；
  - `engine/followup_reply.py`、`engine/combined_reply/backend/scripts/cloud.py`：「对方已读未回」改版为询问顾虑 + 结合聊天上下文与岗位核心条件轻度补充 + 强调引导加微并主动发起换微申请（已换微信则跳过），经标准 `question`/`conversation` 字段兼容线上 `/api/v1/knowledge/query`；「我方未回」走正常解答并支持自然契机加微引导与换微。
- **需求 6 & 7：联系交换多标签 + 沟通过与已打招呼安全双向串联**：
  - `engine/record_linking.py`、`engine/electron_auto_reply.py`、`engine/combined_reply/backend/scripts/reply_records.py`、`engine/hosting_sidecar/server.py`：全途径识别并持久化 `wechat_exchanged` / `phone_exchanged` / `resume_exchanged`（兼容老记录回填）；在同账号作用域内优先按 `candidate_uid`/`native_candidate_id`/`native_geek_id`/`conversation_key` 精确关联，兜底仅在双方均为非脱敏精确原名且同岗位或全局唯一无重名歧义时关联；回复记录透出 `greeted`/`greeted_at`/`greet_job_title`/`greet_score`/`greet_record`，招呼记录透出 `replied`/`reply_count` 与交换标签；
  - `apps/desktop/src/components/ReplyTab.tsx`、`GreetingTab.tsx`、`types/ipc.ts`、`styles/app.css`：回复记录支持同时展示「已换微信 / 已换电话 / 已换简历」及可点击打开简历快照弹窗的「已打招呼」标签；招呼记录展示「已沟通」与联系交换标签。
- **需求 8：根治交换微信同意后误读申请卡片并回复「当然同意」**：
  - `engine/adapters/boss_electron.py`、`engine/electron_auto_reply.py`、`engine/combined_reply/backend/scripts/cloud.py`：新增 `classify_exchange_card_text()` 精准区分交换申请卡片（含 `我想要和您交换微信，您是否同意\n拒绝\n同意`）与已交换结果卡片（`[交换微信]`/`的微信号`/`复制微信号`），严禁进入 `messages` 或送入 RAG/LLM；检测到刚同意/新交换出微信号卡片时，从多样口语化 `WECHAT_EXCHANGED_ACK_POOL` 轮换发出收微引导（确认收到微信号 + 合理理由请对方主动加我方微信），持久化防重并同步标记 `wechat_exchanged=True`。
- **全仓版本升至 `0.3.1-beta.12`、定向门禁与本机覆盖安装**：
  - 全仓版本号、双锁文件与 `app.manifest`（`0.3.1.12`）统一同步；新增 `tests/test_beta12_eight_improvements.py` 覆盖全部 8 项改动，通过定向 Python/前端/Rust 单元测试、`privacy_gate`（0 findings）与 `--features custom-protocol` 本机快编覆盖安装及配对/管道/实机启动核验。

### `v0.3.1-beta.11` — `2026-12-18`（根治启动仅见托盘图标无界面缺陷、增加 release 前端嵌入编译守卫并全面加固窗口显隐不变量）

- **现场无损实机诊断证据锁定根因**：
  - 实机捕获运行中的 `0.3.1-beta.10` 进程与窗口状态：主窗 `招呼托管平台桌面端`（`Class='Tauri Window'`）处于 `IsWindowVisible=False`、`IsIconic=False`、初始尺寸 `380x760`、`ExStyle=0x00040110`（从未被 `set_standalone_auth_mode` 切换），其 WebView2 子窗 `Chrome_WidgetWin_1` 标题为 `localhost` 且渲染进程 CPU 停滞；
  - 对比 `beta.9`（`4,076,544` bytes，内嵌 `assets/index-*.css/js`）与 `beta.10`（`3,916,800` bytes，缺少 `assets/index-*`），结合 `tauri-2.13.1` 与 `tauri-build-2.8.1` 机制 100% 证实：`beta.10` 快编未启用 `tauri/custom-protocol` 特性，导致即使 `--release` 也按 `DEP_TAURI_DEV=true` 编译、跳过前端静态资源嵌入并将 WebView2 导向 `http://localhost:1420`；同时 `main` 窗口初始 `visible:false` 配合无超时的 `bootstrap_hold(true)` 导致前端未就绪时窗口永久隐藏、托盘点击在 BOSS 未启动时触发 `SW_HIDE`、单实例二次启动静默退出不唤醒主窗。
- **编译期防呆守卫与窗口显隐不变量全面加固**：
  - `apps/desktop/src-tauri/Cargo.toml`、`build.rs`、`src/startup.rs`：显式声明 `[features] custom-protocol = ["tauri/custom-protocol"]`；`build.rs` 新增 `verify_release_frontend_bundle()`，强制拒绝任何未启用 `custom-protocol` 或缺少非空 `../dist/index.html` 与 `../dist/assets/*.js` 的 `release` 编译，`startup.rs` 同步增加生产配对防呆守卫；
  - `apps/desktop/src-tauri/src/dock_geometry.rs`、`dock_manager.rs`、`lib.rs`：新增 `compute_floating_sidebar_rect()`、`is_rect_visibly_on_monitor()` 与 `ensure_sidebar_rect_visible()` 杜绝离屏或 0 宽不可见；新增 `show_and_focus_main_window()` 与 `ensure_main_window_visible()` 命令及 1.5s Rust 启动可见性看门狗；已登录且 BOSS 关闭或最小化时自动在主屏有效工作区展示可见浮窗侧栏并保留任务栏入口，BOSS 恢复后无缝回切伴生磁吸；
  - `apps/desktop/src-tauri/src/tray.rs`、`single_instance.rs`：托盘菜单首位新增「显示主窗口」，左键单击/双击托盘 100% 解除隐藏/最小化、钳制回有效工作区并置前唤起；单实例新增命名唤醒事件 `Local\BossHostingDesktop_ActivateWindow` 与 `AllowSetForegroundWindow(ASFW_ANY)`，二次启动强制唤醒并置前已有主窗/登录窗；
  - `apps/desktop/src/App.tsx`、`lib/ipc.ts`、`components/ErrorBoundary.tsx`：冷启动 450ms 自动兜底显现加载窗、`platformStatus()` 独立优先水合不被其他 RPC 阻塞、`ErrorBoundary` 崩溃自动调用 `showMainWindow()` 保证可见；
  - 补充 Rust 单元测试（`dock_geometry`、`dock_manager`、`tray`、`single_instance`）及前端契约单测（`apps/desktop/tests/auth_gate.test.ts`）。
- **全仓版本升至 `0.3.1-beta.11`、本机快编覆盖安装与实机可见性复验**：
  - 全仓 8 处版本号/锁文件/清单与前端回退常量统一升至 `0.3.1-beta.11`（`app.manifest` `0.3.1.11`），提交至 `agarcabin/fix-030-desktop-integration` 并快进本地 `beta` 分支（`main` 零改动），完成 `--features custom-protocol` 本机 GNU 快编成对覆盖安装、三项基础核验及真实启动窗口可见性 Win32 实测。

### `v0.3.1-beta.10` — `2026-12-18`（修复截图简历「关键词标注」归一化坐标缩放缺陷并确保默认勾选开启与层级清晰）

- **前后端链路与本机实测核查（`%LOCALAPPDATA%\BossHostingDesktop\ledger.sqlite3`）**：
  - 只读核查本机台账 `assessments` 表实跑记录，确认 `engine/resume_ocr.py` `build_resume_highlights()` 产出的 `resume_highlights`（`version: 1`、`image_width`、`image_height`、`items`）中 `x/y/w/h` 为 `[0.0, 1.0]` 归一化比例坐标，且 `run.greeting_records`、`run.status.recent_outcomes` 与 `run.resume_image` 返回字段与 `apps/desktop/src/types/ipc.ts` 100% 一致；
  - 排查 `apps/desktop/src/components/ResumeScreenshotModal.tsx`、`GreetingTab.tsx`、`HostingTab.tsx` 确认无 `localStorage` 关闭偏好残留，`showHighlights` 初始值为 `true` 且在打开弹窗/切换候选人时于 `useEffect` 重置为 `true`；
  - **定位渲染根因**：`ResumeScreenshotModal.tsx` `getPositionedHighlights()` 对所有坐标一律执行 `(x / imgW) * 100` 与 `(y / imgH) * 100`，导致真实归一化坐标（如 `x=0.2866, y=0.3356`、`image_width=1140, image_height=1460`）被二次除缩成 `0.025% × 0.023%` 并挤在左上角 `(0%, 0%)`，用户视觉上无法看到正确位置的红绿框。
- **前端渲染与样式修复**：
  - `apps/desktop/src/components/ResumeScreenshotModal.tsx`：新增 `isNormalizedHighlightPayload()`，对归一化 `[0.0, 1.0]` 坐标直接按 `val * 100%` 定位（兼容缺失宽高场景），同时保留大于 `1.0` 的像素坐标 `/ imgW * 100%` 向后兼容；近顶边高亮（`topPct < 3%`）角标自动内收（`resume-hl-corner--inside`）防被滚动容器上缘裁切；
  - `apps/desktop/src/styles/app.css`：为 `.resume-hl-layer` 显式设置 `z-index: 2`、激活/悬停高亮框设置 `z-index: 3`、`.resume-hl-corner` 增加 `pointer-events: none` 与 `.resume-stage-scroll` 增加 `padding-top: 14px`（严守零 `transition: all`）；
  - `apps/desktop/tests/wave2a_ui_features.test.ts`：补充基于真实 `ledger.sqlite3` 归一化坐标契约、`aria-pressed="true"` 默认开启、`resume-highlight-layer` 渲染位置、像素坐标兼容及 CSS 层级检查的单测。
- **全仓版本升至 `0.3.1-beta.10`、本机快编覆盖安装与复验**：
  - 全仓 8 处版本号/锁文件/清单与前端回退常量统一升至 `0.3.1-beta.10`（`app.manifest` `0.3.1.10`），提交至 `agarcabin/fix-030-desktop-integration` 并快进本地 `beta` 分支（`main` 零改动），完成本机 GNU 快编成对覆盖安装与三项安装后核验。

### `v0.3.1-beta.9` — `2026-12-18`（根治休息后切岗 UIA 失效自暂停、修复全量聊天上传 422 枚举并补全脱敏错误日志与 403 指数退避）

- **根治休息后切岗 UIA 失效导致的 `recommend_job_mapping_mismatch` 自暂停**：
  - `engine/adapters/boss_electron.py`：`extract_recommend_header()` 新增 `use_cache=False` 活树直读路径；`ensure_recommend_page()` 新增 `force_refresh` 主动刷新入口；`select_recommend_job()` 检测到 COM `-2147220992`（`UIA_E_ELEMENTNOTAVAILABLE` / `UIA_E_ELEMENTNOTENABLED`）或 `uia3_action_dispatch_failed` 时立即丢弃陈旧引用、重绑最新 BOSS 窗口与 `recommend_frame` 并重枚举岗位下拉控件，UIA3 仍失败时安全降级为最新 `BoundingRectangle` 坐标点击（支持后台渲染窗 `ScreenToClient` 校准与窗口边界校验），仍未切岗时刷新推荐页进行最多 3 轮渐进恢复；
  - `engine/electron_greeting_loop.py`、`engine/hosting_sidecar/server.py` 与 `apps/desktop/src/components/HostingTab.tsx`：当 `recommend_job_sync` 返回 `ok=False` 时严禁落入旧岗继续扫描或处理候选人，立即进入多轮 `_recover_recommend_job_sync()` 恢复；打招呼前偶发检测到 `recommend_job_mapping_mismatch` 时先关闭旧岗简历并自动触发切岗纠偏复核，仅多轮恢复彻底耗尽（或遇到人机验证/页面异常）时才安全暂停并给出清晰中文原因与恢复建议；多岗轮转上报候选人同步携带当前映射的 `company_id`/`job_id`。
- **修复全量聊天记录上传 HTTP 422 枚举不匹配 + 脱敏错误日志与 403 退避**：
  - 现场只读排查确认 `%LOCALAPPDATA%\BossHostingDesktop` 的 `platform_retry_queue.json` 为空、`run_telemetry.sqlite3` 无积压/死信、`boss_history/` 保留 4 份 `403 organization_assignment_required` 待重传批次；`0.3.1-beta.8` 中 12 次 `全量聊天记录上传异常` 根因为 `_build_full_ingest_messages()` 发送了平台 `ChatMessageIn` 未允许的 `source="observed"` / `sent_status="observed"` 导致 HTTP 422；
  - `engine/electron_auto_reply.py` 与 `engine/platform_client.py` 统一将聊天消息归档字段规范为合法枚举（`source` ∈ `auto_rag|manual|fallback|greeting`，`sent_status` ∈ `sent|delivered|failed|received`）并做长度夹紧；新增 `sanitize_platform_error_detail()` / `format_platform_error_diag()`，统一在全量聊天记录上传异常、简历截图上传异常（`resume_asset_upload`）与相关 `PlatformClientError` 告警中输出脱敏后的 `status=<HTTP状态码> detail=<简短服务端错误码>`；
  - `engine/hosting_sidecar/server.py` `flush_boss_history_cache()` 对持久化 `403` 增加指数退避（120s 起步倍增至 3600s）与同签名重复 WARN 降噪，并在退避到期服务端升级恢复或用户重新登录（`operation_person_stamp` 变化）时自动清空退避恢复冲刷。
- **全仓版本升至 `0.3.1-beta.9`、定向单测与本机快编覆盖安装**：
  - 新增 `tests/test_beta9_uia_sync_and_upload_diag.py` 覆盖 5 类回归场景；全仓 8 处版本号/锁文件/清单与前端回退常量统一升至 `0.3.1-beta.9`（`app.manifest` `0.3.1.9`），提交至 `agarcabin/fix-030-desktop-integration` 并快进本地 `beta` 分支（`main` 保持零改动）；完成本机 GNU 快编成对覆盖安装（保留 `runtime/` 及 `rapidocr-onnxruntime`）并通过全部三项安装后核验。

### `v0.3.1-beta.8` — `2026-12-18`（Wave 2b：补齐本机内置 `rapidocr-onnxruntime`、汇总 Wave 1 + Wave 2a 统一升版并完成本机快编覆盖安装）

- **全仓版本统一升至 `0.3.1-beta.8`**：
  - 同步更新 `apps/desktop/package.json`、`apps/desktop/package-lock.json`、`apps/desktop/src-tauri/tauri.conf.json`、`apps/desktop/src-tauri/Cargo.toml`、`apps/desktop/src-tauri/Cargo.lock`、`apps/desktop/src-tauri/app.manifest`（`0.3.1.8`）、`engine/version.json`、`engine/updater.py` 及前端默认版本回退常量与版本对齐测试，并将本地 `beta` 分支快进至 `0.3.1-beta.8` 提交（`main` 保持 `b2d1592` 零改动）。
- **本机内置 Python 补齐 `rapidocr-onnxruntime` 并完成快编成对覆盖安装**：
  - 在 `C:\Users\Ivan\AppData\Local\Programs\Boss Hosting Desktop\runtime\python\python.exe` 中安装 `rapidocr-onnxruntime>=1.4.0` 并验证导入通过；
  - 备份旧安装目录后，复用本机 Rust GNU 工具链与增量缓存完成 `0.3.1-beta.8` release 快编并成对覆盖安装 `boss-hosting-desktop.exe`、`engine/` 与 `WebView2Loader.dll`（完整保留 `runtime/`）；
  - 实机通过 `--verify-installed-pair`、`scripts/test-bundled-sidecar.ps1`（`0.3.1-beta.8` / `beta`）及覆盖后内置 Python `rapidocr_onnxruntime` 导入复验。

### 未发版集成更新 — `2026-12-18`（Wave 2a：合并两路后端、红绿高亮截图简历弹窗、窄侧栏防裁切、自检流畅步进动画与全绿块、BOSS 原生半透明遮罩与跟进回复 UI）

- **合并 Wave 1 两路后端分支**：
  - 将 `agarcabin/desktop-reply-followup`（`78539d4`，跟进回复引擎 `engine/followup_reply.py`、5 个 `followup.*` RPC、`event.followup_progress`、全量聊天记录同步与微信→手机→简历自动交换三阶梯）完整合并入 `agarcabin/fix-030-desktop-integration`，整合 `engine/state_paths.py`、`engine/hosting_sidecar/server.py` 与 `engine/platform_client.py` 交集，零丢失保留两路全部功能、事件与单测。
- **点击具体候选人打开带红绿关键词高亮的截图简历（需求 4、5）**：
  - Sidecar 新增受控路径隔离的 `run.resume_image` RPC（仅允许读取本机 `resume-capture-cache` / `resume-archive` 内 `.webp/.png/.jpg` 图片并拒绝重解析点与路径越界），`_query_greeting_records()` 透传 `resume_image_url` 与 `resume_summary`，`tauri.conf.json` CSP `img-src` 放行 `https:` 以兼容云端 COS 预览回退；
  - 新增 `apps/desktop/src/components/ResumeScreenshotModal.tsx`，按「本地缓存 WebP > 云端 COS `resume_image_url` > 结构化电子简历与判定摘要」优先级加载；在干净原图上叠加透明红/绿矢量高亮层（绿框+正分角标、红框+减分/否决角标）、默认开启「关键词标注」开关、支持 50%–250% 缩放、悬停/点击显示关键词来源文本与分值说明，并对无坐标旧图自动降级在顶部展示命中/减分词摘要条；在 `GreetingTab.tsx` 招呼记录与 `HostingTab.tsx` 候选人判断摘要中点击具体候选人即可打开。
- **全面修复 320px–420px 窄侧栏文字遮挡与裁切（需求 7）**：
  - 重构 `CollapsibleCard.tsx` 与 `app.css` 折叠卡头排版（`.collapsible-card__header`、`.collapsible-card__trigger`、`.collapsible-card__actions`、`.card-row`、`.btn-inline`、`.log-actions`、`.dashboard-scope-switch` 全面启用 `flex-wrap: wrap` 与 `min-width: 0`，`.collapsible-card__title-group` 增加 `overflow: hidden`），根治第二步摘要胶囊遮挡标题图标、`拉取岗位`/`云端库` 右缘裁切、运行看板 `本次/今日/累计` 裁切及招呼记录卡头截断问题；严守零 `transition: all`。
- **一键自检流畅步进动画、黄灯待检、9 项顺序与「自检全部通过」汇总块（需求 8、9、11）**：
  - 新增纯状态机 `apps/desktop/src/lib/selfCheckQueue.ts` 并接入 `HostingTab.tsx`：严格按 9 项有序契约（前 7 项本地与凭据 + 最后两项 `cloud_jobs` → `boss_published_jobs`）以约 `460ms/项` 节奏逐项动画推进；后端未完成时自然停留在当前项「检查中」绝不抢跑虚假变绿；任意项失败立即停在失败项标红；
  - 待检查项改为暖黄色样式（黄圆点 + 浅黄底/黄边框 + 黄色「待检查」徽标）；9 项视觉全绿后在列表底部动效展示绿色「✅ 自检全部通过」汇总块并停留 `700ms` 后自动折叠第一步并展开第二步（重新展开第一步仍可见该汇总块）。
- **拉取 BOSS 岗位原生 Win32 半透明自适应遮罩（需求 10）**：
  - 新增 `apps/desktop/src-tauri/src/fetch_overlay.rs` 并接入 `sidecar.rs`、`dock_manager.rs`、`lib.rs`：响应 `event.boss_jobs_fetch_state`（覆盖一键自检与第二步手动「拉取岗位」两条路径），使用强制样式 `WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW` + `UpdateLayeredWindow` 32-bit premultiplied BGRA DIB 按物理像素与 DPI 实时覆罩 BOSS 窗口（点击穿透、零抢焦、不进 Alt+Tab、零干扰 UIA/`PrintWindow`）；
  - 居中显示「正在读取数据中，请勿点击」与前快后慢自适应进度条（按 `recommended_duration_ms` 默认 4500ms 前 40% 快速至 75%、减速逼近 94% 上限，收到 `finished` 后 ~280ms 冲刺至 100% 淡出销毁），并在 30 秒安全超时、Sidecar 断连与应用退出时 100% 强制清理。
- **「跟进回复」面板与托管页触发勾选（需求 12、14 UI）**：
  - `apps/desktop/src/components/ReplyTab.tsx` 新增可折叠「跟进回复」卡片，完整对接 5 个 `followup.*` RPC 与 `event.followup_progress`，支持 `今日/近三日/所有` 日期切换、`对方已读未回` / `我方未回` 勾选、`[已读]/[送达]/无标记` 简明提示、启停按钮与候选人原名/阶段/统计实时看板；
  - `BossJobMappingPanel.tsx` 与 `HostingTab.tsx` 在「开始托管」按钮正上方新增持久化触发选项（`在招呼结束后跟进回复`、`在 [HH:MM] 跟进回复` 含 `HH:MM` 校验），并与 `followup.config`、`platform.job_configs.save`、`run.start` 联动持久化。
- **阶段边界说明**：本轮保持版本 `0.3.1-beta.7` 未升版、未覆盖安装本地 exe，已为平台端 PR #33 COS 上线后的 Wave 2b（安装 `rapidocr-onnxruntime` 并升 `0.3.1-beta.8` 快编安装）做好全部代码与测试就绪准备。

### 未发版集成更新 — `2026-12-18`（Wave 1：RapidOCR 关键词坐标提取与本地/云端透传、0 分跳过自相矛盾根治、真实云端词库版本透传、自检顺序重排与拉岗耗时基线）

- **RapidOCR 关键词高亮坐标提取与本地/云端透传（`resume_highlights` v1 契约）**：
  - `engine/resume_ocr.py` 新增 `assemble_rapidocr_boxes()` 与 `build_resume_highlights()`，在 `run_rapidocr_on_bgra()` 输出阅读序文本框坐标（已剥离左侧目录跳转标签），结合词库正向命中词、减分词与否决词按字符视觉宽度比例收窄横坐标，产出归一化 `[0.0, 1.0]` 的 `resume_highlights`（含 `version: 1`、`image_width`、`image_height` 与 `items[{keyword, kind, score_delta, label, source_text, x, y, w, h}]`）；
  - `engine/resume_acquisition.py` `Evidence` 新增 `ocr_boxes` / `ocr_image_size` 字段（与 `capture_frame` 共享身份核验门禁）；
  - `engine/electron_greeting_loop.py` 将已确认身份的截屏编码为本地 WebP 缓存（`resume-capture-cache/resume_*.webp`，`engine/state_paths.py` 7 天自动清理同步纳入该文件），并与 `resume_highlights` 一并落盘至 `assessments.resume_image_path` / `electronic_evidence`、暴露于 `run.greeting_records` IPC 返回结构，同时随 `upload_candidates_batch()` 及 `upload_resume_asset()`（保持 `asset_purpose="talent_archive"`、`retention_days=0`）透传至云端。
- **根治「0 分却显示达标但已跳过」及非打招呼状态硬性不变量**：
  - 根因：`engine/hr_job.py` `assessment()` 在 `complete=True` 且 `positive_eligible=False`（电子简历未命中正向词库关键词 0 分，或分组词库缺组）时未更新默认 `trigger="hr_job"`；`engine/electron_greeting_loop.py` `_score_and_ai_review()` 将其原样透传为跳过原因，`format_decision_reason_zh()` 未校验 `status` 直接将 `"hr_job"` 翻译为「命中电子简历正向词库且分值达标，符合要求」；
  - 修复：`hr_job.assessment()` 为未命中正向词库/缺组/低于合格线显式写入 `hr_job_positive_miss` / `hr_job_group_incomplete` / `hr_job_below_threshold`；`_score_and_ai_review()` 严禁在 `eligible=False` 时返回 `hr_job` 并附带脱敏后的 AI 复盘否决简因；`format_decision_reason_zh()` 建立非 `sent` 状态（`skipped`/`review`/`unknown`/`not-sent`/`failed`）硬性不变量，杜绝自相矛盾话术；`greeting_dispatch_unavailable` / `greeting_dispatch_revoked` 落盘保留已算出的 `score_detail` 严禁抹零；`server.py` `_query_greeting_records()` 兼容修复历史旧库矛盾记录展示。
- **全端清除硬编码/错用 `v2`，统一展示云端真实词库版本**：
  - `engine/platform_client.py` 优先提取 `version_label` / `published_version_label` / `active_version` 并先于 `display_label` 计算，`get_selector_catalog()` 与 `/wordbooks` 兜底全量透传真实版本标签；
  - `engine/hosting_sidecar/server.py` 日志与前端 `HostingTab.tsx`、`GreetingTab.tsx`、`CloudJobSelectorCard.tsx`、`JobsTab.tsx`、`wordbookNotice.ts`、`ipc.ts` 统一改用 `resolveWordbookVersionText` / `mappingWordbookLabel` 展示云端真实词库版本，未同步时显示「未同步」，不再用数值发布序号 `v2` 顶替。
- **自检步骤顺序重排与拉取 BOSS 岗位状态信号/耗时滑动均值基线**：
  - `engine/hosting_sidecar/server.py` 一键自检固定为 9 项有序检查：`boss_proc` → `boss_login` → `uia3` → `screenshot` → `anomaly` → `secondary_display` → `config` → `cloud_jobs`（拉取云端岗位）→ `boss_published_jobs`（拉取 BOSS 岗位）；
  - `event.self_check_progress` 新增 `active_step_id`、`suggested_step_animation_ms: 500`、`boss_window` 与 `boss_jobs_fetch_timing`；新增 `event.boss_jobs_fetch_state`（`started`/`finished` 起止信号，附带 BOSS 窗口 HWND/矩形坐标及持久化滑动均值统计 `boss_jobs_fetch_timings.json`），供 Wave 2 遮罩进度条使用；
  - 新增 `tests/test_wave1_ocr_highlights_skip_lexicon_selfcheck.py` 与前端词库版本单测，更新 `tests/test_beta7_self_check_streamline.py`、`apps/desktop/tests/beta6_stage2_ui.test.ts` 与 `apps/desktop/tests/wordbook_notice.test.ts`。

### `v0.3.1-beta.7` — `2026-12-18`（一键自检极速精简：最多 1 次职位页跳转、昨日业绩后台空闲静默抓取与非阻塞更新检查）

- **砍掉 `boss_published_jobs` 二次「数据」页下拉跳转**：`engine/adapters/boss_electron.py` `fetch_published_jobs()` 在 `职位`（`/job/list`）成功读到开放中在招岗位（`>= 1` 条）后直接跳过 `/data-recruit` 下拉二次合并（仅当 `职位` 页读取失败或返回空时兜底）；当前已在 `职位` 页时 `0` 次切页，其余页面最多 `1` 次切页并自动返回原页，继续写入 `cached_open_jobs` 供第二步零切页复用。
- **昨日业绩移出一键自检改为后台空闲静默异步执行**：`engine/hosting_sidecar/server.py` 将 `yesterday_performance` 彻底移出 `system.self_check` / `system.self_check_status` 阻塞检查项；新增 `is_self_check_running()`、`is_idle_for_background_boss_ui()`、`schedule_background_yesterday_performance_sync()` 与 `_run_background_yesterday_performance_once()`，仅在未执行自检、未运行托管且非阻塞获取 `_boss_ui_lock` 时静默抓取昨日业绩并上报平台（自检后延迟空闲调度 + 周期空闲兜底），绝不抢占自检或托管页面。
- **更新检查与离线重试队列非阻塞化**：`desktop_update` 移出阻塞式自检队列，改为后台线程异步调用 `_run_update_check()`（保留防 `v0.1.0` 回退保护）并经 `event.update_status` 推送前端；离线平台重试队列与错误报告队列 flush 同步改为后台线程异步触发。
- **前后端 8 项快检清单与全仓版本对齐**：一键自检精简保留 8 项核心快检（`boss_proc`、`boss_login`、`uia3`、`screenshot`、`anomaly`、`boss_published_jobs`、`secondary_display`、`config`），前端 `HostingTab.tsx`、`App.tsx`、`ipc.ts`、`types/ipc.ts` 与预览 Mock 全面对齐；新增定向单测 `tests/test_beta7_self_check_streamline.py`；全仓版本同步升至 `0.3.1-beta.7`（`app.manifest` `0.3.1.7`）。

### 未发版集成更新 — `2026-12-18`（双引擎本地 OCR 升级与永久人才池 WebP 全量归档）

- **新增 `engine/resume_ocr.py` 双引擎本地 OCR**：
  - 主引擎为进程级线程安全常驻内存的 **RapidOCR**（`rapidocr` / `rapidocr_onnxruntime`），在 Sidecar 启动建连后即刻经 `warmup_rapidocr_async()` 后台预热并全程常驻运行（0 首帧冷启动等待），直接读取 `PrintWindow` BGRA 内存帧转为 BGR 推理（零临时文件、零有损压缩），按阅读顺序行聚类并安全过滤 `<canvas id="resume">` 窄左栏目录跳转标签；
  - 兜底引擎为 **Windows WinRT OCR**（`engine/windows_ocr.ps1`，不在后台预热或常驻，仅在应急时按需启动、临时 PNG 用完即删）：RapidOCR 缺包/异常/空文本时自动无缝降级，且当 RapidOCR 返回内容不全或未命中卡片身份锚点时，`_capture_and_ocr_resume()` 对同一帧自动触发 WinRT 互补复识并择优采用；
  - `engine/requirements.txt` 新增 `rapidocr-onnxruntime>=1.4.0` 供 Windows Sidecar 打包内置。
- **接通永久人才池 WebP 简历图全量上传（对接后端 COS 永久存储）**：
  - `engine/resume_acquisition.py` `Evidence` 携带经身份核验的 `capture_frame`（身份未确认/不匹配时恒为 `None`，杜绝跨人错图）；
  - `engine/electron_greeting_loop.py` `_evaluate_open_overlay()` 将已确认身份的截屏帧透传至 `_report_candidate_to_platform()`；
  - `engine/platform_client.py` `upload_resume_asset()` 与 `PlatformTelemetryReporter.report_candidate()` 调整为全量归档所有已附带截屏帧的候选人记录（`resume.webp`、`image/webp`、`asset_purpose="talent_archive"`、`retention_days="0"` 永久保留），并保留 `HTTP 507` 磁盘保护告警不阻断候选人 JSON 上报。
- **离线单元测试**：新增 `tests/test_dual_ocr_and_webp_archive.py`，更新 `tests/test_platform_client_and_sync.py` 对永久 WebP 归档断言。

### `v0.3.1-beta.6` — `2026-12-18`（全链路 9 项优化：自动回复直连提速、打招呼提速、全端不脱敏与三步流程化 UI 改造）

- **阶段一后端引擎修复（`a0cb488`）**：
  - 彻底取消自动回复前台检测与人工输入暂缓（`foreground_input_deferred`），补齐发送/回执诊断码、支持无原生 ID 复合行平滑重绑与满屏对话滚出气泡连续性回执，将发送确认耗时压缩至 ~0.8–2.2 秒；
  - 打招呼链路精简过度安全边界：同事沟通记录改为仅读第一条（最近一次）、非打招呼分支移除 `min_view_s` 空睡、放宽无原生 ID 卡片滚动重定位二级匹配、纯 `<canvas>` 跳过 UIA 正文空遍历；
  - 招呼四路径、自动回复、待人工接管与日志复制/导出全部取消候选人姓名脱敏，原样保留 BOSS 准确姓名（仍严格过滤凭据与手机号/邮箱/身份证/非回环 IP）；待人工时间戳统一输出可读时间字符串；
  - 新增 `event.self_check_progress` / `system.self_check_status` 逐项状态流、`boss.cached_published_jobs` 零切页缓存、`platform.job_configs.get/save` 多岗独立配额与 `reply_only` 纯自动回复挂机、`metrics_by_scope`（`session`/`today`/`total`）统一 `replied` 口径，并停用旧本地回复映射库回退。
- **阶段二前端流程化 UI 改造与版本同步**：
  - 新增统一 `CollapsibleCard` 可折叠大标题组件覆盖托管/招呼/回复/设置/词库全部功能卡片（可控 CSS 过渡，零 `transition: all`，折叠态展示状态摘要胶囊）；
  - 托管页改造为三步流转：第一步「一键自检」展示实时灰/黄/绿/红指示灯并在全绿后自动折叠展开第二步；第二步「岗位映射填写」零二次跳转复用自检缓存岗位，改用独立 `自动回复` / `自动招呼` 复选框 + 禁用联动的 `招呼目标数量` 输入框与 `▲`/`▼` 步进器，点击底部「开始托管」后保存配置并自动折叠进入操作台；
  - 操作台三卡严格按「运行看板 → 托管操作 → 候选人判断摘要」排序；移除顶部 8 项昨日业绩展示块，运行看板右上角新增 `本次 / 今日 / 累计` 切换消费 `metrics_by_scope` 并真实展示「已回复」；
  - 清除 `recordMeta.ts`、`HostingTab.tsx`、`GreetingTab.tsx`、`ReplyTab.tsx` 与 `logTools.ts` 中的 `MASKED_NAME_RE` / `来源已脱敏` 覆盖逻辑，原样展示准确姓名并格式化待人工时间戳；彻底移除旧「各映射岗位自动回复开关」卡片与前端 `reply.mappings.*` 调用；版本号全仓同步升至 `0.3.1-beta.6`（`app.manifest` `0.3.1.6`）。

### `v0.3.1-beta.5` — `2026-12-18`（自动回复前台焦点与冷却、历史业绩诊断补传及单人耗时优化）

- **P0 修复自动回复 `foreground_input_deferred` 与 9 秒切页死循环**：
  - `engine/focus_guard.py` 新增自身伴生宿主窗口识别（`register_companion_pid` / `is_own_companion_window` 识别 `boss-hosting-desktop.exe` 与 `--parent-pid` 宿主及 Windows 桌面外壳）、安全前台拉回 `ensure_foreground_for_input()`（仅在自身伴生窗/外壳位于前台且无 IME/拖拽/菜单时拉回 BOSS，第三方应用前台继续礼让）以及 `self_input_scope()` 自注入输入节拍窗口，避免自身点击/聚焦/侧栏交接刷新 `GetLastInputInfo()` 被误判为人类正在输入；
  - `engine/adapters/boss_electron.py` 在 `click_screen_point` / `click_element_point` 中放宽导航点击对空闲 Chromium `Document`/`Group`/`Pane` 及光标的误拒；`write_focused_chat_editor()` 与 `_foreground_input_ready()` 在发送前自动尝试拉回停泊渲染子窗并聚焦聊天编辑器（`SetFocus()` + 安全中心点兜底，兼容焦点落于编辑区子文本节点），新增非破坏性焦点就绪检查 `prepare_chat_editor_focus()`；
  - `engine/electron_auto_reply.py` 对 `foreground_input_deferred` 及打开/发送失败的未读会话增加 75 秒单会话冷却退避并输出 `all_unread_cooled_down`；`engine/electron_greeting_loop.py` 在 `_maybe_interleave_auto_reply()` 切回推荐页后刷新计时并对零进展失败执行 75 秒退避（新未读红点增加立即唤醒），消除 9 秒后 `batch_boundary` 反复切页死磕。
- **P1 历史业绩上传诊断、载荷白名单与缓存补传**：
  - `engine/platform_client.py` `ingest_boss_history()` 严格按 OpenAPI `BossOpenJobBatch`/`BossMonthlyBatch` 白名单规范化载荷并剥离空可选串，异常返回脱敏 `status_code` 与 `detail`（零凭据/零 PII）；实机取证确认桌面端载荷符合契约，但线上平台对未分配 `organization_id` 的 `super_admin` 账号返回 HTTP `403 organization_assignment_required`（待平台侧放行）；
  - `engine/hosting_sidecar/server.py` 为 `boss_history_{kind}` 失败日志补齐 `status=` 与 `detail=`，写入 `.pending.json` 待补传标记并新增 `flush_boss_history_cache()` 接入重试队列刷新（遇 401/403/404/405 短路防刷）。
- **单人筛选耗时优化**：
  - `find_element_by_automation_id_prefix()` 支持 `skip_subtree`，`extract_resume_overlay()` 空态兜底不再全树遍历 `recommend-list`/`headerWrap`；
  - `has_resume_rejection_prompt()` 改为活树轻量扫描并跳过 `client_host` 内嵌 `Document`，消除每次 `_pre_action_gate()` 3 次全树 `BuildUpdatedCache`；
  - `_open_resume_overlay()` 复用近期干净门禁并去除重复空浮层扫描，`_close_resume_overlay()` 在 UIA `COM` 派发失败时缩短初等等待至 `0.35s` 快速进入兜底关闭。

### `v0.3.1-beta.4` — `2026-12-18`（全转人工与业绩采集真机闭环修复）

- **修复 `<canvas id="resume">` 电子简历打招呼全转人工与耗时异常**：
  - `_evaluate_open_overlay()` 与 `_recover_existing_resume()` 接入 `_card_allows_resume()` 允许纯画布浮层进入后续 WinRT OCR 卡片身份核验，并在任一身份核验失败返回前强制关闭浮层，杜绝残留浮层连锁污染后续卡片；
  - `_open_resume_overlay()` 将滚动重定位预算提升至 `>=3.5s` 并保证 `scroll_into_view()` 后至少执行一次重定位复核，消除因真机单次卡片遍历 `1.4–2.3s > 0.6s` 导致的 `resume_card_reacquire_unverified`；
  - 新增非抢焦安全卡片主体点击 `click_resume_open_target_background()` 并在 `click_render_point_for_element()` 中兼容 Chromium 后台停泊渲染子窗（`Chrome_RenderWidgetHostHWND` 停泊于隐藏窗时向顶层 `Chrome_WidgetWin_0` 投递点击），规避 COM `-2147220992` 与 10 秒全量无缓存重扫；`has_resume_rejection_prompt()` 跳过 `recommend-list`/`headerWrap` 子树并对密集轮询节流重复 UIA 检查，显著降低单人耗时；
  - `resume_parser.py` 与 `resume_acquisition.py` 修复画布顶部目录跳转标签（`期望职位`/`工作经历`/`牛人分析器`）误截断头部与正文的问题，扩展 BOSS 隐私声明页脚正则，支持纯画布简历无 UIA `ScrollPattern` 时的完整度判定与 OCR 单字轻微误差容错（保留零人口学冲突与姓名锚点约束）；
  - 过滤卡片指纹中的易变活跃标签（如「最近活跃」「新牛人」「已查看」）以消除同一候选人重复处理，并在前后端补齐全部 `resume_*` 与 `foreground_input_deferred` 转人工中文判定详情。
- **修复「采集昨日业绩」与「一键自检」业绩抓取无真实数据**：
  - `_observe_operation_surface()` 在 `workbench_ready` 且真机无 UIA 账号控件时，改以常驻 Electron 外壳文档 `shell` 维持跨页导航稳定的工作台会话（登录页与冲突控件仍严格失效），彻底解除 `performance_session_unavailable` 中止；
  - `collect_monthly_performance()` 兼容 `Edit` 控件 `ValuePattern` 月份值（`2026-12`）、`wait_for` 等待「月报」页签挂载、子 `Text` 匹配「全部职位」下拉项以及按需从右上角下拉自动发现开放职位；`_monthly_visible_table()` 与 `parse_monthly_performance_rows()` 适配 BOSS 分离表头/表体双 `Table`、尾部空占位列及滚动容器内 `IsOffscreen=True` 行，一次性采齐当月全部已完成日期 8 项与 `接受面试`；
  - `boss.sync_yesterday_performance` 默认开启 `backfill_monthly=True`，`_monthly_legacy_snapshot()` 由 `交换电话 + 交换微信` 与 `接受面试` 直接合成昨日 8 项快照，空 `boss_account_label` 按当前已登录平台用户显示名/标识兜底；`BOSS_JOB_LIST_URL_RE` 兼容 `job_v2/list` 并过滤「未读」等导航噪声。

### `v0.3.1-beta.3` — `2026-12-18`（真机根治与平台账号口径统一）

- **简历浮层关闭与 `<canvas>` 电子简历实机修复**：真机 `boss-dynamic-dialog-*` 浮层存在多层空 `ClassName` 壳容器且关闭图标 `CT_IMAGE` 为可见节点（`is_offscreen=False`），同时 `/web/frame/c-resume/` 为纯 `<canvas id="resume">` 无 UIA 文本节点。重构 `extract_resume_overlay()` 全屏壳层逐级查找右上角关闭控件与浅层跳过 `recommend-list`/`headerWrap` 提速；为纯 canvas 简历新增 `is_canvas_only()` 就绪与本地 WinRT OCR 卡片身份校验（兼容中文空格分隔的页脚与姓名）；放宽关闭等待至 1.5s 并容忍卸载期 `GetRuntimeId()` 异常；`dismiss_resume_overlay_fallback()` 增加实时 UIA 复查、渲染子窗关闭点位兜底及防输入法保护的后台 `VK_ESCAPE` 兜底。
- **左栏切页与卡片打开 COM `-2147220992` 兜底**：`extract_left_nav()` 与 `extract_resume_overlay()` 直接返回实时 `RawViewWalker` 句柄，规避 Chromium `BuildUpdatedCache` 缓存节点触发 `UIA_E_ELEMENTNOTENABLED`（COM `-2147220992`）；新增 `_dispatch_left_nav_click()` 并在 `ensure_recommend_page` / `ensure_chat_page` / `fetch_published_jobs` / `collect_monthly_performance` / `collect_daily_performance` 中统一接入「实时重定位 UIA → 坐标点击兜底」，同时为 `_open_resume_overlay()` 补充无缓存实节点重试。
- **移除历史业绩与招呼/回复记录的 BOSS 原生账号拦截，统一按已登录托管平台账号隔离**：移除 `_save_boss_history` 的 `boss_history_account_unverified` 阻断，空标签自动兜底为「当前BOSS账号」；解除 `run.greeting_records`、`reply.records.list`、`reply.takeovers.list` 与 `run.recent_outcome_names` 对 BOSS 原生账号归属核验的拦截与清空，严格按当前已登录平台用户作用域归集与跨平台用户隔离（未登录平台仍返回 `records_platform_unavailable`）。

### `v0.3.1-beta.2` — `2026-12-18`（本地 beta 集成）

- 集成登录密码掩码、登录窗等待、UIA3 节点降噪及按需启用副屏。保留 UIA 单次观测属性缓存，并纳入聊天漏读、回复复核及简历浮层清理修复。
- 自检同步开放职位的发布信息与三项累计指标，采集当前月已结束日期的月报明细，并尝试逐一读取开放岗位。保留按账号和范围隔离的本地缓存。平台返回 404 或 405 时保留缓存，继续运行既有昨日业绩链路。
- 昨日月报八项可直接用于自检。旧快照还需要独立的合并联系方式与接受面试指标。只有同口径数据齐全时才直接复用月报，否则从已有数据概览采集旧快照。实机职位选项、月报控件与平台部署状态待联调。

### `v0.3.1-beta.1` — `2026-12-18`（本机快测）

- 临时修改账号或密码后改回时，仍可在原账号、原服务地址和记住密码已勾选的条件下复用 DPAPI 凭据。
- 招呼保留 12 秒简历打开等待、迟到浮层身份复核复用和不匹配清理。原浮层未关闭且身份、边界和账号未变化时允许一次受保护的关闭回退。仍卡住时暂停、归还本次查看计数，并提示返回推荐列表后继续。
- 招呼联动只在有消息红点或显式强制扫描时进入回复，简历浮层打开时延后。保留旧的定时配置字段。
- 本机快测用 `npm run build` 更新静态资源，再运行 `cargo build --release --locked --features tauri/custom-protocol --manifest-path apps/desktop/src-tauri/Cargo.toml --bin boss-hosting-desktop`。纯 Python 改动可复用前端产物和 Cargo 缓存，但宿主必须重编以更新嵌入的引擎 SHA-256。先暂存并成对预检 EXE、工具链要求的 WebView2 加载器与完整 `engine/`，再覆盖本机安装，保留 `runtime/`。使用 `--verify-installed-pair` 与 `scripts/test-bundled-sidecar.ps1` 验证。推送 `beta` 会触发完整 Windows 打包，GitHub Release 仍由版本标签触发。


### `v1.6.0` — `2026-12-18`（P0/P1 本地联合集成）

- `1087945` 修复空回复检查占用招呼循环的退避节奏，并在重试前复用身份已核验的迟到简历浮层或确认清理完成。
- `7613d37` 对可隔离的遥测 4xx 拆批并保留脱敏错误码。自检与拉岗在托管运行时受后端导航锁保护，前端禁用入口并提示暂停。拉岗图标与空列表只在实际读岗期间显示加载状态。
- `7020f31` 拆分自动回复诊断阶段，切换会话时重新定位目标行并核验会话身份，收紧消息气泡角色识别与底部消息提取。

### `v1.6.0` — `2026-12-17`（本地正式候选）

- 以指定 main 提交为第一父提交，指定 beta 提交为第二父提交，保留主线和 Beta 集成历史。应用、宿主、预览、Sidecar、两套锁文件及发行打包统一为 `0.3.0 stable`，保留纪元 2 和旧归档拦截。
- 正式版 Windows 打包沿用安装包、便携包、隔离侧车和隐私门禁，并在上传制品前执行便携实包回归。强制更新上线和旧端迁移另行核验。

### Beta.23 本地复验 — `2026-12-17`（本机租约先到期后的恢复）

在 `3c9fb75` 复现激活延迟 2 秒、暂停维护满 45 秒后，本地已清空、平台旧租约仍有效时进入永久阻断。修复保留过期租约的标识用于核对，按心跳间隔复查平台的同修订租约，自然到期后重新激活。可控时钟回归覆盖激活与心跳延迟、迟到回执、竞争接管和显式断开的修订保护。在隔离 PostgreSQL 16 与回环 HTTP 上验证同一工作台恢复采集、旧快照拒绝和八项整份替换。

### Beta.23 本地独立复核补修 — `2026-12-17`

基于 `250d18a` 复现并修复复用工作台控件切号、维护前租约过期和员工姓名展示。旧快照在发送前重新核验工作台，响应过程中才观察到切号时废止回执并尝试按旧修订关闭该租约。拉呱平台本地 `5cdbdac` 的认证用户契约使用 `display_name`；兼容明确提供的 `employee_name` / `full_name`，仅有登录名时显示「当前人员」。历史候选人授权继续执行已有的平台与原生账号检查。新增合成回归验证同名、无可读文本、八项整份替换、断线续接及并发迟到。


### Beta.23 本地合并 — `2026-12-17`（人员统计、昨日八项与便携恢复）

- 从 `46f2675` 合并 `4a3f625`。两侧代码及测试按各自父提交保留，合并冲突仅涉及本说明。
- 13 项合成用例覆盖同人多号、迟到或重复回执、昨日八项整份替换、断网后重建租约和切号隔离。前端类型检查、44 项测试与生产构建通过。
- Python 全套发现 721 项，719 项通过，跳过平台检出与 Excel 实机两项可选集成。Windows 命名管道子进程使用含 `cryptography` 的隔离 Python。使用既有 CI 便携包，两项升级恢复回归通过，覆盖深中文路径、文件锁、两次中断恢复、配对和 PowerShell 编码。隐私门禁为 0 项。


### Beta.23 Windows 恢复输出与侧车启动回归 — `2026-12-17`

- CI `49996218055` 的 ZIP、全新 NSIS 和 NSIS 升级冒烟通过。随后实包恢复在 cp1252 标准输出打印中文维护路径时失败。工具现在报告安装目录旁的唯一维护目录名，文件操作仍使用原始 Unicode 路径。严格 cp1252 输出回归覆盖合成快照与 270 字符实包中断进程。
- 同轮固定路径回归的包内 Python 在连接前报 `invalid_or_missing_stdin_bearer_token`。Windows PowerShell 5.1 的重定向输入可随控制台编码写入 BOM。冒烟客户端在创建子进程时指定无 BOM 的 UTF-8，监测连接前退出，仅输出退出码及预定义错误类别。实包回归显式覆盖带 BOM 的父进程、外部 Python 环境污染、两种宿主引擎交叉错配，以及恢复正确配对后的隔离 RPC。
- 本地用固定摘要的官方 beta.22 升级输入和既有 beta.23 CI 构建 `49955522670`，两项隔离实包回归通过。28 项更新器、5 项恢复工具和 3 项候选装配测试通过。本次提交重建的 ZIP、NSIS 和五件候选绑定由分支 CI 验证。

### Beta.23 本地集成 — 2026-12-17（拉呱人员计数与昨日业绩）

- 逐提交对照源补丁，代码和测试一致，项目说明保留便携恢复及人员统计两部分。与 `06ff99b` 的差异还包括已集成的深目录恢复和 Windows 候选打包。
- 本地合成复验覆盖按拉呱人员归集、同人多号、切号后拒绝旧操作回执、昨日八项替换、短断网后重新激活、重复快照未应用和历史候选人双重授权。分支 CI、Windows 安装及便携产物、生产端云和真实 BOSS 工作台未在本轮验证。

### 本地待审 — 2026-12-17（短时断网与重复快照回执）

在 `0ea33b9` 上用隔离 PostgreSQL 16.16、平台 `9344ea2` 和回环 HTTP 复现两个反例。原版在短时断网后仍接受断网前采集的 77，也将相同序号的第二次上传误报为成功。修复后，第 15 秒心跳失败会废止旧采集；第 30 秒恢复时签发新会话，八项为空，离线队列为零。新采集能写入真零并保留其余七项为空。重复序号第二次返回未写入，服务端保持首次的 1。可复跑的合成回归见 `tests/test_personnel_statistics.py`。

### 本地待审 — 2026-12-17（拉呱人员操作计数与当前会话昨日快照）

从 `06ff99b` 新建独立分支。招呼和回复仅在本机操作得到确认后归集，历史候选人授权沿用原有检查。昨日八项按 #74 接入有序会话租约，切号清空，同会话按采集顺序整份替换。合成回归覆盖同名人员、同人多号、掉线再登录、重复回执、迟到快照、租约冲突、未知与真零以及详情拒绝。复跑入口为 `tests/test_personnel_statistics.py`，配合现有招呼、回复、历史权限和业绩适配器回归使用。本地通过 103 项 Python 合成测试、44 项前端测试、TypeScript 类型检查及 Vite 构建。仓库隐私门禁与变更文件扫描均为 0 项发现。

### Beta.23 Windows 维护目录身份回归 — `2026-12-17`

- 修复 Windows CI 将维护目录的长名称和 8.3 别名判为不同路径的问题。合成深目录回归覆盖同目录别名与同名的不同目录，270 字符实包回归按目录身份排除本次维护快照，隔离侧车仍核对固定安装目录。快照摘要、文件锁、两次中断恢复、宿主配对及隐私门禁继续执行，实包待本次分支 CI 验证。

### Beta.23 分支打包实包回归 — `2026-12-17`

- `beta` 分支 Windows 打包强制使用固定 SHA-256 的官方 beta.22 ZIP 和同次构建的 beta.23 ZIP。实包回归验证 270 字符中文空格路径的文件锁拒绝、两次进程中断后原地恢复，以及独立固定路径升级后的宿主配对和隔离侧车 RPC。缺少输入、回归跳过或校验失败会使打包失败。
- 候选装配回读五件文件的全名、具名摘要、ZIP 内容和构建提交绑定。正式摘要链与图形宿主重启仍待验收。

### Beta.23 本地集成冻结 — `2026-12-17`

- 基于 `06ff99b` 集成深目录恢复与手工候选装配。旧 beta.22 包只用于隔离升级输入。分支候选保留规范便携 ZIP 的字节和具名摘要，并提供独立工具包及中文说明。
- 普通集成分支 push 不触发打包。手动运行工作流可生成该分支的 CI 制品。GitHub Release 发布步骤仅接受版本标签。

### v0.0.2-beta.23 — 2026-12-17（便携版深目录恢复）

复现并修复外部 beta.22 恢复工具沿用普通路径时解压旧包触发的 WinError 206。扩展路径覆盖安装现场遍历、旧包解压、独占锁、快照摘要及同卷重命名，配对预检仍运行原固定位置的宿主。新增长路径、中文路径与 Windows 重解析点回归。官方 beta.22 实包在原故障路径、含中文空格的路径及 270 字符安装根原地恢复通过，最后一例覆盖恢复过程中的两次中断。正式候选制品与分发链仍待验收。

### Beta.23 分支 CI 手工分发候选 — `2026-12-17`

- 分支 CI 从同一份规范便携 ZIP 生成手工整包、独立恢复工具和三份具名摘要。候选清单随独立 CI 制品交付，实际执行前须从独立可信渠道确认构建提交及完整 ZIP 摘要。
- 发布决策待定。公开前须核对精确 CI 运行和最终字节、建立独立认证渠道、批准仅公开五个候选资产的上传流程，并验证平台双通道旧客户端响应及版本和通道缓存隔离。标签常规发布仍会上传常规便携包和安装器。后续公开可识别资产可能让旧端重新发现更新。
- 已缓存的历史响应、过去可用的分发地址、已准备的旧脚本和应用命令需要分别核对。改源无法远程撤回本地已准备命令。NSIS 和其他旧版本需分别验收，真实长路径恢复和宿主启动由独立回归负责。

### `v0.0.2-beta.23` — `2026-12-17`（已发布 beta.22 的旧引擎锁恢复）

Windows PowerShell 5.1 实包复现了旧脚本解锁重试两次后仍缺入口。新版在原子重命名前记录完整旧组件摘要，恢复时校验来源，保留备份。独立维护入口支持已部署 beta.22 和可核实的旧失败现场。隔离验证覆盖独占引擎文件、宿主和更新锁、部分移动、中断、错配、正常升级、原路径宿主及命名管道侧车。目标使用 CI 包和测试摘要响应。

### Beta.23 Windows 打包冒烟契约 — `2026-12-17`

- 失败作业 `153971933529` 在纯净状态首次读取招呼记录时触发通用 RPC 断言。隔离命名管道复现两类记录均返回 `-32020 / records_platform_unavailable`。冒烟严格检查错误码、原因和错误响应结构，再检查同一管道的健康状态。
- 39 项账号归属与 Sidecar RPC 回归通过，覆盖合法归属的数据页、另一账号的空页、切回原账号、读取过程中换号及请求携带旧归属的冲突。本地用暂存 ZIP 解包后的内置 Python 与引擎，经合成 BOSS 后端通过管道冒烟。原生宿主配对、NSIS 干净安装与升级由 Windows CI 复测，实机记录读取正向验收仍待完成。

### `v0.0.2-beta.23` — `2026-12-17`（记录归属复核与断连提示，本地集成）

- 以包含 `adb98d0` 的 `4cf9a29` 为基线，集成 `a7dd686` 的 Sidecar 断连提示，并显式断言未知错误使用固定通用重试文案。
- 招呼和回复在读库前与返回前均要求平台及 BOSS 原生账号归属一致。嵌入业务文档无法为外层账号确权。已确权账号的空页仍正常返回。
- 应用、宿主、内核、更新器、锁文件和预览统一为 `0.0.2-beta.23`，Windows 清单为 `0.0.2.23`。通道为 `beta`，纪元为 2。
- 既有现场诊断已识别工作台，仍缺少可核验的原生账号身份。本轮使用隔离数据验证，实际会话中的非空记录、已核验空页与安装版先前失败的请求级原因仍待验证。
- 同一合成会话覆盖聊天归档、招呼及回复详情的全名补全、岗位、会话键与双账号隔离。聊天载荷保留原始发送时间与观测时间，招呼详情使用台账时间，回复详情使用发送确认时间。聊天归档端点以模拟回执验证，平台授权与实际详情展示仍待联调。

### Beta.23 集成前诊断 — `2026-12-17`（本人账号区域实测与嵌入文档隔离）

- 实机核对托管和独立自动回复均待机。在沟通工作台的左侧导航，头像容器可见，UIA 类名与自动化 ID 均为空。只读辅助功能对象属性可识别头像结构。悬停未展开账号菜单，点击后出现「个人中心」「设置」等入口。菜单和个人中心均无显式本人账号 ID，设置页的个人信息区域也未提供此字段。
- 原工作台、已展开菜单和个人中心各进行了两次独立探测。三处都能识别工作台，账号选择器阶段为 109–719 ms，六次均未确认身份。个人中心状态下，用同一实机窗口配临时合成存储调用两页三范围，六次均返回 `records_identity_unavailable`，耗时 313–562 ms，两类记录存储的打开次数均为零。现场已恢复到沟通模块和托管待机页。
- 现场无障碍树的外层文档包含嵌入文档。合成回归复现了旧扫描会采信嵌入业务文档里的同类账号控件。现在扫描在文档边界停止。隔离对照覆盖两页三范围的有数据、已核验空页及查询期间切号，正向对照使用合成原生控件。

### Beta.23 集成前诊断 — `2026-12-17`（招呼与回复记录的身份错误及重试）

- 安装版内核配合合成平台归属和临时数据库复测。在识别到工作台、原生身份未确认时，累计回复返回 `records_identity_unavailable`，累计招呼却返回成功空页。修复后，两个入口在进入存储前均报告身份错误；查询中切号会丢弃结果并返回 `records_identity_changed`。
- 可见登录路由产生 `records_boss_login_required`，不可识别的文档保持身份未确认。两页只显示白名单提示，待人工筛选也可在失败后刷新。成功空页仍需完成双账号复核。

### `v0.0.2-beta.22` — `2026-12-16`（集成记录归属与姓名冲突修复）

- 在 `28d080b` 上摘取 `f21fa76`。旧待人工会话被多个账号引用时，两个读取入口均隐藏无明确归属的内容。唯一可核验的历史记录和显式归属继续可读。
- 旧记录 ID 复用时核对行内与会话证据。隔离合成回归覆盖同账号错名、跨平台和原生账号切换、分页，以及姓名库独占和解锁重读。
- 175% DPI 隔离窗口回放覆盖按钮与双击还原、外部居中、两种外部贴靠宽度和拖动释放。190 CSS 像素宽的合成预览验证四个导航与三个顶栏控件可滚动到并命中，内容可纵向滚动到底。

### `v0.0.2-beta.22` — `2026-12-16`（本地基线补充记录隔离与固定侧栏）

- 在 `c54ca6b` 之上依次摘取 `44130d6`、`6416eaa`、`d36df88`。本次基线保留 Beta.22 版本和纪元，后续两项记录隔离修复仍待集成。
- 在合成记录中复验跨账号旧回复 ID 冲突及姓名库独占。175% 隔离窗口复验按钮还原、标题栏双击和外部居中放置，窄侧栏使用浏览器合成预览核对滚动和控件命中。实际 Electron 事件序列及现场读取超时的成因仍待验证。

### `v0.0.2-beta.22` — `2026-12-16`（累计回复读取与固定侧栏还原）

- 从 `2f506da` 依次合入回复记录 `08288aa` 和固定侧栏 `4ff1d9f`。独立应用两份源补丁所得合成树为 `1e507a9d99146456ae8ab2fa869fad9e076f42e8`，与升版前的集成树一致。
- 隔离 SQLite 回归覆盖写事务期间读取、独占锁失败后重试、按平台及 BOSS 账号过滤和查询中切号。宿主覆盖跨管道分块的姓名解码，前端覆盖切换后忽略迟到结果。175% DPI 的合成窗口回放将右侧越界从 333 像素降至 0。
- 应用、宿主、内核、更新器、锁文件和预览统一为 `0.0.2-beta.22`，Windows 清单为 `0.0.2.22`。便携配对预检依然从 Beta.21 起生效，沿用 `beta` 通道、纪元 2 和历史 `v0.1.0` 防回退规则。

### `v0.0.2-beta.21` — `2026-12-16`（Windows CI 便携重启路径断言）

- 基于 `698a122` 核查 CI 的 13 处失败。本地用真实 8.3 别名设置 `TEMP` 复现，确认 PowerShell 记录的长路径指向固定位置上已更新的宿主。
- 测试改为严格解析现有文件路径，并增加等价路径、同名副本、其他位置的硬链接及缺失目标对照。首次迁移、安装锁和失败恢复继续通过生成的脚本验证。

### `v0.0.2-beta.21` — `2026-12-16`（Windows CI 便携摘要兼容）

- 在 `50c801c` 复现 GitHub Actions `49745623461` 的 15 个失败和 1 个错误。Windows PowerShell 5.1 从 `pwsh` 经 Python 或 `cmd.exe` 间接启动时会继承 `PSModulePath`，并加载缺少 `Get-FileHash` 的 Utility 模块。直接从 `pwsh` 启动 5.1 时，该路径会被清理。摘要阶段提前退出也导致超时恢复测试的准备步骤未生成 `pending`。
- 在应用脚本中改用 .NET 流式 SHA-256，保留官方 ZIP 摘要、暂存文件与安装卷副本摘要、版本配对、只读预检及回滚约束。新增摘要命令不可用时仍可完成严格校验和同路径替换的回归。
- 本机以隔离的 Python 3.12.10、pwsh 7.5.4 和 Windows PowerShell 5.1 执行原有 677 项和新增 1 项，676 项通过，平台数据库和 Excel 两项维持原有的环境跳过。隐私门禁零发现，Git 差异检查通过。远端 Windows CI 和实际构建产物待验。

### `v0.0.2-beta.21` — `2026-12-16`（首次便携迁移与宿主配对预检）
- 集成首次迁移入口、宿主恢复门禁和可信包校验。暂存宿主以只读模式先验证自身绑定的引擎，拒绝版本或源码错配。恢复标记仍存在时，固定路径宿主阻止业务启动。
- 隔离复核通过前端 42 项、类型检查及构建、Windows GNU 全目标检查及宿主库 72 项。用重编宿主验证首次迁移锁定重试、旧引擎配对拒绝及恢复门禁。GNU 调试 EXE 的联调采用仅在临时副本改为 `rlib` 的构建。
- Windows CI 待验正式 MSVC 产物的全新及覆盖安装、内置 Sidecar、首次便携迁移和托盘。

### `v0.0.2-beta.21` — `2026-12-16`（固定组合松手纠偏、记录账号探测与便携更新回滚）

- 基于本地 beta.20 `2ecf5ed`，依次合入账号控件可见性优化 `36c4c7de`、固定组合松手纠偏 `ade1c5b4` 和便携更新整对回滚 `75eb5e9`。应用、宿主、内核、更新器、锁文件及预览统一为 `0.0.2-beta.21`，Windows 清单为 `0.0.2.21`。
- beta.20 实机记录在 175% DPI 下复现两种松手越界，其中一次固定组合右侧越工作区 70 像素、下侧越 101 像素。左缘贴靠可见。招呼记录读至空态约 4.9–6.9 秒，回复首读及范围切换约 7.5–11.2 秒，耗时包含 CUA 操作和采样开销。样本无记录。
- 合成窗口回归覆盖拖动中保留、松手后双轴纠偏、跨工作区和贴靠优先。合成 UIA 与临时数据库回归覆盖慢响应、请求排队、失败重试及双账号切换。在 340 节点的受控用例中，每次记录 RPC 的可见性读取由 680 次降至 2 次。改后 Electron 实机落点和耗时仍待确认。
- 便携回归在临时目录运行生成的 PowerShell 脚本，覆盖同路径启动、运行中文件锁、引擎复制与发布失败、暂存哈希变化、启动失败及恢复重试，使用合成宿主和引擎。实际构建产物的启动健康与托盘可见性仍待确认。

### `v0.0.2-beta.20` — `2026-12-16`（外部窗口布局与还原手势）

- 修复外部窗口布局恰好占满侧栏左边空间时发生的回弹。宿主比较同一窗口、同一显示器的原生普通框，仅在自身写入成功并读回目标后更新记录。Shell 不提供贴靠状态时，仍能识别外部普通框的变化。
- 修复额外一次最大化采样会抹掉拖拽的情况。按 WinEvent 发生时间保留手势，下一次普通还原、窗口切换或到期后丢弃旧事件。
- 私有桌面上，175% 的原始 1894、1895 像素对照均保留窗口。五种 DPI 输入下，联合布局宽度及其左右各两像素的 25 个位置全部保留。实际桌面缩放为 175%，其他缩放通过几何输入验证。回归还覆盖宿主写回、连续还原、冷启动抖动、过期手势及迟到的上一轮事件。

### `v0.0.2-beta.20` — `2026-12-16`（本地冻结复验）

- 从 `27da39f` 顺序合入原生窗口安放修订 `1df0bc4` 和命名管道隔离夹具 `cfebd0a`，保持应用版本 `0.0.2-beta.20` 与 Windows 清单 `0.0.2.20`。
- 合成管道验证长期阻塞的健康探测能占用串行分派。另用同一 NDJSON 连接将两条记录请求排在健康检查之后，释放探测后依次收到三条响应，招呼和回复各完成两次身份读取。正式桌面启动使用宿主连接状态和 `auth.hello`，记录页直接读取各自 RPC，均未调用 `system.health`。安装产物冒烟脚本会顺序调用健康检查与两条记录 RPC，已有 15 秒读取期限和子进程清理。
- Python 全量发现 662 项，659 项通过，依赖原生桌面悬浮窗、独立 Excel 会话及本地平台检出的 3 项跳过。真实命名管道夹具使用合成 BOSS 和显示清理后端。前端 42 项、类型检查和生产构建通过，Windows GNU 宿主库 60 项及全目标编译检查通过。beta.19 基线及其后各提交的隐私扫描为零发现，Git 差异检查通过。

### `v0.0.2-beta.20` — `2026-12-16`（命名管道测试隔离）

- Windows 命名管道用例使用显式注入的合成 BOSS 后端、内存平台客户端和虚拟屏清理替身，保留真实安全管道、stdin 引导、认证、NDJSON 往返、DPAPI 配置写入及子进程退出断言。管道接入、请求和关闭均设测试期限，超时按阶段报错并清理子进程。
- 合成复现确认 `system.health` 在同步 BOSS 进程探测卡住时占用当前连接的串行分派。旧日志缺少请求级跟踪，无法确认当时的具体阻塞调用。分别阻塞记录身份探测时，两条记录 RPC 均返回 `records_identity_unavailable`，且同一连接继续处理健康检查。保留现有双账号复核、有界等待和生产探测行为。32 项定向和相关回归通过。

### `v0.0.2-beta.20` — `2026-12-16`（独立复核修复集成）

- 合入 `e53de75` 和 `087d4a1`，保持 Windows 清单 `0.0.2.20`。保留原生拖拽还原夹具和既有记录测试夹具修正。
- 窗口状态机保留可容纳侧栏的半屏贴靠，并在冷启动最大化时继续适配系统最终还原矩形。记录读取遇到健康的短时账号探测时有界等待，随后自行读取和复核身份。
- 独立合成探针覆盖托管进度与同账号记录读取并发成功、卡住时只保留一个探测、释放后读取新账号，以及招呼和回复记录在查询中途切号时清除旧数据。Windows CI 产物及实际贴靠事件顺序仍待验证。
- 隔离复测执行 Python 660 项（658 项通过，2 项因缺独立 Excel 会话及平台检出而跳过），命名管道和 DPAPI 使用合成 BOSS 探测后端。前端 42 项、类型检查和生产构建通过，Windows GNU 宿主库 55 项及全目标编译检查通过。隐私门禁为 0 findings，基线差异通过 Git 空白检查。

### `v0.0.2-beta.20` — `2026-12-16`（本地集成）

- 基于 beta.19 的 `a316ecf`，依次整合岗位额度引导 `6c900d1`、原生还原布局 `bc8ea41` 和记录轮询及重试 `5a35a06`。应用、宿主、锁文件、更新器、内核及预览版本统一为 `0.0.2-beta.20`，Windows 清单为 `0.0.2.20`。
- 联合布局旧测试补上原生拖拽标志，并校验拖拽还原保留外部侧栏位置、无需移动 BOSS。
- 隔离合成回归：Python 交叉回归 46 项通过，前端交叉回归 18 项、全量 42 项通过，TypeScript 检查及 Vite 生产构建通过。Python 3.12.13 全量执行 659 项，657 项通过，2 项按环境跳过（Excel 实例与独立平台检出）。命名管道和 DPAPI 握手实测使用合成 BOSS 探测后端。
- Windows GNU（Rust 1.92.0）全目标编译检查和 53 项宿主库测试通过。完整宿主测试在生成 DLL 时受到 GNU 链接器的导出序号上限限制。隐私门禁和 Git 差异检查通过。

### `v0.0.2-beta.19` — `2026-12-15`（恢复同一聊天记录在嵌套容器中的正文）

- 父提交 `1958cd7` 在具名“消息记录”区域包住同属 A 的正文列表时漏掉全部消息。修复后，原独立探针的 18 组布局均按序读取并归档两条 A 正文。增删或改名 Group、Pane、List 包装，以及加入 B 预览或独立 B 历史，均保留相同的正文和归档会话键。
- 独立验收脚本在父提交通过 68/198 组，修复后通过 198/198 组。其中 18 组左右身份冲突均在生成前拦截，正文、元数据出箱和姓名缓存均无写入。永久回归另覆盖中间层身份冲突、引用边界、并列历史和八层混合包装。业务验证使用合成 UIA 与临时数据库。

### `v0.0.2-beta.19` — `2026-12-15`（修复姓名链接所在行串档及日期分组漏读）

- 复跑父提交 `5262da9` 的两项独立探针。仅显示 B 的未具名联系人行、B 的身份位于姓名链接时，修复后 A 的读取和出箱均为 0 条。同一份 A 聊天记录包含两个日期子列表时，两条 A 正文均按原文、原顺序进入 A 的出箱。
- 永久回归交叉覆盖行名有无、身份在行或姓名链接、预览与正文复用消息 ID、同名列表竞争、不同深度的 List/Group、滚动边缘、嵌套气泡的原生 ID、正文链接和引用。测试同时断言解析正文、出箱键、内容顺序和模拟发送次数。

### `v0.0.2-beta.19` — `2026-12-15`（隔离携带原生消息 ID 的联系人预览）

- 在 `f94b8ac` 复现其他会话的同名联系人预览被归档到当前会话；预览与两条当前正文并存时，两条均漏读、漏归档。修复后，预览单独显示时解析和出箱均为空，并存时按原顺序读取及归档两条当前正文。
- 面板、集合和行的所属会话在聚合正文之前核对。选择消息来源时同时约束气泡、无类名行和列表时间分隔符。真实正文内指向其他会话的独立资料链接保留其自身归属。左右标题或候选人身份冲突继续在生成前拦截。
- 三项新增永久回归包含 96 个子用例，父提交失败 82 个，修复后全部通过。它们核对实际正文、出箱会话键及顺序，覆盖预览与正文复用同一消息 ID、控件嵌套和前后顺序、列表有无矩形、单条正文及混合气泡标记。原 142、144、145 像素边界和 100% / 175% 缩放沿用既有永久回归。

### `v0.0.2-beta.19` — `2026-12-15`（修复靠近标题的正常消息漏读与漏归档）

- 在 `81acae1` 上复现无矩形消息列表的首条消息下沿位于 142 或 144 像素时，两条消息均漏读、漏归档，下沿移至 145 即恢复。修复后，列表自身或可见子项与实际正文区域相交即可为其定位，滚动到标题边缘的单条消息不会使整个列表失效。
- 新增合成回归校验读取正文和临时出箱的内容与顺序，覆盖首条下沿 128、141 至 146、190，100% 与 175% 缩放，列表有无矩形、部分滚出及离屏旧项。联系人列表、侧栏和左侧会话预览与两条真实正文共存时，仅正文进入出箱。
- 三项新增永久回归在父提交复现 25 个失败子用例，修复后全部通过。前轮标题包装、同名联系人、真实身份冲突与消息归档探针通过。隔离 Python 全量共 644 项，642 项通过，两项集成测试按环境跳过。Windows CI 和实机验收待独立复核后安排。

### `v0.0.2-beta.19` — `2026-12-15`（排除独立联系人集合的会话身份）

- 在 `11ce59b` 上复现同名联系人列表项导致合法回复误转人工、无原生 ID 时误取另一联系人 ID。另行复现列表项的候选人 ID 进入当前快照，以及集合内的选中项干扰左侧当前行判定。
- 标题定位、字段内取证和选中行读取排除独立集合。支持 UIA 集合及项目角色、通用控件暴露的 ARIA 集合角色和明确的联系人列表类名。读取消息和编辑器时仍可遍历正文。Button、Pane 和混合包装下的真实标题 ID 继续参与冲突判定。
- 无气泡类名时，回退读取消息列表须由列表或其子项的位置确认右侧消息区域。合成用例复现了标题联系人条目及左侧会话行被误读为消息的问题。修复后，只有真正的消息进入出箱。
- 新增六项永久回归，覆盖集合与真实标题并存、左右均无 ID、左右同为 A、进入时或生成期间发生真实冲突，以及其他集合控件、选中项和消息列表回退。合成回复同时核对写入、提交、出箱、元数据与姓名索引。
- 前轮标题与包装探针、1,920 个解析组合和 96 个集合对照通过。隔离 Python 全量共 641 项，639 项通过，Excel 集成和独立平台检出两项按环境跳过。隐私门禁扫描 389 个文件，零命中。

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

### v1.6.1-beta.2 - multi-source job merge

Job management is authoritative and data and recommendation dropdowns are merged as cross-check sources.


### beta2 build environment

Rust stable MSVC 1.100.1 is available through rustup, but the MSVC linker link.exe is absent. Install Visual Studio Build Tools with Microsoft.VisualStudio.Component.VC.Tools.x86.x64, then run cargo build --manifest-path apps/desktop/src-tauri/Cargo.toml --release.


### beta2 local fast install completed

Installed Visual Studio Build Tools 17.14.47 with MSVC and SDK components. Release host compiled with custom-protocol, copied over the registered install, --verify-installed-pair passed, and scripts/test-bundled-sidecar.ps1 passed for 1.6.1-beta.2 beta.


### v1.6.1-beta.3 - paging wheel target

Job list background wheel now targets the document viewport before card descendants and records scroll post results in paging metadata. The beta3 host was compiled with custom-protocol, overlaid into the registered install, pair verification passed, and sidecar health passed.

