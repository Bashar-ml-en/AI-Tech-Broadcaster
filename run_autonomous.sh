#!/usr/bin/env bash
# ==============================================================================
# AutoBroadcaster Autonomous 24/7 Background Manager
# Controls the autonomous AI news ingestion, CEO video rendering, and multi-platform publishing.
#
# Usage:
#   ./run_autonomous.sh start    - Start AutoBroadcaster 24/7 in background
#   ./run_autonomous.sh stop     - Stop the background broadcaster
#   ./run_autonomous.sh restart  - Restart the broadcaster cleanly
#   ./run_autonomous.sh status   - Check live running status & recent cycles
#   ./run_autonomous.sh logs     - Follow real-time execution logs
#   ./run_autonomous.sh trigger  - Trigger an immediate reel broadcast
# ==============================================================================

set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

PID_FILE="$PROJECT_DIR/storage/broadcaster.pid"
LOG_FILE="$PROJECT_DIR/storage/logs/broadcaster.log"
PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
UVICORN_BIN="$PROJECT_DIR/.venv/bin/uvicorn"

mkdir -p "$PROJECT_DIR/storage/logs" "$PROJECT_DIR/storage/staging"

is_running() {
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if ps -p "$PID" > /dev/null 2>&1; then
            return 0
        fi
    fi
    # Check by process name: uvicorn or pipeline sidecar
    if pgrep -f "uvicorn src.webhook_server:app" > /dev/null 2>&1; then
        return 0
    fi
    if pgrep -f "pipeline.py --sidecar" > /dev/null 2>&1; then
        return 0
    fi
    return 1
}

get_pid() {
    if [ -f "$PID_FILE" ]; then
        PID=$(cat "$PID_FILE")
        if ps -p "$PID" > /dev/null 2>&1; then
            echo "$PID"
            return
        fi
    fi
    local UV_PID
    UV_PID=$(pgrep -f "uvicorn src.webhook_server:app" | head -n 1 || true)
    if [ -n "$UV_PID" ]; then
        echo "$UV_PID"
        return
    fi
    pgrep -f "pipeline.py --sidecar" | head -n 1 || true
}

start() {
    if is_running; then
        PID=$(get_pid)
        echo "⚡ AutoBroadcaster is ALREADY running (PID: $PID)"
        echo "   Dashboard: http://localhost:8000/dashboard"
        echo "   Logs: tail -f $LOG_FILE"
        exit 0
    fi

    echo "🚀 Starting AutoBroadcaster in 24/7 autonomous mode..."
    # NOTE: storage/.cycle.lock is an fcntl lock; a leftover file is harmless (the kernel
    # drops the lock when its holder exits), so it is NOT deleted here — deleting it while a
    # manual `trigger` run holds it would let two cycles run concurrently.

    # Bind to loopback by default; set WEBHOOK_HOST=0.0.0.0 explicitly to expose on the LAN.
    BIND_HOST="${WEBHOOK_HOST:-127.0.0.1}"

    # Start with nohup so closing the terminal never kills the agent
    nohup "$UVICORN_BIN" src.webhook_server:app --host "$BIND_HOST" --port 8000 > "$LOG_FILE" 2>&1 &
    PID=$!
    echo "$PID" > "$PID_FILE"

    sleep 2
    if ps -p "$PID" > /dev/null 2>&1; then
        echo "✅ AutoBroadcaster successfully started in background (PID: $PID)!"
        echo "   • Multi-Cadence Schedule: Stories (15m), Reels (30m), Posts (60m)"
        echo "   • Local Web Console: http://localhost:8000/dashboard"
        echo "   • Cloud Web Console: https://ai-tech-broadcaster.vercel.app"
        echo "   • View logs anytime: ./run_autonomous.sh logs"
    else
        echo "❌ Failed to start broadcaster. Check logs:"
        tail -n 20 "$LOG_FILE"
        exit 1
    fi
}

stop() {
    echo "🛑 Stopping AutoBroadcaster..."
    # Unload launchd background services to prevent automatic KeepAlive restarts
    for plist in "$HOME/Library/LaunchAgents/com.eraofai.broadcaster.plist" "$HOME/Library/LaunchAgents/ai.tech.broadcaster.plist"; do
        if [ -f "$plist" ]; then
            launchctl unload -w "$plist" 2>/dev/null || true
        fi
    done

    PID=$(get_pid)
    if [ -n "$PID" ]; then
        kill "$PID" 2>/dev/null || true
        sleep 1
        kill -9 "$PID" 2>/dev/null || true
    fi
    pkill -9 -f "uvicorn src.webhook_server:app" 2>/dev/null || true
    pkill -9 -f "pipeline.py --sidecar" 2>/dev/null || true
    rm -f "$PID_FILE" "$PROJECT_DIR/storage/.cycle.lock"
    echo "✅ Broadcaster stopped cleanly."
}

status() {
    if is_running; then
        PID=$(get_pid)
        local PROC_CMD
        PROC_CMD=$(ps -p "$PID" -o command= 2>/dev/null || true)
        if [[ "$PROC_CMD" == *"uvicorn"* ]]; then
            echo "🟢 AutoBroadcaster (Full Stack Server) is RUNNING (PID: $PID)"
            echo "   • Web Dashboard: http://localhost:8000/dashboard"
            echo "   • Mode: Multi-Cadence (Stories, Reels, Posts)"
        else
            echo "🟢 AutoBroadcaster (Background Sidecar Daemon) is RUNNING (PID: $PID)"
            echo "   • Mode: Hourly Autonomous Sidecar Loop"
            echo "   • Tip: Start full web console with: ./run_autonomous.sh start"
        fi
        echo "   • Process Details:"
        ps -p "$PID" -o pid,etime,pcpu,pmem,command
        echo ""
        echo "📋 Latest Activity from Database:"
        sqlite3 "$PROJECT_DIR/storage/published_history.db" "SELECT id, format_type, publish_status, headline, created_at FROM posts ORDER BY id DESC LIMIT 3;"
    else
        echo "🔴 AutoBroadcaster is STOPPED"
        echo "   Start it with: ./run_autonomous.sh start"
    fi
}

logs() {
    echo "📜 Tailing live broadcaster log ($LOG_FILE)... (Press Ctrl+C to exit)"
    tail -f "$LOG_FILE"
}

trigger() {
    FMT="${2:-reel}"
    echo "⚡ Triggering immediate autonomous broadcast cycle (format: $FMT)..."
    "$PYTHON_BIN" -c "
from src.pipeline import execute_broadcast_cycle
res = execute_broadcast_cycle(target_format='$FMT')
print('Cycle Result:', res)
"
}

case "$1" in
    start)
        start
        ;;
    stop)
        stop
        ;;
    restart)
        stop
        sleep 1
        start
        ;;
    status)
        status
        ;;
    logs)
        logs
        ;;
    trigger)
        trigger "$@"
        ;;
    test-tiktok)
        shift
        if [ "$1" == "--publish" ]; then
            "$PYTHON_BIN" manage.py tiktok-test --publish
        else
            "$PYTHON_BIN" manage.py tiktok-test
        fi
        ;;
    purge)
        shift
        "$PYTHON_BIN" manage.py purge-staging "$@"
        ;;
    *)
        echo "Usage: ./run_autonomous.sh {start|stop|restart|status|logs|trigger [reel|post|story]|test-tiktok [--publish]|purge [--dry-run]}"
        exit 1
        ;;
esac
