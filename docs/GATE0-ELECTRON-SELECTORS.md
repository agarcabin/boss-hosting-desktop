# Gate 0 实机探针报告：BOSS 官方 Electron 客户端（v1.7.5.1078）

**`GATE0_STATUS: PARTIAL`**

> **结论摘要**：托盘单实例唤起（`2335.2 ms`）、Win32/DWM/DPI 几何读取、UIA3 COM 无障碍树激活（`80.06 ms`，0 次懒加载重试）、`LegacyIAccessiblePattern (10018)` / `InvokePattern (10000)` / `TextPattern (10014)` 暴露及 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏截图均**实测通过**。
> 判定为 **`PARTIAL`** 的两项硬原因：
> 1. **客户端当前处于未登录态（`#/login`）**：隐藏的主工作台窗口（`#/main/webview`）内嵌 `<webview>` 尚为 `about:blank`，因此推荐牛人页、电子简历浮层、同事记录页、消息列表与聊天编辑区尚未采样；
> 2. **关键架构发现（`MSAA Proxy` 无 CSS `ClassName`）**：BOSS 官方客户端 v1.7.5.1078 基于 **`Electron 22.3.24` / `Chromium 108.0.5359.215`**，默认通过 Windows `Microsoft: MSAA Proxy (IAccessible2)` 桥接 UIA3，导致 **100% DOM 子节点的 `CurrentClassName` 为空字符串 `""`**——现有网页版依赖 `by_class("card-item")` / `boss-chat-editor-input` 等 CSS 类名的选择器契约**无法直接照搬**，必须在登录后执行 Gate 0.5 补采并确认适配策略（测试 `--enable-features=UiaProvider` 或改写为无 `ClassName` 语义选择器）。

---

## 0. 探测环境与合规声明

| 项目 | 实测值 |
| :--- | :--- |
| 探测时间（UTC） | `2026-12-10T09:00:01Z`（主唤醒采样） / 复测同步一致 |
| 探针脚本 | [tools/gate0_probe_boss_electron.py](../tools/gate0_probe_boss_electron.py)（v1.0.0） |
| 便携 Python | `Python 3.12.14` + `_vendor/comtypes`（UIA3 `IUIAutomation` COM） |
| 目标宿主程序 | `C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe` |
| 客户端版本 | `FileVersion / ProductVersion = 1.7.5.1078` |
| 内核运行时（只读识别） | `Electron 22.3.24` / `Chromium 108.0.5359.215` / `ANGLE (libEGL + libGLESv2)` |
| 只读与隐私门禁 | **0 点击/输入/修改**、**0 候选人 PII 落盘**、**0 凭据**、**0 截图图片落盘**、**0 UAC 弹窗** |

---

## 1. 托盘单实例唤起与窗口几何实测

### 1.1 托盘隐藏态 → 单实例唤起
- **唤起前状态**：后台共 9 个相关进程（8 个 `boss-zhipin.exe` + 1 个 `boss-zhipin-daemon.exe`），枚举到 21 个顶层窗口，**可见窗口数 = 0**（完全隐藏在系统托盘，`Electron_NotifyIconHostWindow` 存在）。
- **唤起操作**：按正常方式启动一次 `C:\APP\BOSS直聘\boss-zhipin\boss-zhipin.exe`（Electron 单实例协议，无命令行注入、无 UAC）。
- **实测结果**：**唤起成功**，主可见窗口在 **`2335.2 ms`** 内恢复可见并置于前台（远低于 5 秒阈值）。

### 1.2 主可见窗口精确几何与 DPI

| 字段 | 实测值 |
| :--- | :--- |
| `HWND` | `3869054`（`0x3b097e`） |
| `PID` / `TID` | `113264` / `114376` |
| `ClassName` | **`Chrome_WidgetWin_0`**（注意：不是 `Chrome_WidgetWin_1`） |
| `WindowText` | `BOSS直聘` |
| 窗口状态 | `is_visible=true`, `is_iconic=false`, `is_zoomed=false`, `is_foreground=true` |
| `GetWindowRect` | `left=965, top=296, right=1592, bottom=1217`（`627 × 921`） |
| `GetClientRect` | `left=0, top=0, right=627, bottom=921`（`627 × 921`） |
| `DWMWA_EXTENDED_FRAME_BOUNDS` | `left=965, top=296, right=1592, bottom=1217`（`627 × 921`） |
| **DWM 阴影边差值** | **`left=0, top=0, right=0, bottom=0`**（Electron 无边框自绘窗口，无系统非客户区阴影偏移） |
| 所属显示器 | `\\.\DISPLAY1`（主屏），`rcMonitor = (0, 0, 2560, 1600)`，`rcWork = (0, 0, 2560, 1516)` |
| DPI 与缩放比 | `GetDpiForWindow = 168`，`GetDpiForMonitor = 168 × 168`，**`175.0%`** |
| 子窗口列表（`EnumChildWindows`） | `Chrome_RenderWidgetHostHWND`（`0x3103c4`, visible, `629×923`）、`Intermediate D3D Window`（`0x31034`, visible, `627×921`）、`OimeTsfNotifyWindow`（hidden, `0×0`） |

### 1.3 同进程多窗口拓扑（Phase 1 窗口绑定必读）

实测发现同属浏览器主进程 `PID=113264` 下**同时存在多个 `Chrome_WidgetWin_0` 顶层窗口**，且多个窗口共用标题 `BOSS直聘`：

| HWND | `ClassName` | 标题 | 可见性 | 尺寸 | UIA3 文档路由 | 角色判断 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `0x3b097e` | `Chrome_WidgetWin_0` | `BOSS直聘` | **Visible** | `627 × 921` | `file:///<path>/resources/app.asar/index.html#/login` | **登录窗口（当前显示）** |
| `0x3102a` | `Chrome_WidgetWin_0` | `BOSS直聘` | Hidden | `2358 × 1491` | `file:///<path>/resources/app.asar/index.html#/main/webview` + `about:blank` | **预分配主工作台窗口（含嵌套 `<webview>`）** |
| `0x31002` | `Chrome_WidgetWin_0` | `""` | Hidden | `1920 × 1103` | 0 个 `Document` | 后台离屏/辅助壳窗 |
| `0x7a09c2` / `0x31004` | `Chrome_WidgetWin_0` | `BOSS直聘` | Hidden | `81×65` / `80×64` | — | 托盘菜单/悬浮提示小窗 |
| `0x120bd4` | `Electron_NotifyIconHostWindow` | `""` | Hidden | `0 × 0` | — | 系统托盘图标宿主窗 |

> **关键设计约束**：
> 1. Rust `dock_manager.rs` 与 Python `BossElectronAdapter` **绝不能**仅按 `Chrome_WidgetWin_1` 或标题 `BOSS直聘` 匹配单窗口，必须同时过滤 `ClassName in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1")`、`IsWindowVisible == true` 且 `width >= 400 && height >= 300`。
> 2. 用户扫码登录成功后，客户端会隐藏登录窗 `0x3b097e` 并显示预分配的工作台窗 `0x3102a`——**主窗口 `HWND` 会发生切换**！`SetWinEventHook` 必须按 `boss-zhipin.exe` PID（或全局事件后按进程名过滤）跟踪，支持登录前后无缝重绑，并且仅在工作台窗（非 `#/login`）上启用托管与侧边栏完全功能。

---

## 2. Chromium 无障碍树（AXTree）与控件结构实测

### 2.1 AXTree 激活延迟与子窗口发现
- 首次 `ElementFromHandle(0x3b097e)` 耗时：**`12.86 ms`**（根节点 `ControlType=Pane`, `FrameworkId=Win32`）。
- 首次查询 `Document` 总耗时：**`80.06 ms`**（其中 `FindAll` 本身 `65.8 ms`），**第 1 次即返回 `Document`（懒加载重试次数 = 0）**。
- **嵌套子窗口发现验证**：对隐藏工作台窗口 `0x3102a` 直接调用 `ElementFromHandle(0x3102a).FindAll(Document)` 返回 **0**，但对其子窗口 `Chrome_RenderWidgetHostHWND`（`0x290f1c`）调用 `ElementFromHandle` 后成功枚举到 **2 个 `Document`**（外壳 `#/main/webview` + 内嵌 `about:blank`）。因此 Phase 1 **必须**沿用 `native_uia.py` 的 `window_docs()` 策略：同时遍历顶层 `HWND` 与全部 `Chrome_RenderWidgetHostHWND` 子窗口并按 `RuntimeId` 去重。

### 2.2 全部 `Document` 节点清单

| 所属窗口 | `ClassName` | `AutomationId` | `ValuePattern` / `Prop 30045` URL 模式 | `FrameworkId` | UIA Provider | 边界 | 子节点数 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `0x3b097e`（可见登录窗） | `Chrome_RenderWidgetHostHWND` | `<num-id>` | `file:///<path>/resources/app.asar/index.html#/login`（两来源一致） | `Chrome` | `Microsoft: MSAA Proxy (IAccessible2)` | `(965, 296, 629×923)` | 30（29 可见） |
| `0x3102a` → `0x290f1c`（隐藏工作台） | `Chrome_RenderWidgetHostHWND` | `<num-id>` | `file:///<path>/resources/app.asar/index.html#/main/webview` | `Chrome` | `Microsoft: MSAA Proxy (IAccessible2)` | 隐藏态 | 6 |
| `0x3102a` → `0x290f1c`（隐藏工作台内嵌） | — | — | `about:blank`（未登录占位 `<webview>`） | `Chrome` | `Microsoft: MSAA Proxy (IAccessible2)` | 隐藏态 | 0 |

### 2.3 当前页面状态、控件数量与 Pattern 支持率

当前可见窗口判定为 **`login_or_qrcode_page`（未登录页）**，检测到通用功能文案 `登录/注册`（`Button`）与 `发送验证码`（`Text`），ARIA 语义角色为 `banner (1)`、`main (1)`、`contentinfo (1)`。

- **控件数量统计（登录页 Document）**：`Button=1`、`ListItem=2`、`Edit=2`、`TabItem=0`、`Text=18`、`Group=3`、`Image=3`、`CheckBox=1`（合计 30 节点，遍历耗时 `54.3–58.5 ms`）。
- **Pattern 支持率（按交互控件类型）**：

| ControlType | 采样数 | `LegacyIAccessible (10018)` | `Legacy CurrentDefaultAction` 非空率（典型值） | `Invoke (10000)` | `Text (10014)` | `Scroll (10004)` | `Value (10002)` | `SelectionItem (10010)` | `ScrollItem (10017)` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Button` | 1 | **100%** | **100%**（`"按"`） | **100%** | 0% | 0% | 0% | 0% | 100% |
| `Edit` | 2 | **100%** | **100%**（`"激活"`） | **100%** | **100%** | 0% | **100%** | 0% | 100% |
| `ListItem` | 2 | **100%** | **100%**（`"点击"`） | **100%** | 0% | 0% | 0% | **100%** | 100% |
| `Text`（采样） | 1 | 100% | 0% | 0% | 0% | 0% | 0% | 0% | 100% |

> **正面验证**：`LegacyIAccessiblePattern (10018)` 的 `CurrentDefaultAction` 在中文本地化环境下返回非空动作词（`"按"` / `"点击"` / `"激活"`），且 `InvokePattern (10000)` 同步 100% 支持，完全兼容 `uia3_engine.py` 中 `LegacyIAccessible 优先 + Invoke 兜底` 的无焦点派发链路。

### 2.4 与现有网页版契约（`uia3_engine.py` / `native_uia.py`）的异同对比

| 契约维度 | 现有网页版（Codex IAB / 现代 Chromium） | BOSS Electron v1.7.5.1078 实测 | 差异与 Phase 1 影响 |
| :--- | :--- | :--- | :--- |
| 顶层窗口类名 | `Chrome_WidgetWin_1`（Codex 宿主） | **`Chrome_WidgetWin_0`**（且同 PID 存在多个同名窗） | **已确认不同**：必须放宽至 `Chrome_WidgetWin_0/1` 并按可见性+尺寸+路由区分登录窗与工作台窗 |
| 外壳 `Document` URL | `app://...` + `https://www.zhipin.com/web/...` | 登录窗 `file:///.../app.asar/index.html#/login`；工作台外壳 `file:///.../app.asar/index.html#/main/webview` + 嵌套 `<webview>` | **已确认不同**：外层壳文档为 `file://` + Hash 路由，不能用 `ANY_BOSS_RE` 拦截外层壳；需在 `#/main/webview` 内查找嵌套的业务 `Document` |
| UIA Provider 模式 | Chromium Native UIA Provider | **`Microsoft: MSAA Proxy (IAccessible2)`**（Electron 22.3.24 / Chromium 108） | **重大差异（高风险）**：DOM 子节点 `CurrentClassName` **全部为空 `""`（0/30 且隐藏壳 0/6）** |
| CSS 类名选择器（`card-item`、`candidate-card-wrap`、`has-viewed`、`lib-standard-resume`、`turn-btn next`、`close-btn`、`boss-popup__close`、`user-list b-scroll-stable`、`geek-item-wrap`、`conversation-main`、`message-item`、`boss-chat-editor-input`、`submit`） | 强依赖 `CurrentClassName` 精确/子集匹配 | 未登录态下 **0 命中**；且在默认 `MSAA Proxy` 下即使登录后 `CurrentClassName` 预计仍为空 | **硬阻断点待 Gate 0.5 验证**：必须登录后实测业务 `<webview>` 是否同样走 `MSAA Proxy` 无 `ClassName`，并评估下方三选一适配方案 |
| 业务 URL 路由（`DOC_URL_RE` / `c-resume` / `/web/chat/index`） | `https://www.zhipin.com/web/(chat/recommend\|frame/(recommend\|c-resume)/)` | 未登录，`<webview>` 为 `about:blank` | **未采样**：需登录后在推荐牛人/简历/消息页补测实际 `<webview>` URL |
| 动作派发 Pattern | `LegacyIAccessible (10018)` 优先 → `Invoke (10000)` | 实测 `Button`/`Edit`/`ListItem` 均 **100% 支持** `LegacyIAccessible`（中文动作名）+ `Invoke` | **完全兼容** |
| 滚动与文本读取 | `ScrollPattern (10004)` + `TextPattern (10014)` | `Edit` 100% 支持 `TextPattern` & `ValuePattern`；登录页无滚动容器故 `ScrollPattern` 待工作台补测 | `Text/Value` 兼容；`ScrollPattern` 需登录态补测 |

#### 针对「`CurrentClassName` 为空」的 Phase 1 评估选项（供架构决策 / Gate 0.5 验证）
1. **方案 A（优先在 Gate 0.5 验证）— 纯命令行开启 Chromium Native UIA Provider**：
   - 验证在用户正常退出托盘后，通过普通启动参数 `boss-zhipin.exe --enable-features=UiaProvider`（零修改 `app.asar`、零 DLL 注入）是否能让 Electron 22.3.24 / Chromium 108 启用 Native UIA Provider 并恢复暴露 HTML `class` 到 `CurrentClassName`。若生效，现有 287 项单测背后的选择器体系几乎零重写即可复用；前提是桌面端需检测已有无参启动实例并引导重启。
2. **方案 B — 纯 UIA3 无 `ClassName` 语义选择器**：
   - 保持零命令行依赖，仅用 `Document URL` + `ControlType` + `Name` + `AriaRole` + `BoundingRectangle` + 树层级结构重写选择器。需在登录后重点验证两处难题：推荐卡「已查看 `has-viewed`」状态标识、沟通消息流中「我方/对方/系统消息」方向判定（若无 CSS class，需确认是否可由气泡 X 坐标/子控件结构稳定区分）。
3. **方案 C（需显式架构审批）— 通过 `IAccessible2::attributes` 读取只读属性**：
   - 仅当方案 A 不可行且方案 B 无法区分 `has-viewed`/消息归属时，评估是否允许只读查询 `LegacyIAccessiblePattern.GetIAccessible()` → `IAccessible2::attributes`（Chromium 108 原生通过 IA2 暴露 `class:`/`tag:`/`id:`）；注意这会突破 `docs/PLAN.md` 当前“严禁 oleacc/IA2”口径，须先经主人拍板。

---

## 3. Electron GPU 窗口截图无黑屏实测（纯内存统计，0 落盘）

在主可见窗口 `0x3b097e`（`627 × 921`，`window_is_foreground=true`，含 `Intermediate D3D Window` 硬件加速层）上，于内存中执行 3 种 Win32 采集方式，分别统计**整窗**与**中心 60% 客户区 ROI**（防止标题栏/边框遮蔽黑屏客户区）：

| 采集方式 | API 返回 | 耗时 | 整窗 `mean_luma` / `var_luma` / `nonzero` | 中心 60% `mean_luma` / `var_luma` / `nonzero` / `nonwhite` | 亮度桶（/64） | 结论 |
| :--- | :---: | :---: | :--- | :--- | :---: | :--- |
| **`PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)`** | `True` | `83.5 ms` | `237.926` / `1377.361` / **`1.000000`** | **`230.070`** / **`2527.942`** / **`1.000000`** / `0.2382` | `51 / 64` | **PASS（清晰非黑屏，与屏幕画面中心区像素 100% 一致）** |
| `PrintWindow(hwnd, dc, 0)` | `True` | `74.1–80.8 ms` | `0.000` / `0.000` / **`0.000000`** | `0.000` / `0.000` / **`0.000000`** / `1.0000` | `1 / 64` | **FAIL（静默 100% 全黑屏！不可用）** |
| `BitBlt`（屏幕 DC 可见区域） | `True` | `81.1–92.6 ms` | `236.221` / `1642.753` / **`1.000000`** | **`230.070`** / **`2527.942`** / **`1.000000`** / `0.2382` | `51 / 64` | **PASS（前台未遮挡时非黑屏；遮挡时会截到上层窗口）** |

### Phase 1 电子简历 OCR 默认截图后端建议
- **默认无焦点后端**：采用 **`PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)`**（耗时 ~84ms，支持 D3D 合成内容，且无需将 BOSS 置前）。
- **强制防黑屏/防白屏守卫**：OCR 之前必须在内存中执行帧健康断言——若 `nonzero_pixel_ratio < 0.01` 或 `var_luma < 2.0` 或 `unique_luma_buckets <= 2`，立即 fail-closed 记为 `review`，严禁将黑屏/白屏送入 OCR 或误判候选人。
- **Gate 0.5 补充确认项**：在已登录工作台窗口（`0x3102a` 显示后）且处于**非前台/被其他窗口部分遮挡**状态下，复测一次 `PrintWindow(PW_RENDERFULLCONTENT=2)` 的客户区亮度统计，确保后台电子简历浮层同样 100% 非黑屏；若极端 GPU 驱动下出现异常，再启用 Windows.Graphics.Capture (WGC) / DXGI 作为二线兜底。

---

## 4. 本地构建工具链静默核查（只读，0 UAC）

| 组件类别 | 核查项 | 状态 | 路径 / 版本 |
| :--- | :--- | :---: | :--- |
| 前端运行时 | `node` / `npm` | **已安装** | `node v24.16.0`（`C:\Program Files\nodejs\node.EXE`），`npm 11.13.0` |
| WebView2 | Microsoft Edge WebView2 Runtime | **已安装** | `158.0.4370.61`（`C:\Program Files (x86)\Microsoft\EdgeWebView\Application`） |
| Rust 工具链 | `rustc` / `cargo` / `rustup` | **未安装** | — |
| Visual Studio / MSVC | `vswhere.exe` / `cl.exe` / VS BuildTools | **未安装** | 无 VS / BuildTools 实例 |
| MinGW / GCC / Clang | `gcc` / `g++` / `clang` / `clang-cl` / `lld-link` | **未安装** | `C:\msys64`、`C:\mingw64`、`C:\Program Files\LLVM` 均不存在 |
| Windows SDK | `C:\Program Files (x86)\Windows Kits\10` | **缺头文件与库** | 仅存在 `Catalogs`、`Debuggers`、`Windows Performance Toolkit`；**无 `Include/` 与 `Lib/`** |
| 本地编译判定 | `can_build_tauri_locally_now` | **`false`** | 本机当前无法直接执行 `cargo build` / `tauri build` |

### 构建策略建议
1. **立即启用 GitHub Actions `windows-latest` CI**：`windows-latest` 预装 Rust、MSVC Build Tools、Windows SDK、Node.js 与 NSIS，零本机环境侵入即可在 Phase 1 起完成 `cargo test`、`npm run build`、Tauri 打包与防泄密扫描。
2. **本机开发按需安装**：若需在本地高频迭代 `apps/desktop/src-tauri/`，需安装 `rustup`（`x86_64-pc-windows-msvc`）+ Visual Studio Build Tools（「使用 C++ 的桌面开发」工作负载 + Windows 10/11 SDK）。

---

## 5. Phase 1 `BossElectronAdapter` 必须遵循的契约与 Gate 0.5 待补采清单

### 5.1 已锁定契约（可直接落地到 Phase 1 骨架）
1. **进程与托盘唤起**：监控 `boss-zhipin.exe` 与 `boss-zhipin-daemon.exe`；若无可见顶层主窗，单次拉起 `boss-zhipin.exe` 并以 200ms 轮询等待 `<= 5000ms`。
2. **主窗口识别**：过滤 `process == boss-zhipin.exe` + `IsWindowVisible == true` + `ClassName in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1")` + `width >= 400 && height >= 300`；通过 `Document` URL 区分 `#/login`（待登录态，暂停托管并提示扫码）与 `#/main/webview`（已登录工作台）。
3. **几何与 DPI**：统一开启 `PerMonitorV2` 感知；几何计算以 `DWMWA_EXTENDED_FRAME_BOUNDS` 与 `GetMonitorInfoW.rcWork` 为准（实测 BOSS 无边框窗 `dwm_shadow_inset = (0,0,0,0)`，仍需保留 DWM 查询以兼容最大化/版本升级变化）。
4. **UIA3 文档发现**：必须同时对主 `HWND` 与其所有 `Chrome_RenderWidgetHostHWND` 子窗口执行 `ElementFromHandle` + `Document` 枚举并按 `RuntimeId` 去重，保留 200ms 步进、最长 2000ms 的 AXTree 重试退避。
5. **无焦点动作与截图**：动作继续走 `LegacyIAccessiblePattern (10018)` 优先 + `InvokePattern (10000)` 兜底（兼容中文 `CurrentDefaultAction`）；截图默认走 `PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)` + 内存非黑/非纯色断言。

### 5.2 未采样页面与 Gate 0.5 补采清单（需用户登录 BOSS 后执行）
由于本次探测时客户端停留在 `#/login`，以下页面尚未采样，**进入 Phase 1 业务选择器适配前必须先完成**：
- [ ] **登录态全量补采**：用户登录 BOSS 客户端后，依次停留在以下视图运行 `python tools/gate0_probe_boss_electron.py --no-wake`：
  1. **推荐牛人页**（记录实际 `<webview>` URL、卡片结构、筛选栏、岗位下拉、滚动容器 `ScrollPattern` 及「已查看」标识）；
  2. **电子简历浮层**（记录是否仍为独立 `frame/c-resume/` `Document`、打招呼/关闭/下一位按钮结构，并复测非前台遮挡态 `PrintWindow(PW_RENDERFULLCONTENT=2)`）；
  3. **同事沟通进度页**（记录 Tab 与记录列表结构）；
  4. **沟通消息列表与聊天编辑区**（记录会话项、消息气泡归属判定特征、输入框与发送按钮）；
  5. **多端登录提示弹窗**（确认在 Electron 内是同进程独立 `Chrome_WidgetWin_0` 还是页面内浮层）。
- [ ] **`CurrentClassName` 恢复实验**：单独验证退出托盘后以 `boss-zhipin.exe --enable-features=UiaProvider` 启动是否可切换出 Native UIA Provider 并暴露 CSS `CurrentClassName`；根据实测结果正式锁定方案 A 或方案 B。
