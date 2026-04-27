param(
    [string]$RepoRoot = "",
    [string]$RemoteUrl = "git@github.com:chaungoctruong/hethongwindownsmt5.git",
    [string]$Branch = "main",
    [string]$CommitMessage = "chore: sync windows mt5 runner",
    [string]$SshKeyPath = "",
    [int]$MaxDeleted = 20,
    [switch]$NoPush,
    [switch]$PushExistingCommitsOnly,
    [switch]$IncludeDeleted
)

$ErrorActionPreference = "Stop"

function Stop-Release {
    param(
        [string]$Message,
        [int]$Code = 1
    )
    Write-Error $Message
    exit $Code
}

function Resolve-RepoRoot {
    if ($RepoRoot) {
        return (Resolve-Path -LiteralPath $RepoRoot).Path
    }
    return (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
}

function Resolve-GitExe {
    param([string]$Root)

    $candidates = @()
    if ($env:GIT_EXE) {
        $candidates += $env:GIT_EXE
    }

    $workspaceRoot = (Resolve-Path -LiteralPath (Join-Path $Root "..")).Path
    $candidates += (Join-Path $workspaceRoot "tools\git\cmd\git.exe")
    $candidates += (Join-Path $workspaceRoot "tools\git\bin\git.exe")

    $pathGit = Get-Command git -ErrorAction SilentlyContinue
    if ($pathGit) {
        $candidates += $pathGit.Source
    }

    $candidates += "C:\Program Files\Git\cmd\git.exe"
    $candidates += "C:\Program Files\Git\bin\git.exe"

    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }

    Stop-Release "git.exe not found. Install Git or set GIT_EXE to git.exe path." 2
}

function Invoke-Git {
    param(
        [string]$GitExe,
        [string[]]$GitArgs
    )
    & $GitExe @GitArgs
    if ($LASTEXITCODE -ne 0) {
        Stop-Release ("git command failed: git " + ($GitArgs -join " ")) 3
    }
}

function Get-GitOutput {
    param(
        [string]$GitExe,
        [string[]]$GitArgs
    )
    $output = & $GitExe @GitArgs
    if ($LASTEXITCODE -ne 0) {
        Stop-Release ("git command failed: git " + ($GitArgs -join " ")) 3
    }
    return @($output)
}

function Normalize-RepoPath {
    param([string]$Path)
    return ($Path -replace "\\", "/").Trim()
}

function Test-ExcludedPath {
    param([string]$Path)

    $p = Normalize-RepoPath $Path
    if (-not $p) {
        return $true
    }

    $excludedPatterns = @(
        "^\.env$",
        "^\.env\.",
        "\.env$",
        "\.key$",
        "\.pem$",
        ("^" + ("sec" + "rets") + "\.json$"),
        ("(^|/)" + ("sec" + "rets") + "\.json$"),
        "^logs/",
        "^runner/logs/",
        "^runner/app/storage(/|$)",
        "^runner/app/storage/active_jobs/",
        "^runner/app/storage/runtime_snapshots/",
        "^runner/app/storage/execution_snapshots/",
        "^runner/app/storage/detach_signals/",
        "^runner/app/storage/control_plane/verifications/",
        "\.lock$",
        "\.ready$",
        "^engineer/slots/",
        "^engineer/templates/",
        "^archive/runner_logs_evidence_",
        "(^|/)__pycache__/",
        "\.pyc$",
        "^\.pytest_cache/",
        "^\.ruff_cache/",
        "(^|/)node_modules/",
        "^frontend-v2/\.next/",
        "^frontend-v2/out/"
    )

    foreach ($pattern in $excludedPatterns) {
        if ($p -match $pattern) {
            return $true
        }
    }
    return $false
}

function Test-AllowedPath {
    param([string]$Path)

    $p = Normalize-RepoPath $Path
    if (Test-ExcludedPath $p) {
        return $false
    }

    $allowedPatterns = @(
        "^\.github/",
        "^docs/",
        "^runner/",
        "^tests/",
        "^scale-vps/",
        "^AGENTS\.md$",
        "^WINDOWS_RUNNER_CLUSTER_SPEC\.md$",
        "^ARCHITECTURE_.*\.md$",
        "^PRODUCT_.*\.md$",
        "^LINUX_.*\.md$",
        "^BACKEND_.*\.md$",
        "^requirements\.txt$",
        "^\.gitignore$",
        "^[^/]+\.md$",
        "^[^/]+\.txt$",
        "^[^/]+\.ps1$",
        "^[^/]+\.py$",
        "^[^/]+\.json$",
        "^[^/]+\.yml$",
        "^[^/]+\.yaml$"
    )

    foreach ($pattern in $allowedPatterns) {
        if ($p -match $pattern) {
            return $true
        }
    }
    return $false
}

function Test-TextFile {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    $item = Get-Item -LiteralPath $Path
    if ($item.Length -gt 2097152) {
        return $false
    }
    $bytes = [System.IO.File]::ReadAllBytes($item.FullName)
    return -not ($bytes -contains 0)
}

function Test-IgnoredSensitiveMatch {
    param(
        [string]$Path,
        [string]$Line
    )

    $p = Normalize-RepoPath $Path
    $trimmed = $Line.Trim()
    if ($p -eq ".gitignore") {
        if ($trimmed.StartsWith("#")) {
            return $true
        }
        if ($trimmed -eq ("sec" + "rets.json")) {
            return $true
        }
    }
    return $false
}

function Invoke-SensitiveScan {
    param(
        [string]$Root,
        [string[]]$Paths
    )

    $patterns = @(
        @{ Name = "git provider token marker"; Regex = ("github" + "_pat_") },
        @{ Name = "bot token env"; Regex = ("BOT" + "_TOKEN") },
        @{ Name = "chat token marker"; Regex = ("TELE" + "GRAM") },
        @{ Name = "backend key env"; Regex = ("BACKEND" + "_API" + "_KEY") },
        @{ Name = "lowercase password assignment"; Regex = ("pass" + "word=") },
        @{ Name = "uppercase password assignment"; Regex = ("PASS" + "WORD=") },
        @{ Name = "mt5 password env"; Regex = ("MT5" + "_PASS" + "WORD") },
        @{ Name = "api key marker"; Regex = ("api" + "_key") },
        @{ Name = "sensitive word marker"; Regex = ("sec" + "ret") },
        @{ Name = "crypto key marker"; Regex = ("Fer" + "net") }
    )

    $hits = New-Object System.Collections.Generic.List[string]
    foreach ($path in $Paths) {
        $fullPath = Join-Path $Root $path
        if (-not (Test-TextFile $fullPath)) {
            continue
        }
        $lineNo = 0
        foreach ($line in Get-Content -LiteralPath $fullPath) {
            $lineNo++
            if (Test-IgnoredSensitiveMatch -Path $path -Line $line) {
                continue
            }
            foreach ($pattern in $patterns) {
                if ($line -match $pattern.Regex) {
                    $hits.Add(("{0}:{1}: {2}" -f $path, $lineNo, $pattern.Name))
                }
            }
        }
    }

    if ($hits.Count -gt 0) {
        Write-Host "Sensitive-pattern scan failed. Values are intentionally not printed."
        $hits | ForEach-Object { Write-Host $_ }
        Stop-Release "Refusing to commit or push until sensitive-pattern hits are reviewed." 4
    }
}

function Assert-GitIgnoreGuards {
    param([string]$Root)

    $required = @(
        ".env",
        "*.env",
        "*.key",
        "*.pem",
        "*.log",
        "logs/",
        "runner/logs/",
        "runner/app/storage/",
        "runner/app/storage/**",
        "runner/app/storage/active_jobs/",
        "runner/app/storage/active_jobs/**",
        "runner/app/storage/runtime_snapshots/",
        "runner/app/storage/runtime_snapshots/**",
        "runner/app/storage/execution_snapshots/",
        "runner/app/storage/execution_snapshots/**",
        "runner/app/storage/detach_signals/",
        "runner/app/storage/detach_signals/**",
        "runner/app/storage/control_plane/verifications/",
        "runner/app/storage/control_plane/verifications/**",
        "*.lock",
        "*.ready",
        "frontend-v2/.next/",
        "frontend-v2/out/",
        "node_modules/",
        "__pycache__/",
        "*.pyc",
        ".pytest_cache/",
        ".ruff_cache/"
    )

    $path = Join-Path $Root ".gitignore"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        Stop-Release ".gitignore is missing." 5
    }
    $lines = Get-Content -LiteralPath $path
    $missing = @($required | Where-Object { $lines -notcontains $_ })
    if ($missing.Count -gt 0) {
        Write-Host ".gitignore is missing required release guards:"
        $missing | ForEach-Object { Write-Host "  $_" }
        Stop-Release "Fix .gitignore before release push." 5
    }
}

function New-TokenAskPass {
    param([string]$Root)

    $token = $env:GITHUB_TOKEN
    if (-not $token) {
        $token = [Environment]::GetEnvironmentVariable("GITHUB_TOKEN", "User")
        if ($token) {
            $env:GITHUB_TOKEN = $token
        }
    }
    if (-not $token) {
        return $null
    }

    $gitDir = Join-Path $Root ".git"
    $askPass = Join-Path $gitDir "codex_git_askpass.cmd"
    @"
@echo off
echo %~1 | findstr /I "Username" >nul
if %ERRORLEVEL%==0 (
  echo x-access-token
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "[Console]::Out.Write([Environment]::GetEnvironmentVariable('GITHUB_TOKEN','Process'))"
)
"@ | Set-Content -LiteralPath $askPass -Encoding ASCII
    return $askPass
}

function Resolve-SshKeyPath {
    param([string]$Root)

    if ($SshKeyPath) {
        return (Resolve-Path -LiteralPath $SshKeyPath).Path
    }

    $workspaceRoot = (Resolve-Path -LiteralPath (Join-Path $Root "..")).Path
    $candidate = Join-Path $workspaceRoot ".ssh\hethongwindownsmt5_deploy_key_v2"
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        return (Resolve-Path -LiteralPath $candidate).Path
    }
    $candidate = Join-Path $workspaceRoot ".ssh\hethongwindownsmt5_deploy_key"
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        return (Resolve-Path -LiteralPath $candidate).Path
    }
    return ""
}

function Test-SshRemote {
    param([string]$Url)
    return ($Url -match "^git@" -or $Url -match "^ssh://")
}

$root = Resolve-RepoRoot
$git = Resolve-GitExe -Root $root
Set-Location -LiteralPath $root

if (-not (Test-Path -LiteralPath ".git" -PathType Container)) {
    Invoke-Git -GitExe $git -GitArgs @("init")
    Invoke-Git -GitExe $git -GitArgs @("branch", "-M", $Branch)
}

$currentBranch = (Get-GitOutput -GitExe $git -GitArgs @("branch", "--show-current") | Select-Object -First 1)
if ($currentBranch -ne $Branch) {
    Invoke-Git -GitExe $git -GitArgs @("branch", "-M", $Branch)
}

$remotes = Get-GitOutput -GitExe $git -GitArgs @("remote")
if ($remotes -contains "origin") {
    Invoke-Git -GitExe $git -GitArgs @("remote", "set-url", "origin", $RemoteUrl)
} else {
    Invoke-Git -GitExe $git -GitArgs @("remote", "add", "origin", $RemoteUrl)
}

Assert-GitIgnoreGuards -Root $root

$deleted = Get-GitOutput -GitExe $git -GitArgs @("diff", "--name-only", "--diff-filter=D")
$deletedCached = Get-GitOutput -GitExe $git -GitArgs @("diff", "--cached", "--name-only", "--diff-filter=D")
$allDeleted = @($deleted + $deletedCached | Where-Object { $_ })
if (-not $PushExistingCommitsOnly -and $allDeleted.Count -gt $MaxDeleted) {
    Write-Host ("Deleted file count: {0}" -f $allDeleted.Count)
    $allDeleted | Select-Object -First 120 | ForEach-Object { Write-Host ("  D {0}" -f $_) }
    Stop-Release ("Refusing to continue because deleted files exceed limit {0}." -f $MaxDeleted) 6
}

if (-not $PushExistingCommitsOnly) {
    $cachedNames = Get-GitOutput -GitExe $git -GitArgs @("diff", "--cached", "--name-only")
    if ($cachedNames.Count -gt 0) {
        Stop-Release "Index already has staged changes. Unstage or commit them before running this script." 7
    }

    $tracked = Get-GitOutput -GitExe $git -GitArgs @("diff", "--name-only", "--diff-filter=ACMRTUXB")
    $untracked = Get-GitOutput -GitExe $git -GitArgs @("ls-files", "--others", "--exclude-standard")
    $candidatePaths = @($tracked + $untracked | Where-Object { $_ } | Sort-Object -Unique)

    if ($IncludeDeleted) {
        if ($allDeleted.Count -gt $MaxDeleted) {
            Stop-Release ("Refusing to stage deletes because deleted files exceed limit {0}." -f $MaxDeleted) 6
        }
        $candidatePaths = @($candidatePaths + $allDeleted | Sort-Object -Unique)
    }

    $safePaths = @($candidatePaths | Where-Object { Test-AllowedPath $_ })
    $skippedPaths = @($candidatePaths | Where-Object { -not (Test-AllowedPath $_) })

    if ($skippedPaths.Count -gt 0) {
        Write-Host "Skipped paths outside safe release allowlist:"
        $skippedPaths | Select-Object -First 120 | ForEach-Object { Write-Host ("  {0}" -f $_) }
    }

    if ($safePaths.Count -gt 0) {
        Invoke-SensitiveScan -Root $root -Paths $safePaths
        Invoke-Git -GitExe $git -GitArgs (@("add", "--") + $safePaths)
    }

    $staged = Get-GitOutput -GitExe $git -GitArgs @("diff", "--cached", "--name-only")
    if ($staged.Count -gt 0) {
        Write-Host "Staged files:"
        $staged | ForEach-Object { Write-Host ("  {0}" -f $_) }
        Write-Host ""
        Invoke-Git -GitExe $git -GitArgs @("diff", "--cached", "--stat")
        Invoke-Git -GitExe $git -GitArgs @("commit", "-m", $CommitMessage)
    } else {
        Write-Host "No safe working-tree changes to commit."
    }
}

if ($NoPush) {
    Write-Host "NoPush set; stopping before push."
    exit 0
}

$askPass = New-TokenAskPass -Root $root
$oldAskPass = $env:GIT_ASKPASS
$oldPrompt = $env:GIT_TERMINAL_PROMPT
$oldSshCommand = $env:GIT_SSH_COMMAND
try {
    if (Test-SshRemote $RemoteUrl) {
        $keyPath = Resolve-SshKeyPath -Root $root
        if (-not $keyPath) {
            Stop-Release "SSH remote selected but deploy key was not found. Add -SshKeyPath or create C:\hethongspider\.ssh\hethongwindownsmt5_deploy_key." 8
        }
        $knownHosts = Join-Path (Split-Path -Parent $keyPath) "known_hosts"
        $env:GIT_SSH_COMMAND = ('ssh -i "{0}" -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="{1}"' -f $keyPath, $knownHosts)
    } elseif ($askPass) {
        $env:GIT_ASKPASS = $askPass
        $env:GIT_TERMINAL_PROMPT = "0"
    }
    Invoke-Git -GitExe $git -GitArgs @("push", "-u", "origin", $Branch)
}
finally {
    if ($askPass -and (Test-Path -LiteralPath $askPass)) {
        Remove-Item -LiteralPath $askPass -Force
    }
    $env:GIT_ASKPASS = $oldAskPass
    $env:GIT_TERMINAL_PROMPT = $oldPrompt
    $env:GIT_SSH_COMMAND = $oldSshCommand
}

Write-Host "Release push complete."
Invoke-Git -GitExe $git -GitArgs @("status", "-sb")
Invoke-Git -GitExe $git -GitArgs @("log", "--oneline", "-n", "3")
