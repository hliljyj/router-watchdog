#!/usr/bin/env python3
"""
Router Watchdog - Seed Rules

Programs the watchdog rules into the Tasmota device and arms it.
Run this during initial setup, and again whenever the rules change.
"""

import sys
from config import (
    PLUG_RESTART_SECONDS, DeviceError, build_rules, load_config, send_commands,
    set_rule_enabled, set_rule_text, set_timer,
)


def seed_rules(config: dict) -> None:
    """Program and arm the rules. Raises DeviceError if any step isn't confirmed."""
    timer = config["timer_seconds"]
    rules = build_rules(timer)

    # Long countdown first, so the router isn't cut while rules are changing
    commands = [set_timer(1, timer * 2)]
    for name in ("Rule2", "Rule3"):
        commands += [set_rule_text(name, rules[name]), set_rule_enabled(name, True)]
    # Start these now rather than waiting for the plug to reboot
    commands.append(set_timer(4, PLUG_RESTART_SECONDS, exact=False))
    commands.append(set_timer(2, 10))
    # Rule1 goes last: don't arm the switch until the checks that reset it are running
    commands += [set_rule_text("Rule1", rules["Rule1"]), set_rule_enabled("Rule1", True)]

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
