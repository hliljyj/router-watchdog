#!/usr/bin/env python3
"""
Shared configuration and MQTT utilities for router watchdog.
"""

import json
import os
import queue
import sys
import ssl
import time
import threading
import paho.mqtt.client as mqtt

# The host the plug pings, and how often it does so on its own
PING_HOST = "google.com"
CHECK_SECONDS = 300

# How long the router stays off, and how long checks are held off around a restart
OFF_SECONDS = 30
HOLD_SECONDS = 120

# Countdown used when the plug starts up, until a check succeeds. If it can't join
# the Wi-Fi, Tasmota restarts itself after 1000-1750s, which resets the countdown,
# so this has to be shorter or it would never run out.
BOOT_SECONDS = 900

# How often the plug restarts itself. Its clock wraps after 49.7 days, and Tasmota
# versions with expression support mishandle timers there, which would restart a
# healthy router. Timers over 24.8 days don't work, so this has to be shorter.
PLUG_RESTART_SECONDS = 20 * 24 * 60 * 60

# Addresses the plug reports when the name didn't resolve: ESP32 gives an empty
# one, ESP8266 gives 255.255.255.255
UNRESOLVED_IPS = ("", "0.0.0.0", "255.255.255.255")

# Required environment variables
REQUIRED_VARS = ["BROKER", "USERNAME", "PASSWORD", "DEVICE_TOPIC"]


def load_config():
    """Load and validate configuration from environment variables."""
    missing = [var for var in REQUIRED_VARS if not os.environ.get(var)]
    if missing:
        print(f"Error: Missing required environment variables: {', '.join(missing)}", file=sys.stderr)
        print("Set them in .env file or export them before running.", file=sys.stderr)
        sys.exit(1)

    log_file = os.environ.get("LOG_FILE", "/var/log/router-watchdog.log")

    return {
        "broker": os.environ["BROKER"],
        "port": int(os.environ.get("BROKERPORT", "8883")),
        "username": os.environ["USERNAME"],
        "password": os.environ["PASSWORD"],
        "device_topic": os.environ["DEVICE_TOPIC"],
        "timer_seconds": int(os.environ.get("TIMER_SECONDS", "1920")),
        "dashboard_password": os.environ.get("DASHBOARD_PASSWORD", ""),
        "log_file": log_file,
        "failures_file": os.path.join(os.path.dirname(log_file), "failed-checks.log"),
    }


def create_mqtt_client(client_id: str, config: dict) -> mqtt.Client:
    """Create and configure an MQTT client."""
    client = mqtt.Client(client_id=client_id)
    client.username_pw_set(config["username"], config["password"])
    client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
    return client


class DeviceError(Exception):
    """The plug could not be reached, or did not confirm a command."""


def build_rules(timer: int) -> dict:
    """The three rules that make up the watchdog. They run entirely on the plug.

    System#Init is used rather than System#Boot because System#Boot only fires
    once MQTT is connected, so it would not arm the plug during an outage.

    The power-off is timed with a rule timer, not Delay, because any other
    command cancels a Delay in progress.
    """
    return {
        # Dead man's switch: cut the router's power if the countdown runs out.
        # Pausing turns only this rule off.
        "Rule1": (
            f"ON Rules#Timer=1 DO Backlog RuleTimer2 {HOLD_SECONDS}; "
            f"RuleTimer3 {OFF_SECONDS}; Power Off ENDON"
        ),
        # A successful ping resets the countdown. Turning the router back on is also
        # here, not in Rule1, so that pausing can never leave it off.
        "Rule2": (
            f"ON System#Init DO Backlog Power On; RuleTimer1 {min(BOOT_SECONDS, timer)} ENDON "
            f"ON Ping#{PING_HOST}#Success>0 DO RuleTimer1 {timer} ENDON "
            f"ON Rules#Timer=3 DO Backlog Power On; RuleTimer1 {timer * 2} ENDON"
        ),
        # Ping regularly, count failures, and report the count on reconnecting.
        # Also restart the plug itself now and then, which leaves the router on.
        # The report is retained, so the monitor still gets the latest one if it was
        # away. The plug clears its own count, and caps it in case it never reconnects.
        "Rule3": (
            f"ON System#Init DO Backlog RuleTimer2 60; RuleTimer4 {PLUG_RESTART_SECONDS} ENDON "
            "ON Rules#Timer=4 DO Restart 1 ENDON "
            f"ON Rules#Timer=2 DO Backlog RuleTimer2 {CHECK_SECONDS}; Ping4 {PING_HOST} ENDON "
            f"ON Ping#{PING_HOST}#Success==0 DO Add1 1 ENDON "
            "ON Var1#State>999 DO Var1 0 ENDON "
            "ON Mqtt#Connected DO Backlog Publish2 stat/%topic%/WATCHDOG %var1%; Var1 0 ENDON"
        ),
    }


def rule_enabled(data: dict, name: str) -> bool | None:
    """Read a rule's on/off state from a Tasmota reply, or None if absent."""
    info = data.get(name)
    if isinstance(info, dict):  # current firmware
        info = info.get("State")
    return info == "ON" if info in ("ON", "OFF") else None


def rule_text(data: dict, name: str) -> str | None:
    """Read a rule's text from a Tasmota reply, with whitespace normalised."""
    info = data.get(name)
    text = info.get("Rules") if isinstance(info, dict) else data.get("Rules")
    return " ".join(text.split()) if isinstance(text, str) else None


def parse_ping(payload: str) -> dict | None:
    """Parse a ping result into {'ok', 'ip', 'reason'}, or None if it isn't one."""
    try:
        info = json.loads(payload)["Ping"][PING_HOST]
        ok = bool(info["Reachable"])
    except (ValueError, KeyError, TypeError):
        return None
    ip = info.get("IP") or ""
    if ok:
        reason = "OK"
    elif ip in UNRESOLVED_IPS:
        reason = f"DNS lookup failed for {PING_HOST}"
    else:
        reason = f"DNS OK, but no ping reply from {PING_HOST} ({ip})"
    return {"ok": ok, "ip": ip, "reason": reason}


def send_commands(config: dict, commands: list, timeout: float = 5.0) -> list:
    """
    Send commands to the plug one at a time, waiting for each to be confirmed.

    Args:
        config: Configuration dict
        commands: List of (command, payload, check). check(topic, payload) returns
            something other than None once the reply it wants arrives.
        timeout: How long to wait for each reply

    Returns:
        The value returned by each check. Raises DeviceError on any failure.
    """
    topic = config["device_topic"]
    ready = queue.Queue()
    messages = queue.Queue()

    def on_connect(client, userdata, flags, rc, properties=None):
        if rc == 0:
            client.subscribe([(f"stat/{topic}/#", 0), (f"tele/{topic}/RESULT", 0)])
        else:
            ready.put(f"Connection failed with code {rc}")

    client = create_mqtt_client(f"router-wd-cmd-{time.time_ns()}", config)
    client.on_connect = on_connect
    client.on_subscribe = lambda *args: ready.put(None)
    client.on_message = lambda c, u, msg: messages.put(
        (msg.topic, msg.payload.decode("utf-8", errors="ignore"))
    )

    results = []
    try:
        client.connect(config["broker"], config["port"], keepalive=30)
        client.loop_start()
        error = ready.get(timeout=10)
        if error:
            raise DeviceError(error)

        for command, payload, check in commands:
            client.publish(f"cmnd/{topic}/{command}", payload, qos=0)
            deadline = time.monotonic() + timeout
            while True:
                try:
                    message = messages.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise DeviceError(f"The plug did not confirm {command}") from None
                value = check(*message)
                if value is not None:
                    results.append(value)
                    break
    except queue.Empty:
        raise DeviceError("Timed out connecting to the MQTT broker") from None
    except (OSError, ValueError) as e:
        raise DeviceError(f"MQTT error: {e}") from e
    finally:
        client.disconnect()
        client.loop_stop()

    return results


def json_reply(test):
    """Build a check that returns the JSON reply once test(data) is true."""
    def check(topic, payload):
        try:
            data = json.loads(payload)
        except ValueError:
            return None
        return data if isinstance(data, dict) and test(data) else None
    return check


def set_timer(number: int, seconds: int, exact: bool = True) -> tuple:
    """Command that sets a rule timer and confirms the plug took the value.

    With exact=False any running timer will do, as the plug shortens a timer that
    would pass the point where its clock wraps.
    """
    def test(data):
        value = data.get(f"T{number}")
        return isinstance(value, int) and (seconds - 5 if exact else 1) <= value <= seconds
    return (f"RuleTimer{number}", str(seconds), json_reply(test))


def set_rule_enabled(name: str, enabled: bool) -> tuple:
    """Command that turns a rule on or off and confirms it."""
    return (name, "1" if enabled else "0",
            json_reply(lambda data: rule_enabled(data, name) is enabled))


def set_rule_text(name: str, text: str) -> tuple:
    """Command that stores a rule and confirms the text was saved as sent."""
    return (name, text, json_reply(lambda data: rule_text(data, name) == " ".join(text.split())))


def get_rule(name: str) -> tuple:
    """Command that reads a rule back."""
    return (name, "", json_reply(lambda data: rule_enabled(data, name) is not None))


def get_timers() -> tuple:
    """Command that reads all the rule timers."""
    return ("RuleTimer", "", json_reply(lambda data: "T1" in data))
