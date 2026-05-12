param(
    [string]$HostName = "103.56.161.178",
    [int]$SshPort = 24700,
    [string]$EnvPath = "C:\hatang\hethongwindownsmt5\.env"
)

$ErrorActionPreference = "Stop"

function Read-DotEnvValue {
    param([string]$Path, [string]$Key)
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        if ($line -match "^\s*#") { continue }
        if ($line -match "^\s*$([regex]::Escape($Key))=(.*)$") {
            return $Matches[1].Trim()
        }
    }
    return ""
}

function Quote-Sh {
    param([string]$Value)
    return "'" + ($Value -replace "'", "'\''") + "'"
}

$redisPassword = Read-DotEnvValue -Path $EnvPath -Key "REDIS_PASSWORD"
if (-not $redisPassword) {
    $redisUrl = Read-DotEnvValue -Path $EnvPath -Key "REDIS_URL"
    if ($redisUrl -match "^redis://:([^@]+)@") {
        $redisPassword = [uri]::UnescapeDataString($Matches[1])
    }
}
if (-not $redisPassword) {
    throw "REDIS_PASSWORD/REDIS_URL password is missing in $EnvPath"
}

$remoteScript = @'
set -euo pipefail

if [ -z "${REDIS_PASSWORD:-}" ]; then
  echo "REDIS_PASSWORD is empty" >&2
  exit 2
fi

SERVICE_NAME="runner-win-01-redis"
PORT="6380"
ENV_FILE="/root/runner-win-01-redis.env"
INSTALL_MODE=""

echo "== Stop old dedicated runner Redis, if any =="
if command -v docker >/dev/null 2>&1; then
  docker rm -f "$SERVICE_NAME" >/dev/null 2>&1 || true
fi
if command -v systemctl >/dev/null 2>&1; then
  systemctl stop "$SERVICE_NAME" >/dev/null 2>&1 || true
fi

echo "== Check port ${PORT} =="
if ss -ltnp 2>/dev/null | grep -qE "127\.0\.0\.1:${PORT}|0\.0\.0\.0:${PORT}|\[::\]:${PORT}"; then
  echo "Port ${PORT} is already in use after stopping dedicated service:" >&2
  ss -ltnp 2>/dev/null | grep ":${PORT}" >&2 || true
  echo "Refusing to kill an unknown Redis/process. Free ${PORT} first." >&2
  exit 3
fi

if command -v docker >/dev/null 2>&1; then
  echo "== Start Docker Redis on 127.0.0.1:${PORT} =="
  docker pull redis:7-alpine
  docker run -d \
    --name "$SERVICE_NAME" \
    --restart unless-stopped \
    -p "127.0.0.1:${PORT}:6379" \
    redis:7-alpine \
    redis-server --appendonly yes --requirepass "$REDIS_PASSWORD"
  INSTALL_MODE="docker"
else
  echo "== Docker not found; install isolated redis-server service =="
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y redis-server
  install -d -m 0750 -o redis -g redis /opt/"$SERVICE_NAME" /var/lib/"$SERVICE_NAME"
  cat > /opt/"$SERVICE_NAME"/redis.conf <<EOF
bind 127.0.0.1
port ${PORT}
protected-mode yes
requirepass ${REDIS_PASSWORD}
appendonly yes
dir /var/lib/${SERVICE_NAME}
daemonize no
supervised systemd
pidfile /run/${SERVICE_NAME}.pid
logfile ""
EOF
  chown redis:redis /opt/"$SERVICE_NAME"/redis.conf
  chmod 0640 /opt/"$SERVICE_NAME"/redis.conf
  cat > /etc/systemd/system/"$SERVICE_NAME".service <<EOF
[Unit]
Description=Dedicated Redis for Windows runner-win-01
After=network.target

[Service]
Type=notify
User=redis
Group=redis
ExecStart=/usr/bin/redis-server /opt/${SERVICE_NAME}/redis.conf --supervised systemd --daemonize no
ExecStop=/bin/kill -s TERM \$MAINPID
Restart=always
RestartSec=3
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now "$SERVICE_NAME"
  INSTALL_MODE="systemd"
fi

echo "== Write ${ENV_FILE} =="
cat > "$ENV_FILE" <<EOF
# Windows runner Redis credentials - runner-win-01
# Use via SSH tunnel: ssh -p 24700 -N -L 6380:127.0.0.1:6380 root@103.56.161.178
REDIS_HOST=127.0.0.1
REDIS_PORT=6380
REDIS_DB=0
REDIS_PASSWORD=${REDIS_PASSWORD}
REDIS_URL=redis://:${REDIS_PASSWORD}@127.0.0.1:6380/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://:${REDIS_PASSWORD}@127.0.0.1:6380/0
MT5_RUNNER_COMMAND_QUEUE=mt5:runner:runner-win-01:commands
MT5_RUNNER_VERIFICATION_QUEUE=mt5:runner:runner-win-01:verification
MT5_EXECUTION_COMMAND_STREAM=mt5:execution:commands
MT5_EXECUTION_EVENT_STREAM=mt5:execution:events
EOF
chmod 600 "$ENV_FILE"

echo "== Test Redis PING =="
if [ "$INSTALL_MODE" = "docker" ]; then
  for i in $(seq 1 20); do
    if docker exec "$SERVICE_NAME" redis-cli -a "$REDIS_PASSWORD" PING 2>/dev/null | grep -q PONG; then
      echo "PING=PONG"
      break
    fi
    sleep 1
  done
else
  for i in $(seq 1 20); do
    if redis-cli -h 127.0.0.1 -p "$PORT" -a "$REDIS_PASSWORD" PING 2>/dev/null | grep -q PONG; then
      echo "PING=PONG"
      break
    fi
    sleep 1
  done
fi

echo "== Listening ports =="
ss -ltnp 2>/dev/null | grep ":${PORT}" || true
echo "DONE runner-win-01 Redis on 127.0.0.1:${PORT} mode=${INSTALL_MODE}"
'@

$remoteScript = "REDIS_PASSWORD=$(Quote-Sh $redisPassword)`n" + $remoteScript
Write-Host "Setting up dedicated Redis on $HostName. Enter the SSH root password when prompted."
$remoteScript | & ssh -p $SshPort "root@$HostName" "bash -s"
