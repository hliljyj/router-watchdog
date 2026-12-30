#!/usr/bin/env python3
"""
Router Watchdog - Web UI

Simple dashboard to view logs and trigger actions.
"""

import subprocess
import sys
from datetime import datetime
from flask import Flask, jsonify, render_template_string, request

from config import (
    DeviceError, build_rules, get_rule, load_config, rule_enabled, rule_text,
    send_commands, set_rule_enabled, set_timer,
)

config = load_config()

app = Flask(__name__)

LOG_FILE = config["log_file"]
FAILURES_FILE = config["failures_file"]
SETUP_MESSAGE = "The rules on the plug are missing or out of date. Click Initialize Rules."

HTML = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Router Watchdog</title>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: monospace; background: #1a1a2e; color: #e0e0e0; padding: 20px; }
  h1 { color: #00d4ff; margin-bottom: 20px; }
  .actions { margin-bottom: 20px; display: flex; gap: 10px; }
  button {
    padding: 10px 20px; border: none; border-radius: 4px; cursor: pointer;
    font-family: monospace; font-size: 14px; font-weight: bold;
  }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn-seed { background: #e94560; color: white; }
  .btn-reset { background: #0f3460; color: white; }
  .btn-refresh { background: #533483; color: white; }
  .btn-restart { background: #b5179e; color: white; }
  .btn-watchdog { background: #2d6a4f; color: white; }
  .btn-watchdog.off { background: #6c757d; }
  .status { margin-bottom: 20px; padding: 10px; border-radius: 4px; display: none; }
  .status.success { display: block; background: #1b4332; color: #95d5b2; }
  .status.error { display: block; background: #462124; color: #f4978e; }
  .status.running { display: block; background: #1b3a4b; color: #89c2d9; }
  .logs { display: flex; gap: 20px; }
  .log-panel { flex: 1; min-width: 0; }
  .log-panel h2 { color: #00d4ff; margin-bottom: 8px; font-size: 14px; }
  pre {
    background: #0f0f23; padding: 12px; border-radius: 4px; overflow: auto;
    max-height: 70vh; font-size: 12px; line-height: 1.5; white-space: pre-wrap;
    word-wrap: break-word;
  }
</style>
</head>
<body>
  <h1>Router Watchdog</h1>
  <div class="actions">
    <button class="btn-seed" onclick="run('seed')">Initialize Rules</button>
    <button class="btn-reset" onclick="run('ping')">Check Now</button>
    <button class="btn-restart" onclick="if(confirm('Restart the router?'))run('restart')">Restart Router</button>
    <button id="btn-watchdog" class="btn-watchdog off" onclick="toggleWatchdog()" disabled>Watchdog: ...</button>
    <button class="btn-refresh" onclick="refreshLogs()">Refresh Logs</button>
  </div>
  <div id="status" class="status"></div>
  <div class="logs">
    <div class="log-panel">
      <h2>Monitor Log</h2>
      <pre id="monitor-log">Loading...</pre>
    </div>
    <div class="log-panel">
      <h2>Failed Checks</h2>
      <pre id="failures-log">Loading...</pre>
    </div>
  </div>
<script>
  function setStatus(msg, cls) {
    const el = document.getElementById('status');
    el.textContent = msg;
    el.className = 'status ' + cls;
  }

  async function run(action) {
    const btns = document.querySelectorAll('button');
    btns.forEach(b => b.disabled = true);
    setStatus('Running...', 'running');
    try {
      const res = await fetch('/api/' + action, { method: 'POST' });
      const data = await res.json();
      setStatus(data.message, data.success ? 'success' : 'error');
      refreshLogs();
    } catch (e) {
      setStatus('Request failed: ' + e, 'error');
    }
    btns.forEach(b => b.disabled = false);
    updateWatchdog();
  }

  async function refreshLogs() {
    try {
      const res = await fetch('/api/logs');
      const data = await res.json();
      document.getElementById('monitor-log').textContent = data.monitor || '(empty)';
      document.getElementById('failures-log').textContent = data.failures || 'No failed checks recorded';
    } catch (e) {
      console.error(e);
    }
    return Promise.resolve();
  }

  function scrollToBottom() {
    document.querySelectorAll('pre').forEach(el => el.scrollTop = el.scrollHeight);
  }

  let watchdogState = null;

  async function updateWatchdog() {
    const btn = document.getElementById('btn-watchdog');
    btn.disabled = true;
    try {
      const res = await fetch('/api/watchdog');
      const data = await res.json();
      watchdogState = data.state;
      if (data.state === 'setup')
        setStatus('The rules on the plug are missing or out of date. Click Initialize Rules.', 'error');
      if (data.state === 'offline')
        setStatus('Cannot reach the plug: ' + data.message, 'error');
    } catch (e) {
      watchdogState = null;
    }
    const labels = {
      armed: 'Watchdog: ON (click to pause)',
      paused: 'Watchdog: PAUSED (click to resume)',
      setup: 'Watchdog: NEEDS SETUP',
      offline: 'Watchdog: PLUG OFFLINE (click to retry)',
    };
    btn.textContent = labels[watchdogState] || 'Watchdog: UNKNOWN (click to retry)';
    btn.className = 'btn-watchdog' + (watchdogState === 'armed' ? '' : ' off');
    btn.disabled = watchdogState === 'setup';
  }

  async function toggleWatchdog() {
    const action = { armed: 'pause', paused: 'resume' }[watchdogState];
    if (!action) return updateWatchdog();
    const btns = document.querySelectorAll('button');
    btns.forEach(b => b.disabled = true);
    setStatus('Waiting for the plug to confirm...', 'running');
    try {
      const res = await fetch('/api/watchdog', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      });
      const data = await res.json();
      setStatus(data.message, data.success ? 'success' : 'error');
      refreshLogs();
    } catch (e) {
      setStatus('Request failed: ' + e, 'error');
    }
    btns.forEach(b => b.disabled = false);
    updateWatchdog();
  }

  refreshLogs().then(scrollToBottom);
  updateWatchdog();
  setInterval(() => refreshLogs().then(scrollToBottom), 30000);
</script>
</body>
</html>
"""


def log_action(message: str) -> None:
    """Add a dashboard action to the monitor log, so restarts can be explained."""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
    with open(LOG_FILE, "a") as f:
        f.write(f"{stamp} [INFO] {message}\n")


def get_state() -> str:
    """Return 'armed', 'paused' or 'setup' (rules missing or out of date)."""
    names = ("Rule1", "Rule2", "Rule3")
    replies = dict(zip(names, send_commands(config, [get_rule(n) for n in names])))
    expected = build_rules(config["timer_seconds"])

    for name in names:
        if rule_text(replies[name], name) != " ".join(expected[name].split()):
            return "setup"
    if not (rule_enabled(replies["Rule2"], "Rule2") and rule_enabled(replies["Rule3"], "Rule3")):
        return "setup"
    return "armed" if rule_enabled(replies["Rule1"], "Rule1") else "paused"


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/logs")
def logs():
    def read_log(path, tail=200):
        try:
            with open(path) as f:
                lines = f.readlines()
                return "".join(lines[-tail:])
        except FileNotFoundError:
            return ""

    # Include the previous file so the panel isn't empty just after rotation
    failures = read_log(FAILURES_FILE + ".1", 500) + read_log(FAILURES_FILE, 500)
    return jsonify(
        monitor=read_log(LOG_FILE),
        failures="".join(failures.splitlines(keepends=True)[-500:]),
    )


@app.route("/api/seed", methods=["POST"])
def seed():
    result = subprocess.run(
        [sys.executable, "/app/seed_rule.py"],
        capture_output=True, text=True, timeout=60,
    )
    return jsonify(
        success=result.returncode == 0,
        message=result.stdout.strip() or result.stderr.strip(),
    )


@app.route("/api/watchdog", methods=["GET"])
def watchdog_status():
    """Ask the plug itself whether it is armed, so the answer is never stale."""
    try:
        return jsonify(state=get_state())
    except DeviceError as e:
        return jsonify(state="offline", message=str(e))


@app.route("/api/watchdog", methods=["POST"])
def watchdog_set():
    action = (request.get_json(silent=True) or {}).get("action")
    try:
        if action == "pause":
            send_commands(config, [set_rule_enabled("Rule1", False)])
            log_action("WATCHDOG PAUSED from the dashboard")
            return jsonify(success=True, message="Watchdog paused. The router will not be restarted.")
        if action == "resume":
            if get_state() == "setup":
                return jsonify(success=False, message=SETUP_MESSAGE)
            # Fresh countdown before arming, in case the old one is about to expire
            send_commands(config, [
                set_timer(1, config["timer_seconds"]),
                set_rule_enabled("Rule1", True),
            ])
            log_action("WATCHDOG RESUMED from the dashboard")
            return jsonify(success=True, message="Watchdog armed")
    except DeviceError as e:
        return jsonify(success=False, message=str(e))
    return jsonify(success=False, message="Unknown action"), 400


@app.route("/api/restart", methods=["POST"])
def restart():
    try:
        # Rule1 does the power-cycle, so it can't work while paused
        state = get_state()
        if state == "setup":
            return jsonify(success=False, message=SETUP_MESSAGE)
        if state == "paused":
            return jsonify(success=False, message="The watchdog is paused. Resume it before restarting.")
        log_action("RESTART REQUESTED from the dashboard")
        send_commands(config, [set_timer(1, 5)])
    except DeviceError as e:
        return jsonify(success=False, message=str(e))
    return jsonify(success=True, message="Router will restart in ~5 seconds")


@app.route("/api/ping", methods=["POST"])
def ping():
    result = subprocess.run(
        [sys.executable, "/app/ping.py"],
        capture_output=True, text=True, timeout=120,
    )
    return jsonify(
        success=result.returncode == 0,
        message=result.stdout.strip() or result.stderr.strip(),
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
