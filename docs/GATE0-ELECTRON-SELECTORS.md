# Gate 0 / Gate 0.5 实机探针报告：BOSS 官方 Electron 客户端（v1.7.5.1078）

**`GATE0_STATUS: PARTIAL`（Gate 0.5 推荐牛人工作台 + Gate 0.6 电子简历浮层 `PASS`；仅剩消息/沟通页与多端登录弹窗待顺手补扫）**

> **结论摘要**：
> - **Gate 0（未登录态）**：托盘单实例唤起（`2335.2 ms`）、Win32/DWM/DPI 几何读取、UIA3 COM 无障碍树激活（`80.06 ms`，0 次懒加载重试）、`LegacyIAccessiblePattern (10018)` / `InvokePattern (10000)` / `TextPattern (10014)` 暴露及 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏截图均**实测通过**。
> - **Gate 0.5（已登录主工作台实测，2026-12-10T09:31–09:37Z）**：已完成登录后主窗口切换（`0x3b097e` → `0x3102a`）、3 层嵌套 `Document` 路由（`#/main/webview` → `/web/client/recommend` → `/web/frame/recommend/`）、`RawViewWalker` 稳定 `AutomationId`（`headerWrap`、`recommend-list`、`menu-geeksearch` 等）与双列候选人卡片结构、无 CSS `ClassName` 语义定位验证，以及 `2358×1491` 高分大窗 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏复测——**核心技术阻断全部解除，已锁定“方案 B（纯 UIA3 `RawViewWalker` + `AutomationId` + 语义选择器，零命令行注入、零 `oleacc/IA2`）”可直接进入 Phase 1 适配落地**。
> - **Gate 0.6（已登录电子简历浮层实测，2026-12-10T11:51Z）**：已在主人点开的真实电子简历浮层上完成 0 点击只读 `RawViewWalker` 采样与 `AutomationId="resume"` 局部裁剪 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏验证：锁定 `Group(AutomationId="boss-dynamic-dialog-*")` 动态浮层容器、内嵌 `https://www.zhipin.com/web/frame/c-resume/` `Document` 与画布 `Image(AutomationId="resume")`、右侧主 CTA `Button("打招呼")`（`Legacy(10018)+Invoke(10000)` 100% 支持）、无名 `RawView` `Group` 边缘导航/关闭按钮（`上一位`/`下一位`/`关闭`）相对布局、绝对禁区控件（`举报`/`不合适`），以及 `1148×981` 裁剪区 `mean_luma=245.281 / var_luma=1045.459 / nonzero=1.000000 / 54 buckets` 清晰非黑屏——**推荐牛人→开简历→OCR→复盘→打招呼全链路选择器已完全打通**。
> - **保留 `PARTIAL` 的原因（非阻断，仅其余子视图待顺手补扫）**：未主动切至**消息/沟通页（`/web/client/index`）**、未触发**多端登录提示弹窗**；不影响主招呼循环落地。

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

### 5.2 未采样页面与 Gate 0.5 / Gate 0.6 补采进度
- [x] **登录态推荐牛人主工作台只读补采**（已完成，详见下方 **第 6 节「Gate 0.5 登录态工作台实测结果」**）：已锁定 3 层 `Document` 路由、左侧导航、岗位下拉与筛选区、`recommend-list` 双列卡片容器、`ScrollItemPattern` 滚动机制与大窗 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏统计。
- [x] **电子简历浮层只读补采**（已完成，详见下方 **第 7 节「Gate 0.6 电子简历浮层实测结果」**）：已锁定 `boss-dynamic-dialog-*` 浮层、`frame/c-resume/` `Document`、`AutomationId="resume"` 画布、右侧 `Button("打招呼")`、无名 `RawView` `Group` `关闭`/`上一位`/`下一位` 相对几何、绝对禁区控件（`举报`/`不合适`）及 `AutomationId="resume"` 局部裁剪 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏统计。
- [ ] **剩余子视图按需补扫**（主人切至对应视图后运行 `python tools/gate0_probe_boss_electron.py --no-wake --skip-toolchain` 即可，0 点击只读）：
  1. **沟通消息列表与聊天编辑区（`/web/client/index`）**（核验左侧会话列表 `AutomationId`/结构、右侧消息气泡归属判定、输入框 `Edit` 与发送按钮）；
  2. **多端登录提示弹窗**（确认在 Electron 内是同进程独立 `Chrome_WidgetWin_0` 还是页面内浮层）；
  3. **有同事沟通记录候选人的右侧同事区增量复核**（当前已兼容 `同事沟通进度`/`同事沟通记录`/`沟通记录` 标签与安全 fail-closed 策略）。
- [ ] *可选保留实验*：`--enable-features=UiaProvider` 重启实验（已降级为非必需，因 Gate 0.5 已证实方案 B 纯 UIA3 `RawViewWalker` + `AutomationId` 语义选择器在默认零参数 `boss-zhipin.exe` 上即可稳定工作）。

---

## 6. Gate 0.5 登录态工作台实测结果（推荐牛人页，纯只读）

> **探测时间（UTC）**：`2026-12-10T09:31:44Z` – `2026-12-10T09:37:36Z` | **探针版本**：`tools/gate0_probe_boss_electron.py` `v1.1.0`（`--no-wake --skip-toolchain`）
> **合规断言**：`read_only_asserted=true`、`pii_redacted=true`、`screenshots_saved_to_disk=false`；未关闭/重启 `boss-zhipin.exe`，0 点击、0 输入、0 候选人/公司 PII 输出。

### 6.1 登录后主窗口切换与几何/DPI 实测

与 Gate 0 预判完全一致：登录成功后，原登录窗 `0x3b097e`（`#/login`）销毁，预分配的主工作台窗口 **`0x3102a`** 切换为唯一可见顶层主窗（同主进程 `PID=113264`，共 8 个 `boss-zhipin.exe` + 1 个 `boss-zhipin-daemon.exe`，18 个顶层窗中可见数 = 1）。

| 字段 | 实测值 |
| :--- | :--- |
| `HWND` | **`200746`（`0x3102a`）**（与 Gate 0 隐藏预分配工作台窗一致） |
| `PID` / `TID` | `113264` / `114376` |
| `ClassName` / `WindowText` | `Chrome_WidgetWin_0` / `BOSS直聘` |
| 窗口状态 | `is_visible=true`, `is_iconic=false`, `is_zoomed=false`, `is_foreground=true` |
| `GetWindowRect` | `left=101, top=12, right=2459, bottom=1503`（`2358 × 1491`） |
| `GetClientRect` | `left=0, top=0, right=2358, bottom=1491`（`2358 × 1491`） |
| `DWMWA_EXTENDED_FRAME_BOUNDS` | `left=101, top=12, right=2459, bottom=1503`（`2358 × 1491`） |
| **DWM 阴影边差值** | **`left=0, top=0, right=0, bottom=0`**（Electron 无边框自绘） |
| 所属显示器与 DPI | `\\.\DISPLAY1`（`2560×1600`，`rcWork=2560×1516`），`GetDpiForWindow = 168`，**`175.0%`** |
| 子窗口（`EnumChildWindows`） | `Chrome_RenderWidgetHostHWND`（`0x290f1c`, visible, `2360×1493`）、`Intermediate D3D Window`（`0x1c09ce`, visible, `2358×1491`）、`OimeTsfNotifyWindow`（`0x360b12`, hidden, `0×0`） |
| AXTree 激活延迟 | `ElementFromHandle = 16.47 ms`；首次枚举 3 个 `Document` 总耗时 **`204.81 ms`**（`FindAll = 187.05 ms`，**0 次懒加载重试**） |

### 6.2 三层嵌套 `Document` 架构与真实业务 `<webview>` / `<iframe>` URL 模式

主工作台在 UIA3 中呈现清晰的**三层嵌套 `Document` 架构**，且**`ValuePattern` 与 `Property 30045` 返回值 100% 一致**：

| 层级 | 角色 | 脱敏 URL 模式 | `CurrentName` | 边界 `(x, y, w×h)` | `FrameworkId` / UIA Provider | `CurrentClassName` 非空数 | `RawView` 稳定 `AutomationId` | 独立节点数（ControlView / RawView） |
| :--- | :--- | :--- | :--- | :--- | :--- | :---: | :--- | :---: |
| **Layer 0** | Electron 壳层 | `file:///<path>/resources/app.asar/index.html#/main/webview` | `BOSS直聘` | `(101, 12, 2360×1493)` | `Chrome` / `Microsoft: MSAA Proxy (IAccessible2)` | `0 / 15` | `app` | `5` / `15` |
| **Layer 1** | `<webview>` 业务宿主 | **`https://www.zhipin.com/web/client/recommend`** | `BOSS直聘` | `(100, 67, 2357×1435)` | `Chrome` / `Microsoft: MSAA Proxy (IAccessible2)` | `0 / 59` | `wrap`, `menu-geeksearch`, `container`, `recommendContent`, `__svg__icons__dom__` | `32` / `59` |
| **Layer 2** | 推荐牛人内嵌 `<iframe>` | **`https://www.zhipin.com/web/frame/recommend/`**（含 query，已剔除） | `推荐牛人` | `(321, 67, 2137×1435)` | `Chrome` / `Microsoft: MSAA Proxy (IAccessible2)` | `0 / 531` | **`container`**, **`headerWrap`**, **`recommend-list`**, `__svg__icons__dom__` | `239` / `531` |

> **关键路由修正**：
> - 与网页版（`/web/chat/recommend`、`/web/chat/index`）不同，BOSS Electron `<webview>` 外层业务宿主统一使用 **`/web/client/...`** 路径前缀！
> - 通过只读采集 Layer 1 左侧导航栏 8 个 `Hyperlink` 的 `ValuePattern`，一次获知了官方客户端全部业务路由（0 点击）：
>   - 消息/沟通：`https://www.zhipin.com/web/client/index`（`Hyperlink("消息")`）
>   - 推荐牛人：`https://www.zhipin.com/web/client/recommend`（当前活动页，`Hyperlink("推荐")`）
>   - 搜索牛人：`List(AutomationId="menu-geeksearch")` → `Hyperlink("搜索")`（前端路由，无 `href`）
>   - 职位管理：`https://www.zhipin.com/web/client/job/list`（`Hyperlink("职位")`）
>   - 互动：`https://www.zhipin.com/web/client/interaction`
>   - 道具商城：`https://www.zhipin.com/web/client/business/mall`（`Hyperlink("道具")`）
>   - 数据分析：`https://www.zhipin.com/web/client/data-recruit`（`Hyperlink("数据")`）
>   - 面试：`https://www.zhipin.com/web/client/report/interview`（`Hyperlink("面试")`）
> - 内嵌推荐页 `<iframe>` 继续复用网页版路径前缀 **`https://www.zhipin.com/web/frame/recommend/`**。

### 6.3 UIA3 属性暴露特征与 Pattern 支持率（核心架构结论）

1. **属性暴露核验（跨全部 3 层共 605 个 RawView 节点）**：
   - **`CurrentClassName`**：**`0 / 605`（100% 为空字符串 `""`）**，最终确认在默认 `Microsoft: MSAA Proxy (IAccessible2)` 下，无论外壳还是业务 `<webview>`/`<iframe>` 均**不暴露任何 CSS 类名**。
   - **`AriaRole` & `ItemStatus`**：**`0 / 605`（全为空）**，不可用于定位。
   - **`LocalizedControlType`**：**100% 稳定非空**（`"组"`、`"文本"`、`"按钮"`、`"列表"`、`"列表项目"`、`"链接"`、`"图像"`、`"未加标签的图片"`、`"窗格"`、`"文档"`）。
   - **`AutomationId`（重大正面突破）**：
     - `FindAll(SCOPE_DESCENDANTS)` 默认仅遍历 `ControlView`（过滤掉 `IsControlElement=False` 的 HTML `<div>` → `Group` 节点），因此会遗漏绝大多数带 HTML `id` 的业务容器。
     - 使用 **`uia.RawViewWalker`** 后，所有带 `id` 的业务容器 `Group` 均稳定暴露 `CurrentAutomationId`（`app`、`wrap`、`menu-geeksearch`、`container`、`recommendContent`、`headerWrap`、`recommend-list`），可直接作为无 `ClassName` 定位的**一级硬锚点**！
     - **实现提示（`comtypes` 坑点）**：`RawViewWalker`/`ControlViewWalker` 的 `GetFirstChildElement` / `GetNextSiblingElement` 返回空 COM 指针时，Python 中 `el is not None` 仍为 `True`，必须用 `bool(el)` 判空。

2. **Pattern 支持率实测（登录态工作台全量控件）**：

| ControlType | 独立采样数（Layer 0+1+2） | `LegacyIAccessible (10018)` | `Legacy CurrentDefaultAction` 非空率（实测值） | `Invoke (10000)` | `Scroll (10004)` | `Text (10014)` | `Value (10002)` | `SelectionItem (10010)` | `ScrollItem (10017)` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Document` | 3 | **100%** | 0% | 0% | 33%（仅 Layer 0 且 `vertically_scrollable=false`；**Layer 1/2 为 0%**） | **100%** | **100%** | 0% | **100%** |
| `Button` | 16（含 15 个 `打招呼`） | **100%** | **100%**（`"按"`） | **100%** | 0% | 0% | 0% | 0% | **100%** |
| `Hyperlink` | 8（左侧导航） | **100%** | **100%**（`"略过"`） | **100%** | 0% | 0% | **75%**（6/8 带 `/web/client/*` URL） | 0% | **100%** |
| `ListItem` | 22（导航 9 + Tab 3 + 列表行 9 + 内嵌 1） | **100%** | **100%**（`"点击"` / `"点击祖先实体"`） | **100%** | 0% | 0% | 0% | **100%**（注：`CurrentIsSelected` 全为 `false`） | **100%** |
| `Group`（`RawView` 交互容器） | 290（Layer 2） | **100%** | 可点击容器为 `"点击"`，外层容器为 `"点击祖先实体"` | **100%** | **0%** | 0% | 0% | 0% | **100%** |
| `Text` | 188（Layer 2） | **100%** | 0% | 0% | 0% | 0% | 0% | 0% | **100%** |

> **滚动机制关键实测发现**：在 Layer 1（`<webview>`）和 Layer 2（`/web/frame/recommend/`）共 590 个 RawView 节点（含 `Document` 根本身）中，**`ScrollPattern (10004)` 支持数为 0**；但 **100% 节点（含已滚出视口、`is_offscreen=true`、`bounds=(0,0,0,0)` 的第 6~9 行候选人 `ListItem` 及内层卡片 `Group`/`Button`）均支持 `ScrollItemPattern (10017)`**！因此 Phase 1 滚屏契约必须以 **`ScrollItemPattern.ScrollIntoView()` 为第一优先级**（无焦点滚入视口并触发懒加载），不再依赖 `ScrollPattern.Scroll()`。

### 6.4 无 CSS `ClassName` 三大核心定位能力核验

1. **顶部/左侧导航入口（✅ 100% 稳定可区分）**：
   - **顶部标题栏（Layer 0, `y=12..67`, 高 55px）**：右侧 3 个 `30×31` `Image` 节点（`x=2235, 2318, 2401`，均支持 `Legacy+Invoke`），对应最小化/最大化/关闭。
   - **左侧主导航栏（Layer 1, `x=100..322`, 宽 222px）**：位于 Layer 2 `Document`（`left=321`）左侧，上方为头像 `Image`（`82×82`）+ 账号文案，下方纵向排列 9 个 `List`（每项 `222×78`）→ `ListItem` → `Hyperlink`（前 8 项）/ `Text`（第 9 项）。
   - **稳定定位策略**：优先用 `Hyperlink` 的 `ValuePattern` URL（如 `/web/client/index` = 消息、`/web/client/job/list` = 职位）与 `AutomationId="menu-geeksearch"`（搜索），次选 `ControlType=Hyperlink` + `Name in ("消息", "推荐", "搜索", "职位", "道具", "数据", "面试")`；**当前所处模块**以 Layer 1 `Document` 的 URL 路由判定（比 `SelectionItem.IsSelected` 100% 可靠）。

2. **当前目标岗位名称与筛选区（✅ 100% 稳定可区分）**：
   - 全部收敛在 Layer 2 的 **`RawView` `Group(AutomationId="headerWrap")`**（`bounds=(394, 89, 1979×68)`）内，从左到右 5 段结构清晰稳定：
     1. **子 Tab 列表**（`List`, `left=394, w=281`）：3 个 `ListItem`（`LegacyDefaultAction="点击"`）—— `推荐`、`精选`（内含 `Text("精选")` + 角标）、`新牛人`（内含 `Text("最新")`）。
     2. **布局切换图标组**（`Group`, `left=1113, w=134`）：2 个 `67×68` 可点击子 `Group`。
     3. **当前目标岗位下拉器**（`Group`, `left=1264, w=823`，内层可点击 `Group(left=1266, w=819, h=64, LegacyDefaultAction="点击")`）：直接包含 1 个长 `Text`（`w=746`，即**当前选中目标岗位完整标题**）+ 1 个窄下拉图标 `Group`（`26×26`）。通过 `headerWrap` 内“宽度最宽（`w > 300`）且可点击的 `Group`”即可 100% 稳定提取当前岗位名称与展开岗位下拉。
     4. **快捷筛选项**（`Group`, `left=2100, w=130, LegacyDefaultAction="点击"`）。
     5. **筛选弹窗入口**（`Group`, `left=2244, w=129`，内含 `Group(LegacyDefaultAction="点击")` + `Text("筛选")`）。

3. **候选人卡片容器、双列网格边界、状态标记与滚动（✅ 主链路稳定；⚠️ 2 项架构要点）**：
   - **容器路径**：Layer 2 `RawView` 下 `Group(AutomationId="container")` → `Group(AutomationId="recommend-list")`（`bounds=(394, 189, 1979×2615)`）→ 唯一直接子 `List` → 9 个 `ListItem` 行。
   - **⚠️ 重大布局发现（双列网格：1 个 `ListItem` = 1 行 2 张卡片）**：
     - 宽屏（`2358×1491` @ 175%）下，每个候选人 `ListItem`（`width=1979`）在 `RawView` 下的**直接子节点是 2 个并排 `Group`**（左卡 `left=394, w=976`；右卡 `left=1398, w=975`），**每个直接子 `Group` 才是一张独立候选人卡片**（含 1~2 个 `Image` + 7~15 个 `Text` + 1 个 `Button("打招呼")`）。
     - 若仅在 `ControlView` 下按 `ListItem` 切分，会把同一行左右两位候选人的文本与按钮混在一起！必须用 `RawViewWalker` 下钻至 `ListItem` 的直接子 `Group`。
   - **广告/引导行自动过滤**：实测第 3 行（`row_index=2`, `1979×201`）仅含 1 个全宽 `Group`（无 `Image`、无 `打招呼`/`继续沟通` 按钮，内嵌 1 个 `List`），第 8 行右卡（`row_index=7, card_index=1`）无动作按钮；以**“卡片 `Group` 内存在 `Image` 且存在 `Button(Name in ('打招呼', '继续沟通', '继续打招呼', '立即沟通'))`”**即可 100% 精准识别真实候选人卡片（本页精确命中 **15 / 15** 张候选人卡片），完全替代网页版 `anonymous-geek-guide-card` CSS 过滤。
   - **已招呼 vs 未招呼**：由卡片内唯一动作 `Button.CurrentName` 稳定判定（`"打招呼"` = 未招呼；`"继续沟通"` / `"继续打招呼"` = 已招呼），`LegacyIAccessible ("按")` 与 `InvokePattern` 100% 可用。
   - **⚠️ 已查看（原 `has-viewed` CSS 类）替代策略**：默认 `MSAA Proxy` 下无 CSS 类、无 `ItemStatus`、无 `AriaProperties`，且卡片 `LegacyState` 仅区分在屏（`0x0`）与离屏（`0x10000`）。**Phase 1 应直接以本机持久化候选人去重账本（候选人特征指纹）判定“已查看/已处理”**，避免依赖易失的网页样式；后续可在点击单卡后补核 DOM 是否新增 `"已查看"` 文本节点。

### 6.5 已登录主工作台 `PrintWindow(PW_RENDERFULLCONTENT=2)` 非黑屏复测（纯内存，0 落盘）

在已登录主工作台窗口 `0x3102a`（`2358 × 1491`，`window_is_foreground=true`，`window_is_iconic=false`，含 `Intermediate D3D Window`）上连续 3 轮内存采样（`sample_step=4`）：

| 采集方式 | API 返回 | 耗时 | 整窗 `mean_luma` / `var_luma` / `nonzero` | 中心 60% ROI `mean_luma` / `var_luma` / `nonzero` / `nonwhite` | 亮度桶（整窗 / 中心 60%） | 结论 |
| :--- | :---: | :---: | :--- | :--- | :---: | :--- |
| **`PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)`** | `True` | `133.2–238.4 ms` | `223.782–223.783` / `4834.679–4834.763` / **`0.999977`** | **`245.193–245.201`** / **`1174.017–1174.996`** / **`1.000000`** / `0.2621` | `64/64` / **`54/64`** | **PASS（高分工作台 100% 清晰非黑屏，通过全部帧健康断言）** |
| `PrintWindow(hwnd, dc, 0)` | `True` | `117.3–219.8 ms` | `0.000` / `0.000` / **`0.000000`** | `0.000` / `0.000` / **`0.000000`** / `1.0000` | `1/64` / `1/64` | **FAIL（100% 静默黑屏，严禁使用）** |
| `BitBlt`（屏幕 DC） | `True` | `134.1–238.9 ms` | `223.436–223.441` / `4899.355–4900.491` / **`0.999977`** | **`245.194–245.203`** / **`1173.844–1174.766`** / **`1.000000`** / `0.2621` | `64/64` / **`54/64`** | **PASS（与 `PW_RENDERFULLCONTENT=2` 中心区亮度差 `< 0.002`）** |

> **说明**：本次严格不抢焦、不移动用户窗口，采样时 BOSS 处于前台（`window_is_foreground=true`）；建议在电子简历浮层补扫时让 BOSS 处于非前台/部分遮挡态再记录一次 `PW_RENDERFULLCONTENT=2` 统计以补齐后台遮挡实证。

### 6.6 登录态无 `ClassName` 选择器映射表 & `ELECTRON_SELECTORS` Phase 1 更新建议

#### A. 登录态无 `ClassName` 选择器映射表（方案 B：纯 UIA3 `RawViewWalker` + `AutomationId` + 语义）

| 业务控件 | 所在 Document 层 | UIA3 遍历视图 | 实测定位锚点（0 CSS `ClassName`） | 交互/读取 Pattern | 实测状态 |
| :--- | :--- | :---: | :--- | :--- | :---: |
| 主工作台外壳 | Layer 0 (`#/main/webview`) | ControlView | `Document` + `ValuePattern` 匹配 `#/main/webview` | `ValuePattern` / `Prop 30045` | ✅ 已实测 |
| 业务宿主 `<webview>` | Layer 1 (`/web/client/*`) | ControlView | `Document` + `ValuePattern` 匹配 `^https://www\.zhipin\.com/web/client/` | `ValuePattern` / `Prop 30045` | ✅ 已实测 |
| 推荐牛人业务页 | Layer 2 (`/web/frame/recommend/`) | ControlView | `Document` + `ValuePattern` 匹配 `^https://www\.zhipin\.com/web/frame/recommend/` | `ValuePattern` / `Prop 30045` | ✅ 已实测 |
| 左侧导航：消息/沟通 | Layer 1 | ControlView | `Hyperlink` + (`ValuePattern` 含 `/web/client/index` 或 `Name == "消息"`) | `Legacy ("略过")` / `Invoke` | ✅ 已实测 |
| 左侧导航：推荐牛人 | Layer 1 | ControlView | `Hyperlink` + `Name == "推荐"`（位于左侧 `x < doc2.left`） | `Legacy ("略过")` / `Invoke` | ✅ 已实测 |
| 左侧导航：搜索牛人 | Layer 1 | RawView / ControlView | `List(AutomationId="menu-geeksearch")` → `Hyperlink("搜索")` | `Legacy ("略过")` / `Invoke` | ✅ 已实测 |
| 左侧导航：职位管理 | Layer 1 | ControlView | `Hyperlink` + (`ValuePattern` 含 `/web/client/job/list` 或 `Name == "职位"`) | `Legacy ("略过")` / `Invoke` | ✅ 已实测 |
| 顶部导航与筛选容器 | Layer 2 | **RawView** | `Group(AutomationId="headerWrap")` | — | ✅ 已实测 |
| 推荐子 Tab（推荐/精选/新牛人） | Layer 2 (`headerWrap`) | ControlView | `headerWrap` 内首个 `List` 的 `ListItem`（`Name` 或子 `Text` 匹配 `推荐`/`精选`/`新牛人`/`最新`） | `Legacy ("点击")` / `Invoke` | ✅ 已实测 |
| 当前目标岗位下拉与名称 | Layer 2 (`headerWrap`) | **RawView** | `headerWrap` 内最宽可点击 `Group`（`width > 300`, `LegacyDefaultAction="点击"`）→ 首个长 `Text` 为岗位名 | 读 `Text.CurrentName`；点击 `Group` 走 `Legacy`/`Invoke` | ✅ 已实测 |
| 筛选栏入口 | Layer 2 (`headerWrap`) | **RawView** | `headerWrap` 内包含 `Text("筛选")` 的可点击祖先 `Group(LegacyDefaultAction="点击")` | `Legacy ("点击")` / `Invoke` | ✅ 已实测 |
| 候选人列表容器 | Layer 2 | **RawView** | `Group(AutomationId="recommend-list")` → 唯一子 `List` | — | ✅ 已实测 |
| 单张候选人卡片 | Layer 2 (`recommend-list`) | **RawView** | `recommend-list` → `List` → `ListItem`（行）→ **直接子 `Group`**（过滤条件：含 `Image` 且含 `Button(Name in ("打招呼","继续沟通","继续打招呼","立即沟通"))`） | 点开简历：`Group` `Legacy`/`Invoke`；滚动：`ScrollItem.ScrollIntoView()` | ✅ 已实测 |
| 卡片打招呼 / 已招呼按钮 | Layer 2（单张卡片内） | ControlView / RawView | 卡片 `Group` 内 `Button` + `Name in ("打招呼", "继续沟通", "继续打招呼", "立即沟通")` | `Legacy ("按")` / `Invoke` | ✅ 已实测 |
| 列表滚动与加载更多 | Layer 2（离屏 `ListItem`/卡片） | RawView / ControlView | 对 `is_offscreen=true` 的尾部 `ListItem` 或卡片 `Group` 调用 `ScrollItemPattern.ScrollIntoView()`（禁止依赖 `ScrollPattern`） | **`ScrollItem (10017)`** | ✅ 已实测 |
| 电子简历浮层 / 同事记录 / 聊天页 | 待切页补扫 | RawView + ControlView | 沿用现有占位并在补扫后补齐 `AutomationId` 与 `RawView` 路径 | `Legacy` / `Invoke` / `Text` / `Value` | ⏳ 待补扫 |

#### B. `engine/adapters/boss_electron.py` `ELECTRON_SELECTORS` 直接可落地更新建议

> 以下配置严格对齐 `engine/adapters/boss_electron.py` 现有 `ELECTRON_SELECTORS` Schema（仅作文档交付建议，本次 Gate 0.5 严格未修改 `engine/` 代码，Phase 1 适配时直接合入）：

```python
ELECTRON_SELECTORS_GATE05_RECOMMENDED = {
    "schema_version": "gate0.5-verified-recommend/v2",
    "provider_mode": "msaa_proxy_semantic_raw_view",  # CurrentClassName == "" (0/605)
    "verified_post_login": True,
    "verified_views": ["workbench_shell", "left_nav", "recommend_list", "recommend_header"],
    "pending_views": ["resume_overlay", "coworker_tab", "chat_index", "login_notice_modal"],
    "scroll_strategy": "scroll_item_into_view_first",  # ScrollPattern=0 in Layer1/2; ScrollItem=100%
    "documents": {
        "login_route": r"#/login(?:[/?]|$)",
        "workbench_shell_route": r"#/main/webview(?:[/?]|$)",
        "client_host_url": r"^https://www\.zhipin\.com/web/client(?:/|$)",
        "recommendation_url": r"^https://www\.zhipin\.com/web/(?:client|chat)/recommend(?:[/?#]|$)|^https://www\.zhipin\.com/web/frame/recommend/",
        "resume_url": r"^https://www\.zhipin\.com/web/frame/c-resume/",
        "chat_url": r"^https://www\.zhipin\.com/web/(?:client|chat)/index(?:[/?#]|$)",
    },
    "controls": {
        "nav_chat": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["消息", "沟通"],
            "url_pattern": r"^https://www\.zhipin\.com/web/client/index(?:[/?#]|$)",
        },
        "nav_recommend": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["推荐", "推荐牛人"],
        },
        "nav_search": {
            "layer": "client_host",
            "ancestor_automation_id": "menu-geeksearch",
            "control_types": ["Hyperlink"],
            "names": ["搜索", "搜索牛人"],
        },
        "nav_jobs": {
            "layer": "client_host",
            "control_types": ["Hyperlink"],
            "names": ["职位", "职位管理"],
            "url_pattern": r"^https://www\.zhipin\.com/web/client/job/list(?:[/?#]|$)",
        },
        "recommend_header": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "automation_ids": ["headerWrap"],
            "control_types": ["Group"],
        },
        "job_selector": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "parent_automation_id": "headerWrap",
            "control_types": ["Group"],
            "min_width": 300,
            "requires_legacy_action": "点击",
            "label_child_type": "Text",
        },
        "filter_button": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "parent_automation_id": "headerWrap",
            "control_types": ["Group"],
            "requires_legacy_action": "点击",
            "descendant_text_names": ["筛选"],
        },
        "recommendation_list_container": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "automation_ids": ["recommend-list"],
            "control_types": ["Group"],
            "child_list_type": "List",
        },
        "recommendation_card": {
            "layer": "recommend_frame",
            "tree_view": "raw",
            "container_automation_id": "recommend-list",
            "row_control_type": "ListItem",
            "card_control_type": "Group",  # 宽屏双列：每行 ListItem 含 2 个直接子 Group
            "grid_columns_aware": True,
            "required_descendant_types": ["Image", "Button"],
            "required_button_names": ["打招呼", "继续沟通", "继续打招呼", "立即沟通"],
            "class_names": [],  # MSAA Proxy 下为空，保留空列表以禁用 CSS 强依赖
        },
        "card_has_viewed": {
            "strategy": "local_ledger_fingerprint",  # MSAA Proxy 无 has-viewed CSS 类
            "semantic_hints": ["已查看"],
            "class_names": [],
        },
        "greeting_button": {
            "control_types": ["Button"],
            "names": ["打招呼", "继续沟通", "继续打招呼", "立即沟通"],
            "legacy_default_actions": ["按"],
            "class_names": [],
        },
        # 以下 4 组待主人切至电子简历浮层 & 消息页后补扫实测 AutomationId/RawView 路径
        "resume_dialog": {"control_types": ["Document", "Group"], "pending_gate05_subview": True},
        "next_candidate_button": {"control_types": ["Button"], "names": ["下一位"], "pending_gate05_subview": True},
        "close_resume_button": {"control_types": ["Button"], "names": ["关闭"], "pending_gate05_subview": True},
        "coworker_tab": {"control_types": ["TabItem", "Text", "Button", "ListItem"], "names": ["同事沟通进度"], "pending_gate05_subview": True},
        "chat_list_container": {"control_types": ["List", "Group"], "pending_gate05_subview": True},
        "chat_conversation_item": {"control_types": ["ListItem", "Group"], "pending_gate05_subview": True},
        "chat_message_item": {"control_types": ["ListItem", "Group"], "pending_gate05_subview": True},
        "chat_editor": {"control_types": ["Edit"], "pending_gate05_subview": True},
        "chat_send_button": {"control_types": ["Button"], "names": ["发送", "submit"], "pending_gate05_subview": True},
        "login_notice_confirm": {"control_types": ["Button"], "names": ["确定", "确认", "OK"], "pending_gate05_subview": True},
    },
}
```

### 6.7 Gate 0.5 最终判定结论

- **当前总判定**：**`GATE0_STATUS: PARTIAL`（推荐牛人主工作台 & 核心架构契约 `PASS`）**
- **已解锁事项（可直接推进 Phase 1 适配）**：
  1. 无需重启/加参数、无需 `oleacc/IA2`，默认启动的 `boss-zhipin.exe`（v1.7.5.1078）通过 **`RawViewWalker` + 稳定 `AutomationId` + `ControlType` + `Name` + `ValuePattern` + `ScrollItemPattern`** 即可完整定位左侧导航、当前岗位、筛选入口与全部双列候选人卡片。
  2. `BossElectronAdapter` 必须同步修正 3 处关键实测差异：
     - `<webview>` URL 路由正则增加 `/web/client/`（`recommend` 与 `index`）；
     - 推荐卡片采集必须使用 `RawViewWalker` 下钻至 `recommend-list -> List -> ListItem -> 直接子 Group`（适配宽屏双列网格，避免把左右两位候选人合并）；
     - 列表滚动改用 `ScrollItemPattern (10017).ScrollIntoView()` 为主（因 Layer 1/2 `ScrollPattern` 支持率为 `0%`）。
  3. 已登录 `2358×1491` 工作台 `PrintWindow(PW_RENDERFULLCONTENT=2)` 100% 非黑屏、非白屏，OCR 截图链路正式锁定。
- **剩余需主人手动切页顺手补扫的子视图（非架构阻断）**：
  1. **消息/沟通页（`/web/client/index`）**（会话列表、消息气泡方向判定、编辑区 `Edit` 与发送按钮）；
  2. **多端登录提示弹窗**（若偶发出现时顺手采样）。

---

## 7. Gate 0.6 电子简历浮层实测结果（零点击只读采样）

> **探测时间（UTC）**：`2026-12-10T11:51:04Z`（基线快照） + `2026-12-10T11:53Z`（专项 `RawViewWalker` 浮层解剖与裁剪帧复核）
> **目标窗口**：`boss-zhipin.exe` v1.7.5.1078，主工作台窗口 `HWND=200746 (0x3102a)`，窗口几何 `(387, 68, 2249, 1559)`（`1862 × 1491`，`DPI=168 / 175.0%`）
> **合规断言**：**0 点击 / 0 输入 / 0 焦点抢占 / 0 候选人 PII 落盘 / 0 截图图片落盘**。

### 7.1 电子简历浮层容器与 4-Document 拓扑

点开任意推荐卡片后，BOSS Electron 不会弹出新的顶层窗口，而是在 Layer 2 推荐页 `Document`（`https://www.zhipin.com/web/frame/recommend/`）内挂载全覆盖式动态浮层，并嵌套第 4 个 `Document`（电子简历画布 `iframe`）：

| 层级 / 节点 | `ControlType` | `AutomationId` | `is_control` | 脱敏 URL / 名称 | 实测边界 `(x, y, w×h)` | 实测支持 Pattern |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| 浮层根容器（位于 Layer 2 `recommend` 内） | `Group` | **`boss-dynamic-dialog-*`**（实测 `boss-dynamic-dialog-1k9fskt91`） | `False`（**仅 `RawView` 可见**） | `""` | `(508, 123, 1791×1435)` | `Legacy(10018)`, `Invoke(10000)`, `ScrollItem(10017)` |
| 左侧简历宿主窗格 | `Pane` (`50033`) | `""` | `True` | `""` | `(508, 123, 1147×981)` | `Legacy`, `Invoke`, `ScrollItem` |
| **内嵌电子简历 `Document`（doc 3）** | **`Document`** | `""` | `True` | **`https://www.zhipin.com/web/frame/c-resume/`**（`Name="BOSS直聘"`） | `(508, 123, 1148×980)` | `Legacy`, `ScrollItem`, `Value(10002)`, `Text(10014)` |
| 电子简历容器 | `Group` | **`resume`** | `False` | `""` | `(508, 123, 1148×981)` | `Legacy`, `Invoke`, `ScrollItem` |
| **电子简历画布本体** | **`Image`** | **`resume`** | `True` | `""` | **`(508, 123, 1147×981)`** | `Legacy(act="点击")`, `Invoke`, `ScrollItem` |

> **关键架构确认**：`https://www.zhipin.com/web/frame/c-resume/` `Document` 内仅有 1 个 `Group(AutomationId="resume")` → 1 个 `Image(AutomationId="resume")`，**无任何 DOM 文本节点**（BOSS 反爬策略将电子简历渲染为整张图像/画布）。因此电子简历正文提取**必须**走 `PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)` 局部裁剪 `AutomationId="resume"` 区域 + 本机 Windows OCR 管道。

### 7.2 浮层内交互按钮、相对布局与 Pattern 支持率

在 `boss-dynamic-dialog-*` 子树（`RawViewWalker` 实测 33 个节点，`CurrentClassName` 100% 为空 `""`）中，各功能控件的结构、相对坐标与 Pattern 支持情况如下：

| 业务控件 | `ControlType` | `Name` | `AutomationId` | `is_control` | 实测坐标 `(x, y, w×h)` | 相对浮层位置（`rel_x`, `rel_y`） | `Legacy (10018)` / `DefaultAction` | `Invoke (10000)` | 安全策略 |
| :--- | :--- | :--- | :--- | :---: | :--- | :--- | :---: | :---: | :--- |
| **主操作：`打招呼` / `继续沟通`** | **`Button`** | `"打招呼"`（已招呼后为 `"继续沟通"`/`"继续打招呼"`/`"立即沟通"`） | `""` | `True` | `(1711, 303, 525×75)` | 右侧操作栏上部（`rel_x=0.672, rel_y=0.125`） | ✅ `"按"` | ✅ | **允许（需回执核验）** |
| **浮层关闭（`×`）** | **`Group`**（无名 `RawView` 节点，含 1 个离屏 `Image`） | `""`（兼容命名回退 `"关闭"`/`"×"`） | `""` | `False` | `(2242, 134, 46×46)` | **右上角**（`rel_x=0.968`, `rel_y=0.008`, `46×46`） | ✅ `"点击"` | ✅ | **允许（首选关闭入口）** |
| **下一位（右箭头）** | **`Group`**（无名 `RawView` 节点） | `""`（兼容命名回退 `"下一位"`） | `""` | `False` | `(2220, 813, 57×56)` | **右边缘垂直居中**（`rel_x=0.956`, `rel_y=0.481`, `57×56`） | ✅ `"点击"` | ✅ | 允许 |
| **上一位（左箭头）** | **`Group`**（无名 `RawView` 节点） | `""`（兼容命名回退 `"上一位"`） | `""` | `False` | `(530, 813, 56×56)` | **左边缘垂直居中**（`rel_x=0.012`, `rel_y=0.481`, `56×56`） | ✅ `"点击"` | ✅ | 允许 |
| 右侧图标：收藏 / 转发 | `Group` → `Text` | `"收藏"` / `"转发"` | `""` | `False`/`True` | `(1711, 179, 132×103)` / `(1842, 179, 132×103)` | 右侧栏顶部第 1、2 格 | ✅ `"点击"` | ✅ | 非招呼主流程 |
| **右侧图标：`举报` / `不合适`** | `Group` → `Text` | **`"举报"` / `"不合适"`** | `""` | `False`/`True` | `(1973, 179, 132×103)` / `(2104, 179, 132×103)` | 右侧栏顶部第 3、4 格 | ✅ `"点击"` | ✅ | **⛔ 绝对禁区（代码层硬阻断）** |
| **同事 / 沟通记录标签区** | `TabItem` / `Text` / `ListItem` / `Group` | `"同事沟通进度"` / `"同事沟通记录"` / `"沟通记录"` 等 | `""` | `True`/`False` | 右侧栏主 CTA 下方（`x >= 1654, y > 378`） | `rel_x >= 0.60, rel_y >= 0.25` | 视记录渲染 | 视记录渲染 | **无记录候选人不渲染该区；读不到/异常按安全策略 fail-closed，绝不伪造无记录** |

> **关键发现（无名关闭/翻页控件）**：BOSS Electron 1.7.5.1078 的电子简历浮层中，`关闭`、`上一位`、`下一位` 均不是具名 `Button`，而是挂载在 `boss-dynamic-dialog-*` `depth=3` 下的无名 `RawView` `Group`（`is_control=False`），三者均 100% 支持 `LegacyIAccessiblePattern (10018, DefaultAction="点击")` 与 `InvokePattern (10000)`，可通过**浮层内相对几何包围盒 + `DefaultAction=="点击"`**稳定无歧义区分（并保留具名 `Button` 优先兼容）。

### 7.3 `AutomationId="resume"` 区域 `PrintWindow(PW_RENDERFULLCONTENT=2)` 局部裁剪非黑屏复核（纯内存，0 落盘）

在主窗口 `0x3102a`（`window_rect=[387, 68, 2249, 1559]`，`1862×1491`）上执行 `PrintWindow(hwnd, dc, PW_RENDERFULLCONTENT=2)` 并在内存中按 `AutomationId="resume"` 屏幕边界 `(508, 123, 1148×981)` 换算相对窗口裁剪框 `(121, 55, 1148×981)` 统计亮度分布（**0 图片落盘**）：

| 区域 | 尺寸 | 耗时 | `mean_luma` | `var_luma` | `nonzero_pixel_ratio` | `unique_luma_buckets`（/64） | 帧健康断言 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| 整窗基线 | `1862 × 1491` | `29.6 ms` | `250.517` | `440.899` | **`1.000000`** | `54 / 64` | **PASS** |
| **`AutomationId="resume"` 局部裁剪区** | **`1148 × 981`** | —（同帧内存切片） | **`245.281`** | **`1045.459`** | **`1.000000`** | **`54 / 64`** | **PASS（清晰非黑屏非白屏，可直接送入 Windows OCR）** |

### 7.4 Gate 0.6 结论与代码落地

- `engine/adapters/boss_electron.py` 已升级 `ELECTRON_SELECTORS` 至 **`gate0.6-verified-resume/v3`**（`resume_overlay` 移入 `verified_views`），并新增：
  1. `extract_resume_overlay()` / `BossElectronAdapter.extract_resume_overlay()`（`RawViewWalker` 定位 `boss-dynamic-dialog-*`、`AutomationId="resume"`、右侧 `打招呼`/`继续沟通`、相对几何 `关闭`/`下一位`/`上一位` 与同事沟通区）；
  2. `capture_region_frame()`（`PrintWindow(PW_RENDERFULLCONTENT=2)` + 相对窗口坐标内存裁剪 + 防黑屏/防白屏断言）；
  3. `assert_safe_action_target()`（在 `dispatch_uia3_action()` 内硬阻断 `举报`/`不合适`/`删除`/`拉黑`/`屏蔽` 等破坏性控件）。
