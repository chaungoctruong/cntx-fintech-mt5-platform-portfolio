param(
    [string]$HostName = "103.56.161.178",
    [int]$SshPort = 24700,
    [string[]]$EnvPaths = @(
        "C:\hatang\hethongwindownsmt5\.env",
        "C:\Users\Administrator\windowns-runner-mt5-user-v1\.env"
    )
)

$ErrorActionPreference = "Stop"

function Set-DotEnvValue {
    param([string]$Path, [string]$Key, [string]$Value)
    $lines = @()
    if (Test-Path -LiteralPath $Path) {
        $lines = @(Get-Content -LiteralPath $Path -Encoding UTF8)
    }
    $pattern = "^\s*$([regex]::Escape($Key))="
    $found = $false
    $updated = foreach ($line in $lines) {
        if ($line -match $pattern) {
            $found = $true
            "$Key=$Value"
        } else {
            $line
        }
    }
    if (-not $found) {
        $updated += "$Key=$Value"
    }
    Set-Content -LiteralPath $Path -Value $updated -Encoding UTF8
}

Write-Host "Syncing runner env from Linux host $HostName. Enter SSH root password when prompted."
$remote = @'
set -e
echo "BACKEND_URL=https://work-mu-five.vercel.app"
echo "RUNNER_CONTROL_PLANE_URL=https://work-mu-five.vercel.app"

if [ -f /root/linux-root-backend-hubot-v1/secrets/windows-runner-production-handoff.env ]; then
  grep -m1 '^BACKEND_API_KEY=' /root/linux-root-backend-hubot-v1/secrets/windows-runner-production-handoff.env && exit 0
fi

for f in \
  /root/backend_ai/backend/.env \
  /root/spider-ai/backend_ai/backend/.env \
  /opt/backend_ai/backend/.env \
  /srv/backend_ai/backend/.env \
  /home/*/backend_ai/backend/.env
do
  [ -f "$f" ] || continue
  grep -m1 '^BACKEND_API_KEY=' "$f" && break
done
'@

$output = $remote | & ssh -p $SshPort "root@$HostName" "bash -s"
$kv = @{}
foreach ($line in $output) {
    if ($line -match "^([A-Z0-9_]+)=(.*)$") {
        $kv[$Matches[1]] = $Matches[2]
    }
}

foreach ($path in $EnvPaths) {
    if (-not (Test-Path -LiteralPath (Split-Path -Parent $path))) { continue }
    Set-DotEnvValue -Path $path -Key "BACKEND_URL" -Value "https://work-mu-five.vercel.app"
    Set-DotEnvValue -Path $path -Key "RUNNER_CONTROL_PLANE_URL" -Value "https://work-mu-five.vercel.app"
    Set-DotEnvValue -Path $path -Key "RUNNER_TRANSPORT" -Value "redis_queue"
    Set-DotEnvValue -Path $path -Key "RUNNER_COMMAND_TRANSPORT" -Value "redis_queue"
    if ($kv.ContainsKey("BACKEND_API_KEY") -and $kv["BACKEND_API_KEY"]) {
        Set-DotEnvValue -Path $path -Key "BACKEND_API_KEY" -Value $kv["BACKEND_API_KEY"]
    }
}

Write-Host "Updated Windows env files for https://work-mu-five.vercel.app."
if (-not $kv.ContainsKey("BACKEND_API_KEY")) {
    Write-Warning "BACKEND_API_KEY was not found in handoff/common backend env paths. Put the Linux handoff key into Windows .env manually."
}
Write-Host "Transport set to redis_queue. Ensure REDIS_URL / BOT_COMMAND_QUEUE_REDIS_URL and queue keys match this runner."
