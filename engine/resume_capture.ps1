param(
    [Parameter(Mandatory = $true)][long]$WindowHandle,
    [Parameter(Mandatory = $true)][string]$OutputDir,
    [string]$PythonPath = "",
    [string]$SafetyPythonPath = "",
    [double]$ScrollRatio = 0.75,
    [int]$MaxPages = 20,
    [string]$Run,
    [string]$LedgerDb,
    [int]$Generation = 0,
    [switch]$KeepPages
)

$OutputEncoding=[Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding=$OutputEncoding
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
. (Join-Path $PSScriptRoot 'boss-browser-binding.ps1')
. (Join-Path $PSScriptRoot 'native-json.ps1')
. (Join-Path $PSScriptRoot 'resume-single-page.ps1')
. (Join-Path $PSScriptRoot 'capture-visibility.ps1')

Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class ResumeCaptureDpi {
    [StructLayout(LayoutKind.Sequential)]
    public struct WindowRect {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }
    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")]
    public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")]
    public static extern bool GetWindowRect(IntPtr handle, out WindowRect rect);
    [DllImport("user32.dll")]
    public static extern bool PrintWindow(IntPtr handle, IntPtr deviceContext, uint flags);
}
"@

[void][ResumeCaptureDpi]::SetProcessDpiAwarenessContext([IntPtr](-4))
[void][ResumeCaptureDpi]::SetThreadDpiAwarenessContext([IntPtr](-4))

if ([string]::IsNullOrWhiteSpace($PythonPath)) {
    $bundledPython = Join-Path $PSScriptRoot "..\runtime\win-x64\python\python.exe"
    $PythonPath = if (Test-Path -LiteralPath $bundledPython) {
        [System.IO.Path]::GetFullPath($bundledPython)
    }
    else {
        "python"
    }
}
if ([string]::IsNullOrWhiteSpace($SafetyPythonPath)) {
    $SafetyPythonPath = $PythonPath
}
$OutputDir = [System.IO.Path]::GetFullPath($OutputDir)
$screen = [System.Windows.Forms.SystemInformation]::VirtualScreen
$pipeline = Join-Path $PSScriptRoot "resume_image_pipeline.py"


function Invoke-CaptureGuard([scriptblock]$Action) {
    if (-not $Run) { & $Action; return }
    $bytes=[Text.Encoding]::UTF8.GetBytes([IO.Path]::GetFullPath($LedgerDb).ToLowerInvariant())
    $sha=[Security.Cryptography.SHA256]::Create()
    try {$hash=([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-','').ToLowerInvariant().Substring(0,24)}finally{$sha.Dispose()}
    $mutex=[Threading.Mutex]::new($false,('Local\CodexBossHosting_'+$hash))
    $held=$false
    try {
        $held=$mutex.WaitOne(5000)
        if(-not $held){throw 'capture_action_lock_timeout'}
        $check=Invoke-NativeJson $SafetyPythonPath @((Join-Path $PSScriptRoot 'run_safety.py'),'--db',$LedgerDb,'check','--run',$Run,'--generation',[string]$Generation) 10000
        if(($check|ConvertFrom-Json).state -ne 'ready'){throw 'capture_run_stopped'}
        & $Action
    } finally {if($held){$mutex.ReleaseMutex()};$mutex.Dispose()}
}

$script:CaptureResumeDocument = $null
$script:StaticResumeSignature = $null
function Find-ResumeDocument {
    $root = (Get-BossBrowserRoot $WindowHandle)
    $null = Dismiss-BossLoginNotice -Handle $WindowHandle
    if ($null -eq $root) {
        return $null
    }
    $documentCondition = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Document
    )
    $documents = (Get-BossDocuments $root)
    $visibleResumes = New-Object System.Collections.Generic.List[object]
    for ($index = 0; $index -lt $documents.Count; $index++) {
        $document = $documents[$index]
        $valuePattern = $null
        if (
            $document.TryGetCurrentPattern(
                [System.Windows.Automation.ValuePattern]::Pattern,
                [ref]$valuePattern
            ) -and
            $valuePattern.Current.Value -like "https://www.zhipin.com/web/frame/c-resume/*" -and
            -not $document.Current.IsOffscreen
        ) {
            $visibleResumes.Add($document)
        }
    }
    if ($visibleResumes.Count -gt 1) { throw "resume_document_ambiguous" }
    if ($visibleResumes.Count -eq 1) {
        if ($null -ne $script:CaptureResumeDocument -and
            (($script:CaptureResumeDocument.GetRuntimeId() -join ',') -ne ($visibleResumes[0].GetRuntimeId() -join ','))) {
            throw "resume_document_changed_during_capture"
        }
        $script:CaptureResumeDocument = $visibleResumes[0]
        return $script:CaptureResumeDocument
    }
    # Chromium can omit a live nested iframe from FindAll. Revalidate the SAME
    # cached element and its bounded raw ancestry; never retry scrolling/reload.
    if ($null -ne $script:CaptureResumeDocument) {
        try {
            $cached=$script:CaptureResumeDocument; $value=$null
            if ($cached.Current.IsOffscreen -or
                -not $cached.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$value) -or
                $value.Current.Value -notlike 'https://www.zhipin.com/web/frame/c-resume/*') { return $null }
            $ancestor=$cached; $rootKey=($root.GetRuntimeId() -join ',')
            for($depth=0; $ancestor -and $depth -lt 35; $depth++) {
                if(($ancestor.GetRuntimeId() -join ',') -eq $rootKey) { return $cached }
                $ancestor=[System.Windows.Automation.TreeWalker]::RawViewWalker.GetParent($ancestor)
            }
        } catch [System.Windows.Automation.ElementNotAvailableException] { return $null }
    }
    return $null
}

function Get-ResumeScrollContext {
    $resume = Find-ResumeDocument
    if ($null -eq $resume) {
        return [ordered]@{
            present = $false
            reason = "c_resume_document_missing"
        }
    }
    $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
    $candidates = New-Object System.Collections.Generic.List[object]
    $seen = New-Object 'System.Collections.Generic.HashSet[string]'

    function Add-ResumeCandidate($Element, [string]$Locator) {
        if ($null -eq $Element) { return }
        try {
            $runtimeKey = (@($Element.GetRuntimeId()) -join ",")
            if ([string]::IsNullOrWhiteSpace($runtimeKey) -or -not $seen.Add($runtimeKey)) { return }
            $scrollPattern = $null
            if (
                $Element.TryGetCurrentPattern(
                    [System.Windows.Automation.ScrollPattern]::Pattern,
                    [ref]$scrollPattern
                ) -and
                $scrollPattern.Current.VerticallyScrollable
            ) {
                $priority = if ($Element.Current.ClassName -eq "resume-detail-wrap") { 0 }
                    elseif ($Element.Current.AutomationId -eq "resume") { 1 }
                    elseif ($Element -eq $resume) { 2 }
                    else { 3 }
                $candidates.Add([pscustomobject]@{
                    element = $Element
                    pattern = $scrollPattern
                    locator = $Locator
                    priority = $priority
                    runtimeKey = $runtimeKey
                })
            }
        } catch { }
    }

    # The resume surface may be exposed as a nested c-resume document containing
    # div#resume (AutomationId=resume), while older views expose its scroll owner
    # as an ancestor named resume-detail-wrap. Probe both directions without
    # focusing the page or scanning the recommendation document.
    $current = $resume
    for ($depth = 0; $depth -lt 8 -and $null -ne $current; $depth++) {
        if (
            $current.Current.ClassName -eq "resume-detail-wrap" -or
            $current.Current.AutomationId -eq "resume" -or
            $current -eq $resume
        ) { Add-ResumeCandidate $current "ancestor:$depth" }
        $current = $walker.GetParent($current)
    }

    foreach ($property in @(
        [pscustomobject]@{ name = "ClassName"; value = "resume-detail-wrap" },
        [pscustomobject]@{ name = "AutomationId"; value = "resume" }
    )) {
        $propertyInfo = if ($property.name -eq "ClassName") {
            [System.Windows.Automation.AutomationElement]::ClassNameProperty
        } else {
            [System.Windows.Automation.AutomationElement]::AutomationIdProperty
        }
        $condition = New-Object System.Windows.Automation.PropertyCondition($propertyInfo, $property.value)
        $matches = $resume.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
        for ($index = 0; $index -lt $matches.Count; $index++) {
            Add-ResumeCandidate $matches.Item($index) "descendant:$($property.name)=$($property.value)"
            $current = $walker.GetParent($matches.Item($index))
            for ($depth = 0; $depth -lt 8 -and $null -ne $current -and $current -ne $resume; $depth++) {
                if ($current.Current.ClassName -eq "resume-detail-wrap") {
                    Add-ResumeCandidate $current "resume-owner-of:$($property.name)"
                }
                $current = $walker.GetParent($current)
            }
        }
    }

    if ($candidates.Count -gt 0) {
        $bestPriority = ($candidates | Measure-Object -Property priority -Minimum).Minimum
        $best = @($candidates | Where-Object { $_.priority -eq $bestPriority })
        if ($best.Count -eq 1) {
            return [ordered]@{
                present = $true
                resume = $resume
                wrapper = $best[0].element
                pattern = $best[0].pattern
                locator = $best[0].locator
                scrollable = $true
            }
        }
        return [ordered]@{
            present = $false
            reason = "resume_scroll_target_ambiguous"
            candidates = $best.Count
        }
    }
    # A short resume may expose no ScrollPattern at all. Verify the entire
    # bounded resume viewport instead of treating that as a capture failure.
    $scrollNodes=@($resume)+@($resume.FindAll([System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::IsScrollPatternAvailableProperty,$true)))
    foreach($node in $scrollNodes){
        $pattern=$null
        if($node.TryGetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern,[ref]$pattern) -and
           ($pattern.Current.VerticallyScrollable -or $pattern.Current.HorizontallyScrollable)) {
            return @{present=$false;reason='resume_unresolved_scrollable_content'}
        }
    }
    $rect=$resume.Current.BoundingRectangle
    $hostRect=(Get-BossBrowserRoot $WindowHandle).Current.BoundingRectangle
    $viewport=@{left=[math]::Max($screen.Left,$hostRect.Left);top=[math]::Max($screen.Top,$hostRect.Top)}
    $viewport.width=[math]::Min($screen.Right,$hostRect.Right)-$viewport.left
    $viewport.height=[math]::Min($screen.Bottom,$hostRect.Bottom)-$viewport.top
    $condition=[System.Windows.Automation.OrCondition]::new(
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Text),
        [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Image))
    $nodes=@($resume.FindAll([System.Windows.Automation.TreeScope]::Descendants,$condition)|ForEach-Object {
        $r=$_.Current.BoundingRectangle
        @{name=$_.Current.Name;offscreen=$_.Current.IsOffscreen;left=$r.Left;top=$r.Top;width=$r.Width;height=$r.Height}
    })
    $observation=@{scrollable=$false;document=@{left=$rect.Left;top=$rect.Top;width=$rect.Width;height=$rect.Height};viewport=$viewport;nodes=$nodes}
    $checked=Test-ResumeSinglePage $observation
    if (!$checked.complete) { return @{present=$false;reason=$checked.reason} }
    $signature=$observation|ConvertTo-Json -Depth 6 -Compress
    if ($script:StaticResumeSignature -and $script:StaticResumeSignature -ne $signature) { throw 'resume_content_changed_during_capture' }
    $script:StaticResumeSignature=$signature
    return @{present=$true;resume=$resume;wrapper=$resume;pattern=$null;scrollable=$false;locator=$checked.reason}
}

function Set-ResumeScrollPercent([double]$Percent) {
    $context = Get-ResumeScrollContext
    if (-not $context.present) {
        throw $context.reason
    }
    if (!$context.scrollable) { return $context }
    Invoke-CaptureGuard {
        Assert-BossBrowserTarget $context.wrapper $WindowHandle
        Assert-ResumeScrollReady $SafetyPythonPath
        $context.pattern.SetScrollPercent([System.Windows.Automation.ScrollPattern]::NoScroll,$Percent)
    }
    Start-Sleep -Milliseconds 650
    $after = Get-ResumeScrollContext
    if (-not $after.present) {
        throw $after.reason
    }
    return $after
}

function Get-CaptureGeometry($Context) {
    $documentRect = $Context.resume.Current.BoundingRectangle
    $wrapperRect = $Context.wrapper.Current.BoundingRectangle
    $hostRect = New-Object ResumeCaptureDpi+WindowRect
    [void][ResumeCaptureDpi]::GetWindowRect([IntPtr]$WindowHandle, [ref]$hostRect)
    $left = [int][math]::Round($wrapperRect.Left)
    $top = [int][math]::Round($wrapperRect.Top)
    $width = [int][math]::Min(
        [math]::Round($documentRect.Width),
        [math]::Round($wrapperRect.Width)
    )
    $visibleBottom = [int][math]::Min(
        [int]$screen.Bottom,
        [int][math]::Min(
            [math]::Round($wrapperRect.Bottom),
            $hostRect.Bottom
        )
    )
    $height = [int][math]::Min(
        [int][math]::Round($wrapperRect.Height),
        $visibleBottom - $top
    )
    return [ordered]@{
        left = $left
        top = $top
        width = $width
        height = $height
    }
}

function Save-WindowScreenshot([string]$Path, $Geometry) {
    $hostRect = New-Object ResumeCaptureDpi+WindowRect
    if (![ResumeCaptureDpi]::GetWindowRect([IntPtr]$WindowHandle, [ref]$hostRect)) {
        throw 'capture_window_rect_unavailable'
    }
    $hostWidth = $hostRect.Right - $hostRect.Left
    $hostHeight = $hostRect.Bottom - $hostRect.Top
    $full = New-Object System.Drawing.Bitmap($hostWidth, $hostHeight)
    $graphics = [System.Drawing.Graphics]::FromImage($full)
    try {
        $deviceContext = $graphics.GetHdc()
        try {
            if (![ResumeCaptureDpi]::PrintWindow([IntPtr]$WindowHandle, $deviceContext, 2)) {
                throw 'capture_window_print_failed'
            }
        }
        finally {
            $graphics.ReleaseHdc($deviceContext)
        }
        $source = [System.Drawing.Rectangle]::new(
            [int]($Geometry.left - $hostRect.Left),
            [int]($Geometry.top - $hostRect.Top),
            [int]$Geometry.width,
            [int]$Geometry.height
        )
        $cropped = New-Object System.Drawing.Bitmap($source.Width, $source.Height)
        $croppedGraphics = [System.Drawing.Graphics]::FromImage($cropped)
        try {
            $croppedGraphics.DrawImage(
                $full,
                [System.Drawing.Rectangle]::new(0, 0, $source.Width, $source.Height),
                $source,
                [System.Drawing.GraphicsUnit]::Pixel
            )
            $cropped.Save($Path, [System.Drawing.Imaging.ImageFormat]::Png)
        }
        finally {
            $croppedGraphics.Dispose()
            $cropped.Dispose()
        }
    }
    finally {
        $graphics.Dispose()
        $full.Dispose()
    }
}

function Save-Screenshot([string]$Path, $Geometry) {
    Invoke-CaptureGuard {
        $context=Get-ResumeScrollContext
        if(!$context.present){throw $context.reason}
        $current=Get-CaptureGeometry $context
        foreach($key in @('left','top','width','height')){
            if($current[$key] -ne $Geometry[$key]){throw 'resume_capture_geometry_changed'}
        }
        Save-WindowScreenshot $Path $Geometry
        $after=Get-CaptureGeometry (Get-ResumeScrollContext)
        foreach($key in @('left','top','width','height')){
            if($after[$key] -ne $Geometry[$key]){throw 'resume_capture_geometry_changed'}
        }
    }
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$startedAt = Get-Date
$top = Set-ResumeScrollPercent 0
if ($top.scrollable -and [double]$top.pattern.Current.VerticalScrollPercent -gt 0.2) {
    throw "resume_not_at_top"
}
$viewSizePercent = if ($top.scrollable) {[double]$top.pattern.Current.VerticalViewSize} else {100.0}
if ($viewSizePercent -le 0 -or ($top.scrollable -and $viewSizePercent -ge 100)) {
    throw "unexpected_resume_view_size"
}

$geometry = Get-CaptureGeometry $top
$contentHeight = [double]$geometry.height / ($viewSizePercent / 100.0)
$scrollRange = [math]::Max(1.0, $contentHeight - $geometry.height)
$targetShift = $geometry.height * $ScrollRatio
$stepPercent = ($targetShift / $scrollRange) * 100.0
$pagePaths = New-Object System.Collections.Generic.List[string]
$offsets = New-Object System.Collections.Generic.List[int]
$currentPercent = 0.0
$bottomConfirmed = $false

for ($page = 1; $page -le $MaxPages; $page++) {
    $context = Get-ResumeScrollContext
    if (-not $context.present) {
        throw $context.reason
    }
    if ($context.scrollable -ne $top.scrollable) {throw 'resume_content_changed_during_capture'}
    $currentPercent = if ($context.scrollable) {[double]$context.pattern.Current.VerticalScrollPercent} else {0.0}
    $offset = [int][math]::Round($scrollRange * ($currentPercent / 100.0))
    $path = Join-Path $OutputDir ("resume-page-{0:D2}.png" -f $page)
    Save-Screenshot $path $geometry
    $pagePaths.Add($path)
    $offsets.Add($offset)
    if (!$context.scrollable -or $currentPercent -ge 99.9) {
        $bottomConfirmed = $true
        break
    }
    $next = [double][math]::Min(100.0, $currentPercent + $stepPercent)
    if ($next -le $currentPercent + 0.01) {
        break
    }
    $nextContext = Set-ResumeScrollPercent $next
    if (
        [double]$nextContext.pattern.Current.VerticalScrollPercent -le $currentPercent + 0.01 -and
        [double]$nextContext.pattern.Current.VerticalScrollPercent -lt 99.9
    ) {
        break
    }
}

if (-not $bottomConfirmed) {
    throw "resume_bottom_not_confirmed"
}

$longPath = Join-Path $OutputDir "resume-long.png"
$offsetText = ($offsets | ForEach-Object { [string]$_ }) -join ","
if ($Run) {
 $stitchJson = Invoke-NativeJson $PythonPath (@((Join-Path $PSScriptRoot 'managed_helper.py'),'--db',$LedgerDb,'--run',$Run,'--generation',[string]$Generation,'--',$PythonPath,$pipeline,'stitch','--pages')+@($pagePaths)+@('--offsets',$offsetText,'--output',$longPath))
} else {
    $stitchJson = Invoke-NativeJson $PythonPath (@($pipeline,'stitch','--pages')+@($pagePaths)+@('--offsets',$offsetText,'--output',$longPath))
}
$stitch = $stitchJson | ConvertFrom-Json
$pageFilesRemoved = $false
if (-not $KeepPages) {
    foreach ($pagePath in $pagePaths) {
        if (Test-Path -LiteralPath $pagePath) {
            Remove-Item -LiteralPath $pagePath -Force
        }
    }
    $pageFilesRemoved = $true
}
$completedAt = Get-Date
$result = [ordered]@{
    state = "captured"
    startedAt = $startedAt.ToString("o")
    completedAt = $completedAt.ToString("o")
    pageCount = $pagePaths.Count
    pages = @($pagePaths)
    offsets = @($offsets)
    longImage = $stitch.image
    width = $stitch.width
    height = $stitch.height
    viewSizePercent = [math]::Round($viewSizePercent, 4)
    scrollStepPercent = [math]::Round($stepPercent, 4)
    bottomConfirmed = $bottomConfirmed
    captureMode = $(if ($top.scrollable) {'scrolling'} else {'single_page'})
    completenessEvidence = $(if ($top.scrollable) {'scrolled_to_bottom'} else {'single_page_pending_ocr_bottom_marker'})
    pageFilesRemoved = $pageFilesRemoved
}
$resultJson = $result | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText(
    (Join-Path $OutputDir "resume-capture.json"),
    $resultJson + "`n",
    (New-Object System.Text.UTF8Encoding($false))
)
$resultJson
