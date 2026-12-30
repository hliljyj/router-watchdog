# Router Watchdog

A dead man's switch for your home router. Automatically power-cycles your router when it becomes unresponsive, restoring internet connectivity without manual intervention.

## The Problem

Some routers (like BT Hubs) occasionally lose their DNS connection, causing your entire home network to go down. The router appears to be running but can't resolve domains — and the only fix is to restart it.

## The Solution

A Tasmota smart plug powers the router and acts as a **dead man's switch**. The plug does everything needed to recover on its own:

1. A countdown (32 minutes by default) runs on the plug
2. Every 5 minutes the plug pings `google.com`, which also tests DNS
3. A successful ping resets the countdown
4. If no ping succeeds before it runs out, the plug cuts power for 30 seconds, then turns it back on

A small service on an external server logs failed checks and restarts, and provides a dashboard. If that server or the MQTT broker goes down, the plug carries on as normal.

```
   HOME NETWORK                                 INTERNET

   ┌──────────────┐   ping every 5 min   ┌──────────────┐
   │ Tasmota plug │──────(via router)───▶│  google.com  │
   │              │                      └──────────────┘
   │  countdown   │   check results      ┌──────────────┐     ┌───────────────┐
   │  runs here   │◀────(via router)────▶│ MQTT broker  │◀───▶│ VPS: log and  │
   └──────┬───────┘   dashboard actions  └──────────────┘     │ dashboard     │
          │ power                                             └───────────────┘
          ▼
   ┌──────────────┐
   │    Router    │
   └──────────────┘
```

**Limits:** during a long ISP outage the router is restarted about every 64 minutes, because the plug can't tell that apart from a router fault. For DNS faults to be detected, the plug must use the router as its DNS server (the default with DHCP).

## Quick Start (Docker)

### 1. Configure

Copy the example env file and fill in your credentials:

```bash
cp .env.example .env
nano .env
```

```
BROKER=your-broker.hivemq.cloud
USERNAME=your_mqtt_user
PASSWORD=your_mqtt_password
DEVICE_TOPIC=tasmota_XXXXXX
TIMER_SECONDS=1920
DASHBOARD_PASSWORD=
```

Set `DASHBOARD_PASSWORD` to a long password of your own. It is asked for each time you use a dashboard button. If it is empty, the buttons are refused. Use letters and numbers only, as Docker can treat characters such as `$` and `#` specially. To change it, edit `.env` and recreate the container.

### 2. Start

```bash
docker compose up -d --build
```

### 3. Program the Plug

Open the dashboard at `http://localhost:5000` and click **Initialize Rules**. The port only accepts connections from the machine running Docker, so on a remote server use an SSH tunnel or an HTTPS proxy. Or run:

```bash
docker compose exec router-watchdog python3 seed_rule.py
```

Do this once, and again whenever an update changes the rules or you change `TIMER_SECONDS`.

> **Upgrading from a version that used cron:** do this straight after deploying. The server no longer sends pings, so until the new rules are on the plug nothing resets its countdown and it will restart the router.

> **Security:** the password protects the buttons, but anyone who can open the dashboard can read the logs, and the password is sent unencrypted unless you put HTTPS in front. Don't expose port 5000 to the internet without something in front of it that restricts access.

## Dashboard

| Button | What it does |
|--------|--------------|
| Initialize Rules | Programs the plug, confirms each rule was saved, and arms it |
| Check Now | Runs one check and shows the result |
| Restart Router | Power-cycles the router. Other actions are refused until the power is cut |
| Watchdog | Shows whether the plug is armed and its checks are running. Click to pause or resume |

These buttons ask for the password every time. **Refresh Logs** doesn't, as it changes nothing.

While paused, checks are still logged but the router is never restarted.

## Reading the Log

```bash
docker compose exec router-watchdog tail -n 50 /var/log/router-watchdog.log
```

| Message | Meaning |
|---------|---------|
| `CHECK FAILED - DNS lookup failed` | The plug is online but couldn't look up the name: a DNS fault |
| `CHECK FAILED - DNS OK, but no ping reply` | The name resolved but nothing answered: not a DNS fault |
| `DEVICE OFFLINE` | The plug lost contact with the MQTT broker |
| `PLUG REPORT - N check(s) failed` | Sent when the plug reconnects. Counts all failures since its last report, including any already logged. Lost if the plug itself restarts or loses power. If the plug reports more than once while the server is down, only the latest report is kept |
| `POWER OFF` / `ROUTER RESTARTED` | The router was power-cycled |
| `RESTART REQUESTED` | Someone used the dashboard button |

Failed checks, recoveries and restarts are also kept in `failed-checks.log`, shown in the dashboard's **Failed Checks** panel (latest 500 lines). Routine messages don't go there, so old failures aren't pushed out.

Both logs start a new file at 1 MB and keep the last 5 old ones (`.1` to `.5`), so each uses about 6 MB at most.

Successful checks aren't logged, apart from the first one and any that follow a failure.

## Files

| File | Purpose |
|------|---------|
| `config.py` | Shared configuration, the plug's rules, and MQTT utilities |
| `seed_rule.py` | Programs the rules into the plug |
| `ping.py` | Runs one check on demand |
| `monitor.py` | Logs failed checks, power events and restarts |
| `web.py` | Dashboard |
| `entrypoint.sh` | Starts the dashboard and monitor |
| `Dockerfile` | Container image |
| `docker-compose.yml` | Deployment config |
| `.env.example` | Template for credentials (copy to `.env`) |

## Deploy to VPS

### 1. Build Image Locally

```bash
cd router-watchdog
docker build -t router-watchdog:latest .
docker save -o router-watchdog.tar router-watchdog:latest
```

### 2. Copy to Server

```bash
ssh user@your-server "mkdir -p ~/router-watchdog"
scp router-watchdog.tar user@your-server:~/router-watchdog/
scp .env user@your-server:~/router-watchdog/
```

### 3. Run on Server

```bash
# SSH into your server
ssh user@your-server

# Load the image
docker load -i ~/router-watchdog/router-watchdog.tar

# Create logs folder
mkdir -p ~/router-watchdog/logs

# Run the container
docker run -d \
  --name router-watchdog \
  --restart unless-stopped \
  --env-file ~/router-watchdog/.env \
  -p 127.0.0.1:5000:5000 \
  -v ~/router-watchdog/logs:/var/log \
  router-watchdog:latest
```

### 4. Program the Plug

```bash
docker exec router-watchdog python3 seed_rule.py
```

### 5. Verify

```bash
# Check container is running
docker ps

# Check logs
tail ~/router-watchdog/logs/router-watchdog.log
```

## Manual Setup (Without Docker)

```bash
# Install
pip install -r requirements.txt

# Load settings, and log somewhere writable
set -a; . ./.env; set +a
export LOG_FILE=./router-watchdog.log

# Program the plug
python3 seed_rule.py

# Run the monitor (optional, for logging)
python3 monitor.py
```

## How the Tasmota Rules Work

```
Rule1  ON Rules#Timer=1 DO Backlog RuleTimer2 120; RuleTimer3 30; Power Off ENDON

Rule2  ON System#Init DO Backlog Power On; RuleTimer1 900 ENDON
       ON Ping#google.com#Success>0 DO RuleTimer1 1920 ENDON
       ON Rules#Timer=3 DO Backlog Power On; RuleTimer1 3840 ENDON

Rule3  ON System#Init DO Backlog RuleTimer2 60; RuleTimer4 1728000 ENDON
       ON Rules#Timer=4 DO Restart 1 ENDON
       ON Rules#Timer=2 DO Backlog RuleTimer2 300; Ping4 google.com ENDON
       ON Ping#google.com#Success==0 DO Add1 1 ENDON
       ON Var1#State>999 DO Var1 0 ENDON
       ON Mqtt#Connected DO Backlog Publish2 stat/%topic%/WATCHDOG %var1%; Var1 0 ENDON
```

- **Rule1** is the dead man's switch. It holds off checks for 2 minutes, starts a 30-second timer and cuts the power. Pausing turns off only this rule.
- **Rule2** resets the countdown when a ping succeeds, and turns the router back on after 30 seconds. It then allows twice as long before another restart. When the plug starts up, it turns the router on and uses a 15-minute countdown until a check succeeds. That is shorter than the time Tasmota takes to restart itself when it can't join the Wi-Fi, which would otherwise keep resetting the countdown.
- **Rule3** pings every 5 minutes, counts failures in `Var1`, and reports the count when the plug reconnects, then starts again from 0. The count also goes back to 0 if it passes 999. It also restarts the plug itself every 20 days, which leaves the router on (see below).

The rules use all three Tasmota rule slots, `RuleTimer1` to `RuleTimer4`, and `Var1`. They need firmware that includes the `Ping` command.

### Why the plug restarts itself every 20 days

Tasmota's clock starts again from 0 after 49.7 days of continuous running. Versions that support expressions in rules (on by default in recent releases) can't set a countdown past that point, so it would end early and restart the router even though nothing is wrong. Restarting the plug first avoids this.

Only the plug's own computer restarts. The router stays on, checks resume after a minute, and the log shows `DEVICE OFFLINE` and `DEVICE ONLINE` a few seconds apart. The 15-minute start-up countdown applies until a check succeeds, so if the internet happens to be down at that moment, the router may be restarted sooner than usual.

If the plug has already been running for more than 29 days when you click **Initialize Rules**, enter `Restart 1` in its console once. Otherwise one unnecessary router restart can still happen when the clock wraps. `Status 11` shows the uptime.

## License

MIT
