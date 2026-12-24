#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONT_DIR="$ROOT_DIR/front"
BACKEND_PORT="${ERP_PORT:-5050}"
FRONTEND_PORT="${VITE_DEV_PORT:-3000}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
VITE_FORCE="${VITE_FORCE:-0}"

for arg in "$@"; do
  case "$arg" in
    --no-open)
      ERP_SKIP_OPEN_BROWSER=1
      ;;
    --force-vite)
      VITE_FORCE=1
      ;;
    -h|--help)
      echo "Usage: ./scripts/dev.sh [--no-open] [--force-vite]"
      echo "  --no-open     启动后不自动新建浏览器标签页（等价于 ERP_SKIP_OPEN_BROWSER=1）"
      echo "  --force-vite  强制重建 Vite 依赖预构建缓存（等价于 VITE_FORCE=1）"
      exit 0
      ;;
    *)
      echo "[error] Unknown argument: $arg" >&2
      echo "Usage: ./scripts/dev.sh [--no-open] [--force-vite]" >&2
      exit 1
      ;;
  esac
done

cd "$ROOT_DIR"

if [ ! -x "$ROOT_DIR/.venv/bin/python" ]; then
  echo "[setup] Creating Python virtual environment: .venv"
  "$PYTHON_BIN" -m venv "$ROOT_DIR/.venv"
fi
PY="$ROOT_DIR/.venv/bin/python"

port_in_use() {
  local port="$1"
  "$PY" - "$port" <<'PY'
import socket
import sys

port = int(sys.argv[1])
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    sock.settimeout(0.25)
    sys.exit(0 if sock.connect_ex(("127.0.0.1", port)) == 0 else 1)
PY
}

port_owner_pids() {
  local port="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true
  fi
}

print_port_owner() {
  local port="$1"
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$port" -sTCP:LISTEN >&2 || true
  fi
}

kill_port_owner() {
  local label="$1"
  local port="$2"
  local pids

  if ! port_in_use "$port"; then
    return 0
  fi

  echo "[cleanup] ${label} port ${port} is already in use; stopping old process(es)..." >&2
  print_port_owner "$port"

  pids="$(port_owner_pids "$port")"
  if [ -z "$pids" ]; then
    echo "[error] ${label} port ${port} is in use, but lsof could not identify the process." >&2
    exit 1
  fi

  kill $pids >/dev/null 2>&1 || true
  for _ in {1..20}; do
    if ! port_in_use "$port"; then
      echo "[cleanup] ${label} port ${port} is free." >&2
      return 0
    fi
    sleep 0.25
  done

  echo "[cleanup] ${label} port ${port} is still in use; force killing old process(es)..." >&2
  pids="$(port_owner_pids "$port")"
  if [ -n "$pids" ]; then
    kill -9 $pids >/dev/null 2>&1 || true
  fi
  for _ in {1..20}; do
    if ! port_in_use "$port"; then
      echo "[cleanup] ${label} port ${port} is free." >&2
      return 0
    fi
    sleep 0.25
  done

  echo "[error] Could not free ${label} port ${port}." >&2
  print_port_owner "$port"
  exit 1
}

wait_for_url() {
  local label="$1"
  local url="$2"
  local pid="$3"
  local log_file="$4"

  local attempts="${5:-60}"
  for ((attempt=0; attempt<attempts; attempt++)); do
    if ! kill -0 "$pid" >/dev/null 2>&1; then
      echo "[error] ${label} exited before it became ready." >&2
      echo "[log] Last lines from ${log_file}:" >&2
      tail -n 80 "$log_file" >&2 || true
      return 1
    fi
    if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done

  echo "[error] Timed out waiting for ${label}: ${url}" >&2
  echo "[log] Last lines from ${log_file}:" >&2
  tail -n 80 "$log_file" >&2 || true
  return 1
}

# 按依赖文件离线检查版本及可选依赖，避免另存一套包名和版本号。
requirements=(-r "$ROOT_DIR/requirements.txt" -r "$ROOT_DIR/requirements-desktop.txt")
if ! "$PY" -m pip install --dry-run --no-index --disable-pip-version-check --quiet "${requirements[@]}" >/dev/null 2>&1; then
  echo "[setup] 后端或本机执行器依赖缺失或版本不符，正在安装…"
  "$PY" -m pip install --disable-pip-version-check --quiet "${requirements[@]}"
fi
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  echo "[提示] 开发版视频处理需要 ffmpeg 和 ffprobe，请安装后重启桌面端。" >&2
fi

if ! command -v pnpm >/dev/null 2>&1; then
  echo "[error] pnpm not found. Install pnpm first: npm install -g pnpm" >&2
  exit 1
fi

if [ ! -d "$FRONT_DIR/node_modules" ]; then
  echo "[setup] Installing frontend dependencies"
  (cd "$FRONT_DIR" && pnpm install)
fi

cleanup() {
  local code=$?
  trap - EXIT INT TERM
  echo
  echo "[stop] 正在停止开发桌面、前端和后端…"
  if [ -n "${FRONTEND_PID:-}" ] && kill -0 "$FRONTEND_PID" >/dev/null 2>&1; then
    kill "$FRONTEND_PID" >/dev/null 2>&1 || true
  fi
  if [ -n "${FRONTEND_PID:-}" ]; then
    wait "$FRONTEND_PID" >/dev/null 2>&1 || true
  fi
  if [ -n "${BACKEND_PID:-}" ] && kill -0 "$BACKEND_PID" >/dev/null 2>&1; then
    kill "$BACKEND_PID" >/dev/null 2>&1 || true
  fi
  if [ -n "${BACKEND_PID:-}" ]; then
    wait "$BACKEND_PID" >/dev/null 2>&1 || true
  fi
  if [ -n "${DEV_DEBUG_TOKEN_FILE:-}" ]; then
    rm -f "$DEV_DEBUG_TOKEN_FILE" >/dev/null 2>&1 || true
  fi
  exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export ERP_PORT="$BACKEND_PORT"
export ERP_NO_BROWSER="${ERP_NO_BROWSER:-1}"
export VITE_DEV_PROXY_TARGET="${VITE_DEV_PROXY_TARGET:-http://127.0.0.1:${BACKEND_PORT}}"
export VITE_DEV_PORT="$FRONTEND_PORT"
export ERP_DESKTOP_DEV=1

LOG_DIR="${ERP_APP_DIR:-$ROOT_DIR}/data/logs"
mkdir -p "$LOG_DIR"
BACKEND_LOG="$LOG_DIR/dev-backend.log"
FRONTEND_LOG="$LOG_DIR/dev-frontend.log"
DEV_DEBUG_TOKEN_FILE="$LOG_DIR/dev-debug.token"
ERP_DEV_DEBUG_TOKEN="${ERP_DEV_DEBUG_TOKEN:-$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')}"
export ERP_DEV_DEBUG_TOKEN
(
  umask 077
  printf '%s\n' "$ERP_DEV_DEBUG_TOKEN" >"$DEV_DEBUG_TOKEN_FILE"
  chmod 600 "$DEV_DEBUG_TOKEN_FILE"
)

kill_port_owner "Backend" "$BACKEND_PORT"
kill_port_owner "Frontend" "$FRONTEND_PORT"

echo "[start] Backend:  http://127.0.0.1:${BACKEND_PORT}"
echo "[start] Frontend: http://127.0.0.1:${FRONTEND_PORT}"
echo "[log] Backend log:  $BACKEND_LOG"
echo "[log] Frontend log: $FRONTEND_LOG"

echo "[start] Launching backend..."
"$PY" -m erp_web.server >"$BACKEND_LOG" 2>&1 &
BACKEND_PID=$!

wait_for_url "backend" "http://127.0.0.1:${BACKEND_PORT}/" "$BACKEND_PID" "$BACKEND_LOG"

echo "[start] Launching Vue dev server..."
VITE_ARGS=(--host 127.0.0.1 --port "$FRONTEND_PORT" --strictPort)
if [ "$VITE_FORCE" = "1" ]; then
  VITE_ARGS+=(--force)
fi
(cd "$FRONT_DIR" && exec node node_modules/vite/bin/vite.js "${VITE_ARGS[@]}") >"$FRONTEND_LOG" 2>&1 &
FRONTEND_PID=$!

URL="http://127.0.0.1:${FRONTEND_PORT}/"
wait_for_url "frontend" "$URL" "$FRONTEND_PID" "$FRONTEND_LOG"
echo "[start] 正在启动开发桌面，首次加载页面可能需要几秒钟…"
wait_for_url "开发桌面" "${URL}__dev/desktop-ready" "$FRONTEND_PID" "$FRONTEND_LOG" 120
echo "[ready] Open: $URL"
if [ "${ERP_SKIP_OPEN_BROWSER:-0}" != "1" ]; then
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
fi

echo "[ready] 网页和开发桌面已就绪，修改 Vue 页面后两端自动更新。"
echo "[hint] 按 Ctrl+C 停止桌面、前端和后端；若浏览器已有页面，可用 ./scripts/dev.sh --no-open 避免重复开新标签页。"
while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$FRONTEND_PID" 2>/dev/null; do
  sleep 1
done
echo "[error] 开发服务已退出，正在清理其余进程。" >&2
exit 1
