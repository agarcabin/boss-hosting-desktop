# Beta.22 便携版升级和恢复

已发布的 beta.22 在「立即重启并更新」之前，用**当前安装的** `engine/updater.py` 生成 PowerShell 脚本。该脚本在 Windows PowerShell 5.1 中使用 `Move-Item`。遇到已安装引擎的文件锁时，目录内的文件可能只移动一部分。此时反复执行旧脚本可能把剩余文件移到另一层 `failed-engine/engine`，固定路径上的宿主、侧车均可能缺失。目标 ZIP 中的更新器无法改变该脚本。

## 先确定入口和文件来源

从系统托盘退出该目录的桌面端，等待其侧车退出。保留现有安装、原更新脚本、日志、两个完整 ZIP、恢复标记和所有备份。把官方 beta.22 完整便携包放在安装目录之外。工具内置了该发行包经过独立核对的 SHA-256。更新锁、宿主、侧车或引擎仍受占用时，先正常退出占用程序。

使用**安装目录外**的可信 Python 3.12 和本次修复的 `engine/portable_beta22.py`。可从受信任的修复提交使用整个源码树。正式分发时应先从官方 Release 的同名 `.sha256` 文件校验包含此工具的完整 ZIP，再解压到新目录。该 ZIP 中的 `runtime/python/python.exe` 也可作为独立解释器。已发布 beta.22 和未包含本修复的 beta.23 CI 制品均缺少这个入口。

以下 PowerShell 示例在可信修复树的根目录执行。将变量换成当地实际位置，固定安装路径取现用快捷方式的「目标」所在目录。安装卷需能另存原安装的完整副本、解压的发行包和升级备份。

```powershell
$python = 'D:\tools\python312\python.exe'
$install = 'D:\apps\BossHostingDesktop'
$oldZip = 'D:\updates\BossHostingDesktop-0.0.2-beta.22-win64-portable.zip'
$tool = (Resolve-Path -LiteralPath '.\engine\portable_beta22.py').Path
```

## 旧脚本失败后恢复到 beta.22

```powershell
& $python -I -B $tool --install $install --beta22-package $oldZip
if ($LASTEXITCODE -ne 0) { throw '恢复未完成，请保留安装和维护目录' }
```

工具先验证官方旧包摘要，再运行解压后的旧宿主 `--verify-installed-pair`。持有安装独占更新锁后，工具按官方旧包逐文件核对残存引擎、旧宿主和备份。对已经复现的目录布局，所有旧碎片合起来必须覆盖官方完整旧引擎。来源冲突、文件缺失、未知布局、重解析点或摘要错误都会停止恢复。待发布的 `next.exe` 和 `next-engine` 随旧现场存档，恢复过程中只会从核验过的 beta.22 包补回缺项。

工具在安装目录旁输出唯一维护目录。首次写入前，`original-install` 保存并逐文件核对原安装快照，唯一排除项是当前持有的互斥文件。恢复过程中，旧标记一直阻止应用启动。完整宿主与引擎还原后，工具将整份旧事务目录原子重命名到 `legacy-transaction`，释放锁，并在固定路径运行真实宿主配对预检。原安装的 `runtime`、设置和安装目录外的用户状态均保留。

中断或锁定后，保留每个维护目录，解锁后重新执行同一条恢复命令。已经恢复的文件必须再次通过摘要校验。完整旧安装再次执行时只做校验。恢复成功后，可从原快捷方式启动 beta.22。

## 完整 beta.22 安全升级到 beta.23

官方 beta.23 便携包和对应校验文件就绪后，在安装外放好目标 ZIP，运行同一个外部入口。已失败的旧现场也可先单独恢复至 beta.22。

```powershell
$newZip = 'D:\updates\BossHostingDesktop-0.0.2-beta.23-win64-portable.zip'
& $python -I -B $tool --install $install --beta22-package $oldZip --target-package $newZip
if ($LASTEXITCODE -ne 0) { throw '升级未完成，请保留安装和维护目录' }
```

升级模式从项目官方 Release 获取目标 ZIP 的具名摘要，核对归档、暂存载荷和目标宿主配对。外部修复版生成的 `apply-portable-update.ps1` 将已核对的 beta.22 宿主与引擎清单绑定到这次操作。脚本使用同卷原子重命名，保留完整旧组件和安装目录外的现场快照。成功后，安装目录内的 `.portable-backup-*` 保留事务记录及 `previous.exe`、`previous-engine`。固定路径上的快捷方式继续有效。

**新版脚本中断**时，解锁后重跑本次维护目录内的 `apply-portable-update.ps1`。它会在更新锁下校验旧组件并恢复，然后继续升级。目标已经完整发布时，重跑会验证目标并退出。此时可用原快捷方式启动。遇到不明事务、无法校验的组件、校验文件缺失或无法取得安装锁，请保留现场供人工核对。完成应用启动、侧车健康和用户配置核对前，保留全部维护目录和备份。

## 隔离复验

标准 Windows 单元测试包含安装文件独占、原子重命名中断、恢复中断、宿主锁、错配拒绝及同路径启动回归。要执行实包回归，将 `TEST_BETA22_ZIP`、`TEST_BETA23_ZIP` 和 `TEST_BETA23_SHA256` 指向已独立核验的本地测试制品，然后执行以下命令。测试只在新临时目录运行。测试中的摘要传输夹具和图形重启拦截仅存在于测试代码。

```powershell
$env:PYTHONPATH = 'engine;.'
python -m unittest discover -s tests -p 'test_beta22_portable_packages.py' -v
```

本轮使用官方 beta.22 和提交 `c6d6ead` 的 beta.23 CI 便携包。正式 beta.23 校验文件实测返回 HTTP 404。公开分发修复工具、用正式发行包复核实际更新链及图形宿主完整启动仍待完成。
