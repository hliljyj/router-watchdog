#!/usr/bin/env python3
"""
Router Watchdog - Seed Rules

Programs the watchdog rules into the Tasmota device and arms it.
Run this during initial setup, and again whenever the rules change.
"""

import sys
from config import (
    DeviceError, build_rules, load_config, send_commands,
    set_rule_enabled, set_rule_text, set_timer,
)


def seed_rules(config: dict) -> None:
    """Program and arm the rules. Raises DeviceError if any step isn't confirmed."""
    timer = config["timer_seconds"]
    rules = build_rules(timer)

    # Long countdown first, so the router isn't cut while rules are changing
    commands = [set_timer(1, timer * 2)]
    # Rule1 goes last: don't arm the switch until the pings that reset it are set up
    for name in ("Rule2", "Rule3", "Rule1"):
        commands.append(set_rule_text(name, rules[name]))
        commands.append(set_rule_enabled(name, True))
    # Start checking now rather than waiting for the plug to reboot
    commands.append(set_timer(2, 10))

    send_commands(config, commands)


if __name__ == "__main__":
    config = load_config()
    print(f"Seeding watchdog rules to {config['device_topic']}...")
    try:
        seed_rules(config)
    except DeviceError as e:
        print(f"Failed to seed rules: {e}", file=sys.stderr)
        sys.exit(1)
    print("All 3 rules saved and confirmed. The watchdog is armed.")
