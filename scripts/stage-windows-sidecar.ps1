param(
    [Parameter(Mandatory)] [string] $Python,
    [Parameter(Mandatory)] [string] $Version,
    [Parameter(Mandatory)] [ValidateSet('stable', 'beta')] [string] $Channel
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$stage = Join-Path $repo 'dist/windows-stage'
$engine = Join-Path $stage 'engine'
$runtime = Join-Path $stage 'runtime'
$pythonStage = Join-Path $runtime 'python'
$pythonRoot = Split-Path (Resolve-Path -LiteralPath $Python).ProviderPath -Parent
if (-not (Test-Path -LiteralPath (Join-Path $pythonRoot 'Lib/encodings') -PathType Container)) {
    throw 'Expected a standalone Windows CPython installation'
}

# Require a fresh staging directory so removed files cannot leak into a later bundle.
New-Item -ItemType Directory -Path $stage | Out-Null
Copy-Item -LiteralPath (Join-Path $repo 'engine') -Destination $engine -Recurse
Get-ChildItem -LiteralPath $engine -Recurse -Force -File -Filter '*.pyc' |
    Remove-Item -Force
Get-ChildItem -LiteralPath $engine -Recurse -Force -Directory |
    Where-Object Name -In '__pycache__', '.pytest_cache' |
    Sort-Object { $_.FullName.Length } -Descending |
    Remove-Item -Recurse -Force

$versionPath = Join-Path $engine 'version.json'
$info = Get-Content -LiteralPath $versionPath -Raw | ConvertFrom-Json
$info.version = $Version
$info.channel = $Channel
$info | ConvertTo-Json | Set-Content -LiteralPath $versionPath -Encoding utf8

& $Python (Join-Path $repo 'scripts/privacy_gate.py') --scan-all --root $engine
if ($LASTEXITCODE -ne 0) { throw 'Staged engine failed the privacy gate' }

New-Item -ItemType Directory -Path $runtime | Out-Null
Copy-Item -LiteralPath $pythonRoot -Destination $pythonStage -Recurse
$bundledPython = Join-Path $pythonStage 'python.exe'
& $bundledPython -I -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-compile -r (Join-Path $engine 'requirements.txt') comtypes
if ($LASTEXITCODE -ne 0) { throw 'Cannot install bundled Python dependencies' }
