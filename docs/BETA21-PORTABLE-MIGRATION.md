# Beta.20 便携版首次升级到 Beta.21

Beta.20 的设置页和托管自检会用当前引擎生成旧更新脚本。旧脚本先替换宿主，再复制引擎，遇到引擎文件独占锁时可能留下 Beta.21 宿主和 Beta.20 引擎。首次升级请退出 Beta.20，从已校验的 Beta.21 便携 ZIP 使用下列入口。

1. 从可信发布渠道取得 Beta.21 便携 ZIP 和 SHA-256，另外保留已经校验的 Beta.20 完整便携包。确认当前固定路径上的宿主、引擎均为 Beta.20，且现有内置 Python 运行时与新版兼容。
2. 从托盘退出招呼托管桌面端，确认该安装目录下的宿主和 Sidecar 都已退出。下面的 `$installDir` 应是现用快捷方式指向的 EXE 所在目录。
3. 在 PowerShell 中填写路径和官方 SHA-256。解包目录和迁移目录都应是新目录，位于现有安装之外。下列命令从新版包预备同路径升级，并输出所生成的脚本路径。

```powershell
$zip = 'D:\updates\BossHostingDesktop-0.0.2-beta.21-win64-portable.zip'
$sha = '<填写可信发布渠道提供的完整 SHA-256>'
$releaseDir = 'D:\updates\beta21-release'
$workDir = 'D:\updates\beta21-migration'
$installDir = 'D:\apps\BossHostingDesktop'

if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $sha) {
    throw '便携 ZIP 的 SHA-256 不符'
}
if ((Test-Path -LiteralPath $releaseDir) -or (Test-Path -LiteralPath $workDir)) {
    throw '请使用新的解包目录和迁移目录'
}
Expand-Archive -LiteralPath $zip -DestinationPath $releaseDir
& (Join-Path $releaseDir 'runtime/python/python.exe') -B -E -s `
    (Join-Path $releaseDir 'engine/prepare_portable_migration.py') `
    --archive $zip --sha256 $sha --install-dir $installDir --work-dir $workDir
if ($LASTEXITCODE -ne 0) { throw '准备迁移失败' }

powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $workDir 'apply-portable-update.ps1')
```

脚本在安装卷暂存并核对新宿主及全部引擎文件。EXE 的完整产品版本、引擎版本和引擎内的更新器版本必须都与目标一致。升级保留原快捷方式路径、`runtime/` 和引擎目录外的配置。重启后核对宿主与 Sidecar 均为 `0.0.2-beta.21`，并检查配置和托盘。

启动调用失败时，脚本尝试恢复升级前的宿主和引擎。恢复受阻时，安装目录的 `.portable-update/pending` 和 `.portable-update/RECOVERY.txt` 会阻止启动。保留该目录及迁移目录中的脚本、暂存文件和日志，释放文件锁后重跑**同一个** `apply-portable-update.ps1`。脚本会先完成恢复，再尝试升级。启动调用成功只表示 Windows 接受了进程创建，应用健康仍需在启动后核对。

如果旧脚本已经留下错配文件，或旧运行时兼容性无法确认，请使用已校验的完整 Beta.21 ZIP 解压到新的便携目录，从新目录启动并核对版本、配置和托盘，再更新快捷方式。保留之前的目录和日志用于排查。
