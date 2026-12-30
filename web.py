#!/usr/bin/env python3
"""
Router Watchdog - Web UI

Simple dashboard to view logs and trigger actions.
"""

import functools
import hmac
import subprocess
import sys
import threading
import time
from datetime import datetime
from flask import Flask, jsonify, render_template_string, request

from config import (
    HOLD_SECONDS, DeviceError, build_rules, get_rule, get_timers, load_config,
    rule_enabled, rule_text, send_commands, set_rule_enabled, set_timer,
)
from seed_rule import seed_rules

config = load_config()

app = Flask(__name__)
# Actions only send a password and a short word, so refuse anything much bigger
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024

LOG_FILE = config["log_file"]
FAILURES_FILE = config["failures_file"]
SETUP_MESSAGE = (
    "The rules on the plug are missing or out of date, or its timers have stopped. "
    "Click Initialize Rules."
)
# Long enough for a ping that has already started to finish
PING_WAIT_SECONDS = 6
# Time for the plug to cut the power once told to
CUT_WAIT_SECONDS = 10

# Only one action at a time, and none while a restart is about to happen:
# a successful check or a new countdown would cancel it
action_lock = threading.Lock()
blocked_until = 0.0

# Passwords are checked one at a time, so guesses can't be sped up by sending many
password_lock = threading.Lock()
WRONG_PASSWORD_SECONDS = 1
# Give up after this long, so an action can't run long after it was requested
PASSWORD_WAIT_SECONDS = 3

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
  dialog {
    margin: auto; padding: 20px; border: 1px solid #00d4ff; border-radius: 4px;
    background: #1a1a2e; color: #e0e0e0; width: 320px; max-width: 90vw;
  }
  dialog::backdrop { background: rgba(0, 0, 0, 0.6); }
  dialog label { display: block; margin: 12px 0 6px; }
  dialog input {
    width: 100%; padding: 10px; border: 1px solid #533483; border-radius: 4px;
    background: #0f0f23; color: #e0e0e0; font-family: monospace; font-size: 14px;
  }
  dialog .actions { margin: 16px 0 0; }
</style>
</head>
<body>
  <h1>Router Watchdog</h1>
  <div class="actions">
    <button class="btn-seed" onclick="run('seed')">Initialize Rules</button>
    <button class="btn-reset" onclick="run('ping')">Check Now</button>
    <button class="btn-restart" onclick="run('restart')">Restart Router</button>
    <button id="btn-watchdog" class="btn-watchdog off" onclick="toggleWatchdog()" disabled>Watchdog: ...</button>
    <button class="btn-refresh" onclick="refreshLogs()">Refresh Logs</button>
  </div>
  <dialog id="password-dialog" aria-labelledby="password-title">
    <form method="dialog">
      <strong id="password-title"></strong>
      <label for="password">Password</label>
      <input id="password" type="password" autocomplete="current-password" required autofocus>
      <div class="actions">
        <button class="btn-watchdog" value="ok">Confirm</button>
        <button class="btn-watchdog off" type="button" onclick="this.closest('dialog').close()">Cancel</button>
      </div>
    </form>
  </dialog>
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

  // Show the password popup. Returns the password, or null if cancelled
  function askPassword(title) {
    const dialog = document.getElementById('password-dialog');
    const input = document.getElementById('password');
    document.getElementById('password-title').textContent = title;
    input.value = '';
    dialog.returnValue = '';
    return new Promise(resolve => {
      dialog.addEventListener('close', () => {
        const password = input.value;
        input.value = '';
        resolve(dialog.returnValue === 'ok' ? password : null);
      }, { once: true });
      dialog.showModal();
    });
  }

  function post(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }

  const titles = {
    seed: 'Initialize the rules?',
    ping: 'Run a check now?',
    restart: 'Restart the router?',
    pause: 'Pause the watchdog?',
    resume: 'Resume the watchdog?',
  };

  async function run(action) {
    const password = await askPassword(titles[action]);
    if (password === null) return;
    const btns = document.querySelectorAll('button');
    btns.forEach(b => b.disabled = true);
    setStatus('Running...', 'running');
    try {
      const res = await post('/api/' + action, { password });
      const data = await res.json();
      setStatus(data.message, data.success ? 'success' : 'error');
      refreshLogs();
    } catch (e) {
      setStatus('Request failed: ' + e, 'error');
    }
    btns.forEach(b => b.disabled = false);
    updateWatchdog(true);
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
  let watchdogArmed = false;

  // After an action, keep its message on screen instead of replacing it
  async function updateWatchdog(afterAction = false) {
    const btn = document.getElementById('btn-watchdog');
    btn.disabled = true;
    try {
      const res = await fetch('/api/watchdog');
      const data = await res.json();
      watchdogState = data.state;
      watchdogArmed = data.armed === true;
      if (!afterAction && data.state === 'setup')
        setStatus(data.message, 'error');
      if (!afterAction && data.state === 'offline')
        setStatus('Cannot reach the plug: ' + data.message, 'error');
    } catch (e) {
      watchdogState = null;
      watchdogArmed = false;
    }
    const labels = {
      armed: 'Watchdog: ON (click to pause)',
      paused: 'Watchdog: PAUSED (click to resume)',
      setup: 'Watchdog: NEEDS SETUP ' + (watchdogArmed ? '(click to pause)' : '(not armed)'),
      offline: 'Watchdog: PLUG OFFLINE (click to retry)',
    };
    btn.textContent = labels[watchdogState] || 'Watchdog: UNKNOWN (click to retry)';
    btn.className = 'btn-watchdog' + (watchdogState === 'armed' ? '' : ' off');
    btn.disabled = watchdogState === 'setup' && !watchdogArmed;
  }

  async function toggleWatchdog() {
    const action = { armed: 'pause', setup: 'pause', paused: 'resume' }[watchdogState];
    if (!action) return updateWatchdog();
    const password = await askPassword(titles[action]);
    if (password === null) return;
    const btns = document.querySelectorAll('button');
    btns.forEach(b => b.disabled = true);
    setStatus('Waiting for the plug to confirm...', 'running');
    try {
      const res = await post('/api/watchdog', { action, password });
      const data = await res.json();
      setStatus(data.message, data.success ? 'success' : 'error');
      refreshLogs();
    } catch (e) {
      setStatus('Request failed: ' + e, 'error');
    }
    btns.forEach(b => b.disabled = false);
    updateWatchdog(true);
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


def json_body() -> dict:
    """The request's JSON object, or an empty one if it didn't send any."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@app.before_request
def require_password():
    """Refuse every action without the password. Viewing doesn't need it.

    Only JSON requests are read, which browsers don't let other websites send here.
    """
    if request.method != "POST" or request.url_rule is None:
        return None
    expected = config["dashboard_password"]
    if not expected:
        return jsonify(success=False, message="Set DASHBOARD_PASSWORD in .env to use the dashboard buttons."), 503
    given = json_body().get("password")
    if not isinstance(given, str) or not given:
        # Not a guess, so refuse it without making real attempts wait
        return jsonify(success=False, message="Password required"), 401
    if not password_lock.acquire(timeout=PASSWORD_WAIT_SECONDS):
        return jsonify(success=False, message="Too many password attempts. Nothing was done. Try again shortly."), 429
    try:
        if hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode("utf-8", "replace")):
            return None
        time.sleep(WRONG_PASSWORD_SECONDS)
    finally:
        password_lock.release()
    return jsonify(success=False, message="Wrong password"), 401


def exclusive(view):
    """Refuse an action while another one, or a restart, is in progress."""
    @functools.wraps(view)
    def wrapper():
        if not action_lock.acquire(blocking=False):
            return jsonify(success=False, message="Another action is in progress. Try again shortly."), 409
        try:
            if time.monotonic() < blocked_until:
                return jsonify(success=False, message="The router is being restarted. Try again shortly."), 409
            return view()
        finally:
            action_lock.release()
    return wrapper


def timers_running() -> bool:
    """Whether the plug's check and self-restart timers are counting down."""
    for attempt in range(2):
        if attempt:
            time.sleep(2)  # a timer reads 0 for a moment when it fires
        timers = send_commands(config, [get_timers()])[0]
        if timers.get("T2") and timers.get("T4"):
            return True
    return False


def get_state() -> tuple[str, bool]:
    """
    Return the watchdog's state and whether it can currently restart the router.

    The state is 'armed', 'paused' or 'setup' (rules missing or out of date, or
    timers not running).
    """
    names = ("Rule1", "Rule2", "Rule3")
    replies = dict(zip(names, send_commands(config, [get_rule(n) for n in names])))
    expected = build_rules(config["timer_seconds"])
    armed = bool(rule_enabled(replies["Rule1"], "Rule1"))

    ready = (
        all(rule_text(replies[n], n) == " ".join(expected[n].split()) for n in names)
        and rule_enabled(replies["Rule2"], "Rule2")
        and rule_enabled(replies["Rule3"], "Rule3")
        and timers_running()
    )
    if not ready:
        return "setup", armed
    return ("armed" if armed else "paused"), armed


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/api/logs")
def logs():
    def read_log(path, tail):
        try:
            with open(path) as f:
                lines = f.readlines()
                return "".join(lines[-tail:])
        except FileNotFoundError:
            return ""

    def read_latest(path, tail):
        # Include the previous file so the panel isn't empty just after rotation
        text = read_log(path + ".1", tail) + read_log(path, tail)
        return "".join(text.splitlines(keepends=True)[-tail:])

    return jsonify(monitor=read_latest(LOG_FILE, 200), failures=read_latest(FAILURES_FILE, 500))


@app.route("/api/seed", methods=["POST"])
@exclusive
def seed():
    try:
        seed_rules(config)
    except DeviceError as e:
        return jsonify(success=False, message=f"Failed to initialize the rules: {e}")
    log_action("RULES INITIALIZED from the dashboard")
    return jsonify(success=True, message="All 3 rules saved and confirmed. The watchdog is armed.")


@app.route("/api/watchdog", methods=["GET"])
def watchdog_status():
    """Ask the plug itself whether it is armed, so the answer is never stale."""
    try:
        state, armed = get_state()
    except DeviceError as e:
        return jsonify(state="offline", armed=None, message=str(e))
    return jsonify(state=state, armed=armed, message=SETUP_MESSAGE if state == "setup" else "")


@app.route("/api/watchdog", methods=["POST"])
@exclusive
def watchdog_set():
    action = json_body().get("action")
    try:
        if action == "pause":
            send_commands(config, [set_rule_enabled("Rule1", False)])
            log_action("WATCHDOG PAUSED from the dashboard")
            return jsonify(success=True, message="Watchdog paused. The router will not be restarted.")
        if action == "resume":
            if get_state()[0] == "setup":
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
@exclusive
def restart():
    global blocked_until
    try:
        # Rule1 does the power-cycle, so it can't work while paused
        state, _ = get_state()
        if state == "setup":
            return jsonify(success=False, message=SETUP_MESSAGE)
        if state == "paused":
            return jsonify(success=False, message="The watchdog is paused. Resume it before restarting.")
        log_action("RESTART REQUESTED from the dashboard")
        # A ping that succeeds now would reset the countdown and cancel the restart,
        # so hold off the next check and let any ping already under way finish
        send_commands(config, [set_timer(2, HOLD_SECONDS)])
        time.sleep(PING_WAIT_SECONDS)
        blocked_until = time.monotonic() + CUT_WAIT_SECONDS
        send_commands(config, [set_timer(1, 5)])
    except DeviceError as e:
        return jsonify(success=False, message=str(e))
    return jsonify(success=True, message="Router will restart in about 5 seconds")


@app.route("/api/ping", methods=["POST"])
@exclusive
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
