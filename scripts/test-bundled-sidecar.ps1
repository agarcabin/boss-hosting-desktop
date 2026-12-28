param(
    [Parameter(Mandatory)] [string] $Bundle,
    [Parameter(Mandatory)] [string] $State,
    [Parameter(Mandatory)] [string] $Version,
    [Parameter(Mandatory)] [string] $Channel
)

$ErrorActionPreference = 'Stop'
$bundleRoot = (Resolve-Path -LiteralPath $Bundle).ProviderPath
$stateRoot = (Resolve-Path -LiteralPath $State).ProviderPath
$hostPath = Join-Path $bundleRoot 'boss-hosting-desktop.exe'
# Use the same preflight as a shortcut launch, ending before Tauri or the sidecar starts.
$hostCheck = Start-Process -FilePath $hostPath -ArgumentList '--verify-installed-pair' -WorkingDirectory $stateRoot -PassThru -WindowStyle Hidden
try {
    if (-not $hostCheck.WaitForExit(30000)) {
        $hostCheck.Kill()
        throw 'The packaged host timed out verifying its engine'
    }
    if ($hostCheck.ExitCode -ne 0) { throw 'The packaged host rejected its engine' }
} finally {
    $hostCheck.Dispose()
}
$desktop = Join-Path $stateRoot 'desktop'
$python = Join-Path $bundleRoot 'runtime/python/python.exe'
$server = Join-Path $bundleRoot 'engine/hosting_sidecar/server.py'
foreach ($file in @($python, $server)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing bundled file $file" }
}

$pipeName = "BossHostingDesktop_${PID}_$([guid]::NewGuid().ToString('N'))"
function New-BundledPythonProcess([string] $Arguments) {
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $python
    $start.Arguments = $Arguments
    $start.WorkingDirectory = $stateRoot
    $start.UseShellExecute = $false
    $start.RedirectStandardInput = $true
    $start.RedirectStandardError = $true
    $start.EnvironmentVariables.Clear()
    $start.EnvironmentVariables['SystemRoot'] = $env:SystemRoot
    $start.EnvironmentVariables['windir'] = $env:windir
    $start.EnvironmentVariables['PATH'] = "$env:SystemRoot\System32;$env:SystemRoot"
    $start.EnvironmentVariables['BOSS_HOSTING_DESKTOP_STATE_DIR'] = $stateRoot
    $start.EnvironmentVariables['BOSS_DESKTOP_DIR'] = $desktop
    $start.EnvironmentVariables['LOCALAPPDATA'] = $stateRoot
    $start.EnvironmentVariables['APPDATA'] = $stateRoot
    $start.EnvironmentVariables['USERPROFILE'] = $stateRoot
    $start.EnvironmentVariables['TEMP'] = $stateRoot
    $start.EnvironmentVariables['TMP'] = $stateRoot
    $start.EnvironmentVariables['HTTP_PROXY'] = 'http://127.0.0.1:1'
    $start.EnvironmentVariables['HTTPS_PROXY'] = 'http://127.0.0.1:1'
    $start.EnvironmentVariables['NO_PROXY'] = ''
    $utf8NoBom = [Text.UTF8Encoding]::new($false)
    if ($start.PSObject.Properties['StandardInputEncoding']) {
        $start.StandardInputEncoding = $utf8NoBom
        $process = [Diagnostics.Process]::Start($start)
    } else {
        # .NET Framework constructs the stdin writer (including its preamble)
        # during Start, using Console.InputEncoding.
        $previous = [Console]::InputEncoding
        try {
            [Console]::InputEncoding = $utf8NoBom
            $process = [Diagnostics.Process]::Start($start)
        } finally { [Console]::InputEncoding = $previous }
    }
    $process | Add-Member -NotePropertyName ErrorText -NotePropertyValue ($process.StandardError.ReadToEndAsync())
    return $process
}

function Assert-ProcessExit($Process, [string] $Label) {
    if ($Process.ExitCode -eq 0) { return }
    $reason = 'child error'
    $errors = $Process.ErrorText.GetAwaiter().GetResult()
    if ($errors -match '(?m)^ValueError: invalid_or_missing_stdin_bearer_token\s*$') { $reason = 'invalid stdin bootstrap' }
    elseif ($errors -match '(?m)^(ModuleNotFoundError|ImportError):') { $reason = 'dependency import failed' }
    throw "$Label exited with code $($Process.ExitCode) ($reason)"
}

function Wait-ForProcess($Process, [string] $Label) {
    if (-not $Process.WaitForExit(30000)) {
        $Process.Kill()
        $Process.WaitForExit()
        throw "$Label timed out"
    }
    Assert-ProcessExit $Process $Label
}

$imports = New-BundledPythonProcess '-I -B -c "import shutil; assert shutil.which(''python.exe'') is None; import comtypes, cryptography, cv2, openpyxl, PIL, pypdf, sqlite3"'
try { Wait-ForProcess $imports 'Bundled Python imports' } finally { $imports.Dispose() }

$pipe = [IO.Pipes.NamedPipeServerStream]::new(
    $pipeName, [IO.Pipes.PipeDirection]::InOut, 1,
    [IO.Pipes.PipeTransmissionMode]::Byte, [IO.Pipes.PipeOptions]::Asynchronous
)
$sidecar = $null
try {
    $connection = $pipe.WaitForConnectionAsync()
    $sidecar = New-BundledPythonProcess "-I -B `"$server`" --pipe `"\\.\pipe\$pipeName`""
    $random = [byte[]]::new(32)
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($random) } finally { $rng.Dispose() }
    $nonce = [BitConverter]::ToString($random).Replace('-', '').ToLowerInvariant()
    try {
        $sidecar.StandardInput.WriteLine($nonce)
        $sidecar.StandardInput.Close()
    } catch {
        if ($sidecar.WaitForExit(1000)) { Assert-ProcessExit $sidecar 'Bundled sidecar before pipe connection' }
        throw 'Bundled sidecar stdin bootstrap write failed'
    }
    $deadline = [Diagnostics.Stopwatch]::StartNew()
    while (-not $connection.Wait(100)) {
        if ($sidecar.HasExited) {
            Assert-ProcessExit $sidecar 'Bundled sidecar before pipe connection'
            throw 'Bundled sidecar exited with code 0 before pipe connection'
        }
        if ($deadline.ElapsedMilliseconds -ge 15000) { throw 'Bundled sidecar did not connect to the named pipe' }
    }

    $utf8 = [Text.UTF8Encoding]::new($false)
    $writer = [IO.StreamWriter]::new($pipe, $utf8, 1024, $true)
    $writer.AutoFlush = $true
    $reader = [IO.StreamReader]::new($pipe, $utf8, $false, 1024, $true)

    function Invoke-Sidecar(
        [int] $Id, [string] $Method, [hashtable] $Params,
        [int] $ExpectedErrorCode, [string] $ExpectedErrorReason
    ) {
        $writer.WriteLine((@{ jsonrpc = '2.0'; id = $Id; method = $Method; params = $Params } |
            ConvertTo-Json -Compress))
        $deadline = [Diagnostics.Stopwatch]::StartNew()
        while ($deadline.ElapsedMilliseconds -lt 15000) {
            $read = $reader.ReadLineAsync()
            if (-not $read.Wait([Math]::Max(0, 15000 - [int]$deadline.ElapsedMilliseconds)) -or $null -eq $read.Result) {
                throw "No sidecar reply for $Method"
            }
            $response = $read.Result | ConvertFrom-Json
            if ($response.id -ne $Id) { continue } # Async sidecar notification
            if ($response.jsonrpc -cne '2.0') { throw "Invalid RPC version for $Method" }
            $hasResult = $null -ne $response.PSObject.Properties['result']
            $hasError = $null -ne $response.PSObject.Properties['error']
            if ($PSBoundParameters.ContainsKey('ExpectedErrorCode')) {
                $code = $response.error.code
                if ($hasResult -or -not $hasError -or
                    ($code -isnot [int] -and $code -isnot [long]) -or $code -ne $ExpectedErrorCode -or
                    $response.error.message -cne $ExpectedErrorReason) {
                    throw "RPC $Method did not return expected error $ExpectedErrorCode ($ExpectedErrorReason)"
                }
                return
            }
            if ($hasError -or -not $hasResult) { throw "RPC $Method failed" }
            return $response.result
        }
        throw "Timed out waiting for $Method"
    }

    $hello = Invoke-Sidecar 1 'auth.hello' @{ token = $nonce; client = 'boss-hosting-desktop'; protocol = '2.0' }
    $health = Invoke-Sidecar 2 'system.health' @{}
    if (-not $hello.authenticated -or $hello.pid -ne $sidecar.Id -or
        -not $health.ok -or $health.pid -ne $sidecar.Id -or
        $health.engine.version -ne $Version -or $health.engine.channel -ne $Channel -or
        $health.engine.epoch -ne 2 -or $health.state_dir -ne $stateRoot -or $health.boss_running) {
        throw 'Bundled sidecar identity, health or state isolation check failed'
    }
    # A fresh state has no platform identity, so both reads must fail closed.
    $recordPage = @{ scope = 'all'; offset = 0; limit = 1 }
    Invoke-Sidecar 3 'run.greeting_records' $recordPage -ExpectedErrorCode -32020 -ExpectedErrorReason 'records_platform_unavailable'
    Invoke-Sidecar 4 'reply.records.list' $recordPage -ExpectedErrorCode -32020 -ExpectedErrorReason 'records_platform_unavailable'
    $hud = Invoke-Sidecar 6 'run.status' @{ include_health = $true }
    if ($null -eq $hud.health -or $hud.health.errors -ne 0 -or $hud.health.pending -ne 0 -or
        $null -ne $hud.health.average -or $null -ne $hud.health.rate) {
        throw 'Unexpected fresh HUD metrics'
    }
    $healthAfterRecords = Invoke-Sidecar 5 'system.health' @{}
    if (-not $healthAfterRecords.ok -or $healthAfterRecords.pid -ne $sidecar.Id -or
        $healthAfterRecords.state_dir -ne $stateRoot -or $healthAfterRecords.boss_running) {
        throw 'Bundled sidecar health check failed after both record RPCs'
    }
    Write-Host "Bundled Python, both record access denials, and subsequent named-pipe health passed ($Version)"
} finally {
    $pipe.Dispose()
    if ($sidecar) {
        if (-not $sidecar.WaitForExit(5000)) { $sidecar.Kill(); $sidecar.WaitForExit() }
        $sidecar.Dispose()
    }
}
