param(
    [Parameter(Mandatory)] [string] $Artifacts,
    [Parameter(Mandatory)] [string] $Version,
    [Parameter(Mandatory)] [string] $Channel
)

$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'The NSIS smoke test requires a disposable GitHub-hosted Windows runner'
}

$uninstallKeys = @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*'
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*'
    'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
if ((Get-ItemProperty $uninstallKeys -ErrorAction SilentlyContinue |
        Where-Object DisplayName -EQ 'Boss Hosting Desktop') -or
    (Test-Path (Join-Path $env:LOCALAPPDATA 'Boss Hosting Desktop')) -or
    (Test-Path (Join-Path $env:LOCALAPPDATA 'BossHostingDesktop')) -or
    (Get-Process 'boss-hosting-desktop' -ErrorAction SilentlyContinue)) {
    throw 'The smoke runner already has an application install, process or state'
}

function Invoke-Installer([string] $Path, [string] $Arguments) {
    $process = Start-Process -FilePath $Path -ArgumentList $Arguments -PassThru -Wait
    if ($process.ExitCode -ne 0) { throw "$Path exited with code $($process.ExitCode)" }
}

$artifactsRoot = (Resolve-Path -LiteralPath $Artifacts).ProviderPath
$installer = Join-Path $artifactsRoot "招呼托管平台-Setup-$Version-x64.exe"
if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) {
    $installer = Join-Path $artifactsRoot "BossHostingDesktop-Setup-$Version-x64.exe"
}
$zip = Join-Path $artifactsRoot "BossHostingDesktop-$Version-win64-portable.zip"
$root = Join-Path $env:RUNNER_TEMP "boss-package-smoke-$([guid]::NewGuid().ToString('N'))"
$portable = Join-Path $root 'portable'
$cleanInstall = Join-Path $root 'clean install'
$upgradeInstall = Join-Path $root 'upgrade install'
$portableState = Join-Path $root 'portable-state'
$cleanState = Join-Path $root 'clean-state'
# The guard above ensures this is a fresh profile. Seed the usual state path
# so the upgrade assertion covers data the installer could actually affect.
$upgradeState = Join-Path $env:LOCALAPPDATA 'BossHostingDesktop'
New-Item -ItemType Directory -Path $root, $portableState, $cleanState | Out-Null

$baselineName = 'BossHostingDesktop-Setup-0.0.2-beta.18-x64.exe'
$baseline = Join-Path $root $baselineName
gh release download v0.0.2-beta.18 --repo agarcabin/boss-hosting-desktop --pattern $baselineName --dir $root
if ($LASTEXITCODE -ne 0) { throw 'Could not download the beta.18 reference installer' }
$env:GH_TOKEN = $null
$baselineHash = 'e314c97f15a23a6ab2a3998930bb1e7cb37403fb564464bced1b10ec27154ab9'
if ((Get-FileHash -LiteralPath $baseline).Hash -ne $baselineHash) { throw 'beta.18 setup digest mismatch' }

function Assert-BundleParity([string] $Install) {
    & (Join-Path $Install 'runtime/python/python.exe') -IB (Join-Path $PSScriptRoot 'test_bundled_vdd.py') $Install
    if ($LASTEXITCODE -ne 0) { throw 'Bundled virtual display verification failed' }
    foreach ($file in @('engine/version.json', 'engine/hosting_sidecar/server.py', 'runtime/python/python.exe', 'runtime/vdd/parsec-vdd-0.41.0.0.exe')) {
        $actual = (Get-FileHash -LiteralPath (Join-Path $Install $file)).Hash
        $expected = (Get-FileHash -LiteralPath (Join-Path $portable $file)).Hash
        if ($actual -ne $expected) { throw "NSIS and portable ZIP differ for $file" }
    }
}

Push-Location $root
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $portable
    if (-not (Test-Path -LiteralPath (Join-Path $portable 'boss-hosting-desktop.exe') -PathType Leaf)) {
        throw 'Portable ZIP is missing its desktop host'
    }
    & (Join-Path $PSScriptRoot 'test-bundled-sidecar.ps1') -Bundle $portable -State $portableState -Version $Version -Channel $Channel

    # /D must be the final argument and NSIS requires the path without quotes.
    Invoke-Installer $installer "/S /NS /D=$cleanInstall"
    Assert-BundleParity $cleanInstall
    # Tauri patches the NSIS host's bundle type when creating the installer.
    $cleanHostHash = (Get-FileHash -LiteralPath (Join-Path $cleanInstall 'boss-hosting-desktop.exe')).Hash
    & (Join-Path $PSScriptRoot 'test-bundled-sidecar.ps1') -Bundle $cleanInstall -State $cleanState -Version $Version -Channel $Channel
    Invoke-Installer (Join-Path $cleanInstall 'uninstall.exe') '/S'

    Invoke-Installer $baseline "/S /NS /D=$upgradeInstall"
    $upgradeHost = Join-Path $upgradeInstall 'boss-hosting-desktop.exe'
    $oldHostHash = (Get-FileHash -LiteralPath $upgradeHost).Hash
    if ($oldHostHash -eq $cleanHostHash) { throw 'Upgrade setup did not start with the beta.18 host' }
    if (Test-Path (Join-Path $upgradeInstall 'engine/hosting_sidecar/server.py')) {
        throw 'Expected the original beta.18 NSIS package to lack its sidecar'
    }
    New-Item -ItemType Directory -Path $upgradeState | Out-Null
    $settings = Join-Path $upgradeState 'settings.json'
    Set-Content -LiteralPath $settings '{"check_beta_updates":false}'
    $settingsHash = (Get-FileHash -LiteralPath $settings).Hash
    # Exercise lookup of the previous install path through NSIS, without /D.
    Invoke-Installer $installer '/S /NS /UPDATE'
    Assert-BundleParity $upgradeInstall
    if ((Get-FileHash -LiteralPath $upgradeHost).Hash -ne $cleanHostHash) {
        throw 'Upgrade did not replace the beta.18 host with the current NSIS host'
    }
    & (Join-Path $PSScriptRoot 'test-bundled-sidecar.ps1') -Bundle $upgradeInstall -State $upgradeState -Version $Version -Channel $Channel
    if ((Get-FileHash -LiteralPath $settings).Hash -ne $settingsHash) {
        throw 'Upgrade did not preserve the synthetic settings'
    }
    Invoke-Installer (Join-Path $upgradeInstall 'uninstall.exe') '/S'
} finally {
    Pop-Location
}
