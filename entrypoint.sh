#!/bin/bash
set -e

echo "Starting router watchdog..."
echo "  - Checks: run by the plug itself"
echo "  - Monitor: logging failed checks and power events"
echo "  - Web UI: http://0.0.0.0:5000"

# Start web UI in background
python3 /app/web.py &

# Run monitor in foreground
exec python3 /app/monitor.py
