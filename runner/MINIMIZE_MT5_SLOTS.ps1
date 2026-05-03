param(
    [int]$Slots = 15,
    [string]$SlotIds = "",
    [string]$SlotsRoot = ""
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path
if ([string]::IsNullOrWhiteSpace($SlotsRoot)) {
    $SlotsRoot = Join-Path $repoRoot "engineer\slots"
}
$SlotsRoot = (Resolve-Path $SlotsRoot).Path

if (-not ("CntxUser32Window" -as [type])) {
    Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class CntxUser32Window {
    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
}
"@
}

function Get-TargetSlotIds {
    if (-not [string]::IsNullOrWhiteSpace($SlotIds)) {
        return @(
            $SlotIds.Split(",", [System.StringSplitOptions]::RemoveEmptyEntries) |
                ForEach-Object { $_.Trim() } |
                Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
        )
    }
    return @(1..$Slots | ForEach-Object { "slot_{0:D2}" -f $_ })
}

$targetSlots = Get-TargetSlotIds
$rows = @()
foreach ($slotId in $targetSlots) {
    $terminalPath = Join-Path (Join-Path $SlotsRoot $slotId) "terminal64.exe"
    $resolvedTerminal = $null
    if (Test-Path $terminalPath) {
        $resolvedTerminal = (Resolve-Path $terminalPath).Path
    }

    $proc = $null
    if ($resolvedTerminal) {
        $proc = Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" |
            Where-Object { $_.ExecutablePath -eq $resolvedTerminal } |
            Select-Object -First 1
    }

    if (-not $proc) {
        $rows += [pscustomobject]@{
            Slot = $slotId
            PID = ""
            Action = "not_running"
            WindowHandle = ""
        }
        continue
    }

    $pidValue = [int]$proc.ProcessId
    $handle = [IntPtr]::Zero
    for ($i = 0; $i -lt 10; $i++) {
        $p = Get-Process -Id $pidValue -ErrorAction SilentlyContinue
        if ($p -and $p.MainWindowHandle -ne 0) {
            $handle = $p.MainWindowHandle
            break
        }
        Start-Sleep -Milliseconds 250
    }

    if ($handle -eq [IntPtr]::Zero) {
        $rows += [pscustomobject]@{
            Slot = $slotId
            PID = $pidValue
            Action = "no_window_handle"
            WindowHandle = "0"
        }
        continue
    }

    [CntxUser32Window]::ShowWindowAsync($handle, 6) | Out-Null
    $rows += [pscustomobject]@{
        Slot = $slotId
        PID = $pidValue
        Action = "minimized"
        WindowHandle = $handle.ToInt64()
    }
}

$rows | Format-Table -AutoSize
