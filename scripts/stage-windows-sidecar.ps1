param(
    [Parameter(Mandatory)] [string] $Python,
    [Parameter(Mandatory)] [string] $Version,
    [Parameter(Mandatory)] [ValidateSet('stable', 'beta')] [string] $Channel
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path $PSScriptRoot -Parent
$stage = Join-Path $repo 'dist/windows-stage'
# Keep the redistributable out of the portable runtime and the installed payload.
$prereqs = Join-Path $repo 'dist/windows-prereqs'
New-Item -ItemType Directory -Force -Path $prereqs | Out-Null
$vc = Join-Path $prereqs 'vc_redist.x64.exe'
if (-not (Test-Path -LiteralPath $vc -PathType Leaf)) {
    Invoke-WebRequest -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' -OutFile $vc -UseBasicParsing
}
$signature = Get-AuthenticodeSignature -LiteralPath $vc
if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|, )O=Microsoft Corporation(,|$)') {
    throw 'Invalid Microsoft Visual C++ redistributable signature'
}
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
& $Python -B (Join-Path $repo 'scripts/stage_vdd.py')
if ($LASTEXITCODE -ne 0) { throw 'Cannot stage verified virtual display installer' }
Copy-Item -LiteralPath $pythonRoot -Destination $pythonStage -Recurse
$bundledPython = Join-Path $pythonStage 'python.exe'
& $bundledPython -I -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-compile -r (Join-Path $engine 'requirements.txt') comtypes
if ($LASTEXITCODE -ne 0) { throw 'Cannot install bundled Python dependencies' }
