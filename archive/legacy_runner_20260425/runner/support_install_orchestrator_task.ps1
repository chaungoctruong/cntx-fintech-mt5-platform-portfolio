$ErrorActionPreference = 'Stop'
Write-Warning 'Deprecated compatibility wrapper. Redirecting to legacy\support_install_orchestrator_task.ps1.'
$legacyScript = Join-Path $PSScriptRoot 'legacy\support_install_orchestrator_task.ps1'
if (-not (Test-Path $legacyScript)) {
    throw "Missing legacy script: $legacyScript"
}
& $legacyScript @args
