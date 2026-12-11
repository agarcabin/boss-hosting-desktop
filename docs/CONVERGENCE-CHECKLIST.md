# 旧服务收敛至统一 `/platform/` 切换核对清单

> **适用范围**：在正式停用/只读化历史分散服务（旧 `/console/`、`/rag/`、`/dashboard/` 与 `kanban.agar-cabin.site`）并将全量招聘业务流量收敛至统一招聘一体化平台 `/platform/` 前的最终上线核对清单。
> **操作原则**：本文档仅用于切流前核验与回滚准备，**不修改线上旧服务**，严禁在清单或日志中记录明文凭据、内网 IP、私有密钥或候选人 PII。
> **关联客户端版本**：`v0.0.1-beta.2`（`beta` 通道，`epoch: 2`）

---

## 一、桌面端（`v0.0.1-beta.2`）切流前置核验（2026-12-11 实测）

| 序号 | 检查项 | 核验标准 | 实测状态 |
| :--- | :--- | :--- | :--- |
| D1 | 统一入口默认指向 `/platform` | 新装与升级客户端默认仅连接 `/platform`，历史 `127.0.0.1:8095` 自动平滑迁移 | 已通过 |
| D2 | 双侧防 `v0.1.0` 回退保护 | 服务端 `GET /platform/api/v1/desktop/updates/latest` 不再返回历史 `v0.1.0`；客户端 `updater.py` + `updater.rs` 双侧强制拦截 `v0.1.0` | 已通过（服务端 `source=database` 返回 `0.0.1` 基线；客户端拦截 `ignored_legacy_v010`） |
| D3 | 断网重传队列磁盘持久化 | `%LOCALAPPDATA%\BossHostingDesktop\platform_retry_queue.json` 原子写盘、重启恢复与上线自动补传 | 已通过（本机路径就绪，离线入队→重启重载→恢复补传 `succeeded=1`） |
| D4 | 自动回复三轨 RAG 对外锁死 | `cloud.py` 与 `platform_client.py` 强制传递 `channel="external"` 与 `include_internal=False`，并二次拦截服务端意外返回的 `internal` 来源转人工 | 已通过（单测 + 契约实测双重确认） |
| D5 | 词库版本升级提醒 | 团队词库更新或个人草稿落后于团队新版时展示轻量提醒与网页端跳转入口 | 已通过（`wordbook_notice.test.ts` 已纳入 `npm test`） |
| D6 | 零泄密与人机验证红线 | `privacy_gate.py` 0 findings；零自动绕过验证码逻辑 | 已通过 |

> **端云联调补充注记**：实测 `/platform/api/v1/desktop/updates/latest?channel=beta&current_version=0.0.1-beta.1` 当前由服务端数据库返回 `latest_version: "0.0.1"`（`channel: "stable"`，`download_url: ""`）占位基线，已彻底阻断旧 `v0.1.0`；建议在发布正式/Beta 安装包后同步向服务端发布表写入对应版本记录与 `sha256` / 下载地址，以使 `channel=beta` 精准返回最新 Beta 版本。

---

## 二、旧服务逐项收敛切换核对清单

### 1. 旧 `/console/`（原独立控制台与白名单/账号管理）
- [ ] **账号与权限全量迁移核对**：确认所有在职招聘顾问、管理员白名单账号均可在 `/platform/` 正常登录，且角色权限（管理员 / 团队长 / 招聘顾问）与旧 `/console/` 一致。
- [ ] **桌面端登录与注册入口核对**：确认桌面端「注册账号」跳转 `/platform/?tab=register`、DPAPI 自动登录、Token 刷新与权限拉取均不依赖 `/console/`。
- [ ] **词库与企业/岗位主数据对账**：抽检旧 `/console/` 中的在招企业、岗位与词库版本已完整落入 `/platform/` 数据库，无孤立岗位或缺失个人草稿。
- [ ] **历史统计与映射回溯**：确认今日/历史岗位映射、昨日业绩采集（`POST /api/v1/performance/daily/ingest`）与异常错误上报（`POST /api/v1/error-reports`）全部写入 `/platform/`。
- [ ] **下线前只读观察期**：先将旧 `/console/` 设为只读公告页（引导访问 `/platform/`），保留 7 天零写入观察期后再停服。

### 2. 旧 `/rag/`（原独立知识库与自动回复服务）
- [ ] **三轨知识库完整性核对**：确认岗位核心库（`job_core`）、补充问答（`supplemental_qa`）与参考文档（`reference_doc`）均已迁移至 `/platform/`，且内部文档严格标记 `visibility=internal`。
- [ ] **对外自动回复隐私围栏核对**：确认 `/platform/api/v1/knowledge/query` 对 `channel=external` + `include_internal=false` 请求零泄露内部策略/返费文档；桌面端 `cloud.py` 已启用二次拦截转人工兜底。
- [ ] **未答问题闭环核对**：确认无法回答的问题自动写入 `/platform/api/v1/unanswered-questions`，团队可在网页端审核补充并回流知识库。
- [ ] **遗留客户端排查**：通过网关访问日志确认连续 72 小时无活跃客户端继续调用旧 `/rag/` 接口（`BOSS_KB_URL` 历史配置均已切换至 `/platform`）。
- [ ] **旧数据快照归档**：下线前对旧 `/rag/` 知识库文档与问答记录完成只读冷备份。

### 3. 旧 `/dashboard/`（原独立数据看板与遥测面板）
- [ ] **指标口径一致性对账**：抽样比对 3~7 天内 `/platform/` 与旧 `/dashboard/` 的核心指标（打招呼数、沟通数、收获简历、交换电话微信、接受面试、自动回复命中率），确认口径差异为 0 或已有明确说明。
- [ ] **桌面端遥测与昨日业绩全量入库**：确认桌面端批量遥测（`/telemetry/events/batch`）与 BOSS「数据」页昨日业绩上报全部命中 `/platform/`，且离线重试队列无积压。
- [ ] **导出与权限核对**：确认运营/管理层所需的日报/周报导出与按顾问/企业筛选功能在 `/platform/` 可完整替代旧 `/dashboard/`。
- [ ] **301/公告引导**：在旧 `/dashboard/` 入口添加跳转至 `/platform/` 看板页的提示横幅，观察 7 天无新增访问后再停用。

### 4. `kanban.agar-cabin.site`（原独立看板/协作站点）
- [ ] **业务入口替代确认**：确认原 `kanban.agar-cabin.site` 承载的招聘进度、待处理事项、岗位跟进或协作视图均已在 `/platform/` 中有对应页面承接。
- [ ] **外部书签与通知链接清理**：排查群通知、浏览器书签、自动化脚本与文档中指向 `kanban.agar-cabin.site` 的链接，统一更新为 `/platform/` 对应入口。
- [ ] **DNS / TLS / 反向代理收敛计划**：切换期先配置 HTTPS 公告或 302 跳转至 `/platform/`（保留 14 天过渡期），避免历史链接直接 404/502；确认无依赖后再回收证书与后端容器。
- [ ] **只读归档**：导出历史看板任务与状态记录作只读归档，确保审计与复盘可追溯。

---

## 三、统一切流窗口与回滚预案

1. **分阶段切换顺序**：
   - **阶段 1（双跑核对，当前）**：桌面端 `v0.0.1-beta.2` 默认直连 `/platform/`，旧服务保持只读/低流量运行，持续监控网关日志与 `/platform` 错误上报列表。
   - **阶段 2（入口收敛）**：对旧 `/console/`、`/rag/`、`/dashboard/` 与 `kanban.agar-cabin.site` 挂出统一切换提示并关闭旧写入入口（只读保留 7 天）。
   - **阶段 3（正式停服归档）**：确认 72 小时零生产写入与零业务报错后，完成数据库冷备份并停用旧容器/进程。
2. **回滚触发条件与动作**：
   - 若切流后 `/platform/` 出现登录大面积失败、RAG 响应异常或业绩上报持续 5xx，立即恢复旧服务只读/写入入口，并通知桌面端在「高级设置」临时回指备用地址，同时借助 `platform_retry_queue.json` 保留断网期全部待上报数据，确保业务零丢数。
