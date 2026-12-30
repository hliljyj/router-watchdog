#!/usr/bin/env python3
"""
Router Watchdog - Ping

Asks the plug to run a check now and shows the result. This is only a manual
test: the plug runs its own checks every few minutes without it.
"""

import sys
from config import (
    PING_HOST, DeviceError, json_reply, load_config, parse_ping, send_commands,
)


def ping(config: dict) -> tuple[dict, int]:
    """Return the ping result and the seconds left on the countdown."""
    return tuple(send_commands(config, [
        ("Ping4", PING_HOST, lambda topic, payload: parse_ping(payload)),
        ("RuleTimer", "", json_reply(lambda data: "T1" in data)),
    ], timeout=20))


if __name__ == "__main__":
    try:
        result, timers = ping(load_config())
    except DeviceError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Ping {PING_HOST}: {result['reason']}. Countdown: {timers['T1']}s")
    sys.exit(0 if result["ok"] else 1)
