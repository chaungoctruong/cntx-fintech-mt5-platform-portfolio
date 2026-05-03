param(
    [string]$Broker = "DBGMarkets",
    [string]$SourceTemplate = "C:\hatang\ops\mt5_product_package\releases\mt5-runtime-template-dbgmarkets-v20260502_083527\template",
    [string]$TargetRoot = "C:\hatang\engineer\bridge_templates",
    [string]$TemplateName = "",
    [string]$BridgeSlotId = "template_bridge",
    [string]$AllowedSymbols = "XAUUSD",
    [double]$MaxLot = 0.01,
    [int]$CompileTimeoutSec = 90,
    [switch]$SkipCompile
)

# TRACK STATUS: LOCKED_FALLBACK
#
# This script is allowed only to clone a sanitized template, deploy/compile the
# Bridge Adapter, create bridge folders, and emit a report. It must not attach
# the EA, click MT5 UI, START/STOP live users, place real orders, modify Linux
# backend, or promote Bridge to production. The primary runtime path remains the
# Python worker. Promotion requires explicit user approval and all Bridge gates.

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Convert-ToSafeFilePart {
    param([string]$Value)
    $safe = ([string]$Value).Trim()
    if ([string]::IsNullOrWhiteSpace($safe)) {
        return "unknown"
    }
    return ($safe -replace '[^A-Za-z0-9_.-]', '_')
}

function Add-Gate {
    param(
        [Parameter(Mandatory = $true)][string]$Gate,
        [Parameter(Mandatory = $true)][string]$Result,
        [Parameter(Mandatory = $true)][string]$Evidence,
        [Parameter(Mandatory = $true)][string]$Risk
    )
    $script:Gates.Add([ordered]@{
        gate = $Gate
        result = $Result
        evidence = $Evidence
        risk = $Risk
    }) | Out-Null
}

function Test-DirtyCredentialPattern {
    param([Parameter(Mandatory = $true)][string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -in @("common.ini", "terminal.ini", "config.ini")
    })
    foreach ($file in $files) {
        try {
            $text = Get-Content -LiteralPath $file.FullName -Raw -ErrorAction Stop
            if (
                $text -match "(?im)^\s*Login\s*=\s*[1-9][0-9]*\s*$" -and
                $text -match "(?im)^\s*Server\s*=\s*\S+" -and
                $text -match "(?im)^\s*Password\s*=\s*$" -and
                $text -match "(?im)^\s*AutoConnect\s*=\s*1\s*$"
            ) {
                return $true
            }
        }
        catch {
            continue
        }
    }
    return $false
}

function Test-SecretMarkers {
    param([Parameter(Mandatory = $true)][string]$Root)
    $patterns = "MT5_DEMO_PASSWORD|api[_-]?key\s*[:=]|token\s*[:=]|secret\s*[:=]|password\s*[:=]"
    $extensions = @(".ini", ".json", ".md", ".txt", ".log", ".mq5", ".set", ".cfg")
    $hits = 0
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
        $extensions -contains $_.Extension.ToLowerInvariant()
    })
    foreach ($file in $files) {
        try {
            $hit = Select-String -LiteralPath $file.FullName -Pattern $patterns -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($hit) {
                $hits += 1
            }
        }
        catch {
            continue
        }
    }
    return $hits
}

function Write-Outputs {
    param([int]$ExitCode)

    $final = [ordered]@{
        BRIDGE_TEMPLATE_CREATED = $script:FinalCreated
        BRIDGE_SOURCE_DURABLE = $script:FinalDurable
        BRIDGE_COMPILED = $script:FinalCompiled
        BRIDGE_ATTACHED_RUNNING = "MANUAL_REQUIRED"
        NEEDS_BRIDGE_ENABLED_PROFILE = "YES"
        REAL_ORDER_PLACED = "NO"
        PYTHON_MT5_IPC_USED = "NO"
        SAFE_TO_CLONE_FOR_HEARTBEAT_TEST = $script:FinalSafeClone
        SAFE_TO_GO_LIVE = "NO"
        BLOCKER = $script:Blocker
    }

    $payload = [ordered]@{
        generated_at = (Get-Date).ToString("o")
        broker = $Broker
        source_template = $script:ResolvedSource
        target_template = $script:TargetTemplate
        report_path = $script:ReportPath
        json_path = $script:JsonPath
        gates = $script:Gates
        final = $final
    }
    $payload | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $script:JsonPath -Encoding UTF8

    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add("# Bridge-Enabled Template Build Report") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("Timestamp: $(Get-Date -Format o)") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("Scope: clone sanitized template, deploy/compile Bridge Adapter, no terminal attach, no real order, no Python MT5 IPC.") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add(('Broker: `{0}`' -f $Broker)) | Out-Null
    $lines.Add(('Source template: `{0}`' -f $script:ResolvedSource)) | Out-Null
    $lines.Add(('Target template: `{0}`' -f $script:TargetTemplate)) | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("| Gate | Result | Evidence | Risk |") | Out-Null
    $lines.Add("|---|---|---|---|") | Out-Null
    foreach ($gate in $script:Gates) {
        $evidence = ([string]$gate.evidence).Replace("|", "/")
        $lines.Add("| $($gate.gate) | $($gate.result) | $evidence | $($gate.risk) |") | Out-Null
    }
    $lines.Add("") | Out-Null
    $lines.Add("## Manual Attach/Profile Step") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add('Open the target terminal, attach `SpiderBridgeAdapter` to one demo chart, save the MT5 profile/template, then rerun `go_live_preflight.ps1` against a fresh clone. No UI automation was used by this builder.') | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("Recommended EA inputs:") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add('```text') | Out-Null
    $lines.Add(("InpSlotId={0}" -f $BridgeSlotId)) | Out-Null
    $lines.Add("InpBridgeRoot=bridge") | Out-Null
    $lines.Add(("InpAllowedSymbols={0}" -f $AllowedSymbols)) | Out-Null
    $lines.Add(("InpMaxLot={0}" -f $MaxLot)) | Out-Null
    $lines.Add("InpTimerSec=1") | Out-Null
    $lines.Add('```') | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("## Final Verdict") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add('```text') | Out-Null
    foreach ($key in $final.Keys) {
        $lines.Add(("{0} = {1}" -f $key, $final.Item($key))) | Out-Null
    }
    $lines.Add('```') | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add(('JSON result: `{0}`' -f $script:JsonPath)) | Out-Null
    $lines | Set-Content -LiteralPath $script:ReportPath -Encoding UTF8

    Write-Output "REPORT=$($script:ReportPath)"
    Write-Output "JSON=$($script:JsonPath)"
    Write-Output ("BRIDGE_TEMPLATE_CREATED={0}" -f $script:FinalCreated)
    Write-Output ("BRIDGE_COMPILED={0}" -f $script:FinalCompiled)
    Write-Output ("BLOCKER={0}" -f $script:Blocker)
    exit $ExitCode
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
Set-Location -LiteralPath $repoRoot
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$safeBroker = Convert-ToSafeFilePart $Broker
if ([string]::IsNullOrWhiteSpace($TemplateName)) {
    $TemplateName = ("{0}_bridge_enabled_v{1}" -f $safeBroker.ToLowerInvariant(), $timestamp)
}

$resolvedSource = (Resolve-Path -LiteralPath $SourceTemplate -ErrorAction Stop).Path
$resolvedTargetRoot = $TargetRoot
if (-not (Test-Path -LiteralPath $resolvedTargetRoot)) {
    New-Item -ItemType Directory -Force -Path $resolvedTargetRoot | Out-Null
}
$resolvedTargetRoot = (Resolve-Path -LiteralPath $resolvedTargetRoot).Path
$targetTemplate = Join-Path $resolvedTargetRoot $TemplateName

foreach ($path in @($resolvedSource, $resolvedTargetRoot, $targetTemplate)) {
    if (-not $path.ToLowerInvariant().StartsWith($repoRoot.ToLowerInvariant() + "\")) {
        throw "path_outside_c_hatang:$path"
    }
}
if (Test-Path -LiteralPath $targetTemplate) {
    throw "target_template_already_exists:$targetTemplate"
}

$reportsRoot = Join-Path $repoRoot "ops\bridge_reports"
New-Item -ItemType Directory -Force -Path $reportsRoot | Out-Null
$script:ResolvedSource = $resolvedSource
$script:TargetTemplate = $targetTemplate
$script:ReportPath = Join-Path $reportsRoot ("BRIDGE_TEMPLATE_BUILD_{0}_{1}.md" -f (Convert-ToSafeFilePart $TemplateName), $timestamp)
$script:JsonPath = Join-Path $reportsRoot ("BRIDGE_TEMPLATE_BUILD_{0}_{1}.json" -f (Convert-ToSafeFilePart $TemplateName), $timestamp)
$script:Gates = New-Object System.Collections.Generic.List[object]
$script:FinalCreated = "NO"
$script:FinalDurable = "NO"
$script:FinalCompiled = "NO"
$script:FinalSafeClone = "NO"
$script:Blocker = ""

try {
    if (-not (Test-Path -LiteralPath (Join-Path $resolvedSource "terminal64.exe"))) {
        Add-Gate -Gate "Source terminal" -Result "FAIL" -Evidence "terminal64.exe missing" -Risk "High"
        $script:Blocker = "source_terminal_missing"
        Write-Outputs -ExitCode 2
    }
    if (-not (Test-Path -LiteralPath (Join-Path $resolvedSource "MetaEditor64.exe"))) {
        Add-Gate -Gate "Source MetaEditor" -Result "FAIL" -Evidence "MetaEditor64.exe missing" -Risk "High"
        $script:Blocker = "source_metaeditor_missing"
        Write-Outputs -ExitCode 2
    }
    if (Test-Path -LiteralPath (Join-Path $resolvedSource "Config\accounts.dat")) {
        Add-Gate -Gate "Source account state" -Result "FAIL" -Evidence "Config/accounts.dat exists" -Risk "High"
        $script:Blocker = "source_accounts_dat_present"
        Write-Outputs -ExitCode 2
    }
    if (Test-Path -LiteralPath (Join-Path $resolvedSource "VERIFY_WORKER_MANIFEST.json")) {
        Add-Gate -Gate "Source verify-worker marker" -Result "FAIL" -Evidence "VERIFY_WORKER_MANIFEST.json exists" -Risk "High"
        $script:Blocker = "source_verify_worker_marker_present"
        Write-Outputs -ExitCode 2
    }
    if (Test-DirtyCredentialPattern -Root $resolvedSource) {
        Add-Gate -Gate "Source dirty credential pattern" -Result "FAIL" -Evidence "dirty credential pattern found" -Risk "High"
        $script:Blocker = "source_dirty_credential_pattern"
        Write-Outputs -ExitCode 2
    }
    Add-Gate -Gate "Source template health" -Result "PASS" -Evidence "terminal/metaeditor present; no accounts.dat, verify marker, dirty credential pattern" -Risk "Low"

    Copy-Item -LiteralPath $resolvedSource -Destination $targetTemplate -Recurse -ErrorAction Stop
    $script:FinalCreated = "YES"
    Add-Gate -Gate "Template clone" -Result "PASS" -Evidence "created $targetTemplate" -Risk "Low"

    $bridgeRoot = Join-Path $targetTemplate "MQL5\Files\bridge"
    foreach ($folder in @("inbox", "outbox", "heartbeat", "processed", "failed")) {
        New-Item -ItemType Directory -Force -Path (Join-Path $bridgeRoot $folder) | Out-Null
    }
    Add-Gate -Gate "Bridge folders" -Result "PASS" -Evidence "inbox/outbox/heartbeat/processed/failed created" -Risk "Low"

    $masterSource = Join-Path $repoRoot "mt5_bridge\MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.mq5"
    if (-not (Test-Path -LiteralPath $masterSource)) {
        Add-Gate -Gate "Bridge master source" -Result "FAIL" -Evidence "master source missing" -Risk "High"
        $script:Blocker = "bridge_master_source_missing"
        Write-Outputs -ExitCode 2
    }
    $targetSource = Join-Path $targetTemplate "MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.mq5"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $targetSource) | Out-Null
    Copy-Item -LiteralPath $masterSource -Destination $targetSource -Force -ErrorAction Stop
    $masterHash = (Get-FileHash -LiteralPath $masterSource -Algorithm SHA256).Hash
    $durable = $true
    foreach ($delay in @(0, 10, 30)) {
        if ($delay -gt 0) {
            Start-Sleep -Seconds $delay
        }
        if (-not (Test-Path -LiteralPath $targetSource)) {
            $durable = $false
            break
        }
        $targetHash = (Get-FileHash -LiteralPath $targetSource -Algorithm SHA256).Hash
        if ($targetHash -ne $masterHash) {
            $durable = $false
            break
        }
    }
    if (-not $durable) {
        Add-Gate -Gate "Bridge source durability" -Result "FAIL" -Evidence "source missing or hash mismatch during durability wait" -Risk "High"
        $script:Blocker = "bridge_source_non_durable"
        Write-Outputs -ExitCode 2
    }
    $script:FinalDurable = "YES"
    Add-Gate -Gate "Bridge source durability" -Result "PASS" -Evidence "source existed and hash matched after durability wait" -Risk "Low"

    $targetEx5 = $targetSource -replace "\.mq5$", ".ex5"
    if (-not $SkipCompile) {
        $compileLog = Join-Path $reportsRoot ("{0}_compile.log" -f (Convert-ToSafeFilePart $TemplateName))
        $metaEditor = Join-Path $targetTemplate "MetaEditor64.exe"
        $proc = Start-Process -FilePath $metaEditor -ArgumentList @("/compile:$targetSource", "/log:$compileLog") -WorkingDirectory $targetTemplate -WindowStyle Hidden -PassThru
        $exited = $proc.WaitForExit([Math]::Max(1, $CompileTimeoutSec) * 1000)
        if (-not $exited) {
            try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch {}
            Add-Gate -Gate "Bridge compile" -Result "FAIL" -Evidence "MetaEditor timeout; own compiler process stopped" -Risk "Medium"
            $script:Blocker = "bridge_compile_timeout"
            Write-Outputs -ExitCode 2
        }
        $compileText = ""
        if (Test-Path -LiteralPath $compileLog) {
            $compileText = Get-Content -LiteralPath $compileLog -Raw
        }
        if (-not (Test-Path -LiteralPath $targetEx5) -or $compileText -notmatch "Result:\s+0 errors") {
            Add-Gate -Gate "Bridge compile" -Result "FAIL" -Evidence "ex5 missing or compile log did not show 0 errors" -Risk "High"
            $script:Blocker = "bridge_compile_failed"
            Write-Outputs -ExitCode 2
        }
        $script:FinalCompiled = "YES"
        Add-Gate -Gate "Bridge compile" -Result "PASS" -Evidence "SpiderBridgeAdapter.ex5 exists; compile log has 0 errors" -Risk "Low"
    }
    else {
        if (Test-Path -LiteralPath $targetEx5) {
            $script:FinalCompiled = "YES_EXISTING"
            Add-Gate -Gate "Bridge compile" -Result "PASS_EXISTING" -Evidence "SkipCompile set and ex5 already exists" -Risk "Medium"
        }
        else {
            $script:FinalCompiled = "SKIPPED"
            Add-Gate -Gate "Bridge compile" -Result "SKIPPED" -Evidence "SkipCompile set and no ex5 created" -Risk "High"
            $script:Blocker = "bridge_compile_skipped"
            Write-Outputs -ExitCode 2
        }
    }

    $secretHits = Test-SecretMarkers -Root $targetTemplate
    if ($secretHits -gt 0) {
        Add-Gate -Gate "Secret marker scan" -Result "FAIL" -Evidence "sensitive marker hit count=$secretHits; values not printed" -Risk "Critical"
        $script:Blocker = "secret_marker_scan_failed"
        Write-Outputs -ExitCode 2
    }
    Add-Gate -Gate "Secret marker scan" -Result "PASS" -Evidence "no sensitive assignment markers in text artifacts" -Risk "Low"

    $script:FinalSafeClone = "YES_FOR_MANUAL_ATTACH_PROFILE_STEP"
    $script:Blocker = "manual_attach_profile_required"
    Add-Gate -Gate "Bridge auto-start profile" -Result "MANUAL_REQUIRED" -Evidence "builder does not attach EA or click UI; create/save MT5 profile manually" -Risk "Medium"
    Write-Outputs -ExitCode 2
}
catch {
    if ($script:Gates.Count -eq 0) {
        Add-Gate -Gate "Unhandled builder error" -Result "FAIL" -Evidence $_.Exception.Message -Risk "High"
    }
    $script:Blocker = "unhandled_error:$($_.Exception.Message)"
    Write-Outputs -ExitCode 1
}
