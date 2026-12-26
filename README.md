# Jaecoo Web

A self-hosted web dashboard and remote control for Omoda / Jaecoo cars, built around the Jaecoo 7 plug-in hybrid.
It runs on your own computer or server, and you use it from a browser or phone.

> **Unofficial.** This project isn't affiliated with or supported by Jaecoo, Omoda or Chery. It uses a
> reverse-engineered API that can change or stop working at any time. Use it only on your own car, at your own risk.

**Contents:** [Features](#features) · [What you need](#what-you-need) · [How to set it up](#how-to-set-it-up) ·
[Using it](#using-it) · [Settings](#settings) · [Run it 24/7 on Ubuntu](#run-it-247-on-ubuntu) ·
[Security and privacy](#security-and-privacy) · [Troubleshooting](#troubleshooting) · [Credits](#credits-and-licences)

## Features

- **Controls**: lock/unlock, boot, climate (temperature and duration), heat/cool-everything presets, defrosters, steering wheel and seat heat/vent, windows and sunroof, start/stop charging, charging schedule, theft alarm, flash lights, locate.
- **Live status**: battery %, EV, fuel and total range, fuel left and economy, odometer, charging power and time left, scheduled-charge and rapid-charger state, doors, windows, sunshade, lock, theft alarm, climate and all seat states, tyre pressures and temperatures, online state, location.
- **Warnings** the car reports: low tyre pressure on each wheel, low battery, low fuel, charge needed (shown at the top of Overview).
- **Raw data view** (Log tab): every field the cloud sends for your car, so you can see what else it reports.
- **Health tab**: every warning/fault/alarm flag the car sends, temperatures, a history of every state change (doors, lock, climate, flags), failed commands with Jaecoo's error-code meanings, push wake-ups, and an **explained parked-drain** view (battery lost while awake vs asleep, with likely causes: remote climate, 12 V top-ups, wake-ups, commands, cold).
- **Trip breakdown** (tap a trip in Stats): energy by speed band, electric vs engine, climate/electronics share (measured from stops), regeneration, peak draw, and a chart of battery %, speed and power. All labelled as estimates.
- **API explorer** (Health tab): runs every known read-only call (realtime, location, travel, theft alarm, charge schedule, charge depth, message inbox, vehicle list/spec, permissions, error codes, app env) with secrets and identifiers hidden, plus an SMS wake button.
- **Car messages** (Health tab): the official app's message centre (tyre, theft, update and dealer notices), read-only — it never marks messages as read.
- Commands answered "car busy" (A00082) are resent automatically for up to about 50 seconds. Sunroof tilt/vent is available (not tested on every car).
- **Stats** from its own telemetry log: trips (distance, electric vs petrol distance, kWh, efficiency, fuel), charging sessions (kWh added, peak kW), **battery drain while parked** (%/day), and distance per day. You can export a CSV.


## What you need

- Python 3.10 or newer, and git.
- A Jaecoo / Omoda app account with access to the car, and the 6-digit vehicle control PIN the official app asks for.
- **Preferably a second account.** If this server and the official app sign in with the same account, they log each
  other out. Create another account, give it access to the car from the official app (delegated access), and use
  that one here.

The default servers are the Europe/UK ones. Other regions need the region settings in `.env.example` changed.

## How to set it up

### 1. Get the code

```bash
git clone https://gitlab.com/YOUR-GROUP/YOUR-PROJECT.git jaecoo
cd jaecoo
```

### 2. Install it

Linux / macOS:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
```

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

### 3. Fill in `.env`

Open `.env` in a text editor and set these three:

| Setting | What to put |
|---|---|
| `JAECOO_EMAIL` | the email of the car account (the second one, if you made one) |
| `JAECOO_PIN` | the 6-digit vehicle control PIN |
| `WEB_PASSWORD` | a new, long, unique password for this web page (8 characters minimum). **It can unlock your car.** |

Leave `JAECOO_VIN` empty; it's found automatically.

### 4. Start it

```bash
.venv/bin/python run.py              # Linux / macOS
.venv\Scripts\python run.py          # Windows
```

### 5. Sign in

1. Open <http://127.0.0.1:8765> and enter your `WEB_PASSWORD`.
2. Go to **Account → Email me a code**.
3. Enter the code from the email. The car, its model and its climate range are then found automatically.

## Using it

| Tab | What it's for |
|---|---|
| Overview | battery, range, fuel, doors, tyres, climate, location and warnings |
| Controls | lock, climate, seats, windows, charging and alarm. These act on the real car, one at a time |
| Stats | trips, charging sessions, parked battery drain, CSV export |
| Health | warning flags, failed commands, state changes, car messages, API explorer |
| Log | everything the app did, and every raw field the car sends |
| Account | car sign-in, theme, web log-out |

To use it from a phone, put it behind Tailscale (below) or an HTTPS reverse proxy, open the address and choose
**Add to Home Screen**.

## Settings

All settings are environment variables or lines in `.env`. Restart the app after changing them.

| Setting | Default | Meaning |
|---|---|---|
| `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `8765` | where the web page listens |
| `BATTERY_KWH` | `18.3` | usable battery, used to turn % into kWh |
| `FUEL_TANK_L` | `60` | tank size in litres |
| `FUEL_UNIT` | `auto` | how the car reports fuel: `auto`, `percent` or `litres` |
| `DISTANCE_UNIT` | `mi` | `mi` or `km` |
| `POLL_PARKED_SECONDS` / `POLL_ACTIVE_SECONDS` | `300` / `60` | how often to read the cloud when parked / driving or charging |
| `POLL_ENABLED` / `MQTT_ENABLED` | `1` / `1` | turn polling or the push channel off with `0` |
| `JAECOO_DATA_DIR` | `~/.jaecoo_web` | where the sign-in token and database are kept |

## How data collection works

- The poller only **reads** from the cloud. It never sends a wake or a command, so it doesn't drain
  the 12V battery. It reads every `POLL_PARKED_SECONDS` (default 5 min) and every
  `POLL_ACTIVE_SECONDS` (60 s) while the car is driving or charging. When the MQTT push channel
  reports the car waking up or being plugged in, it reads straight away.
- The car only reports **real** battery % and odometer while the high-voltage system is on
  (driving, charging, or climate running). When parked, the cloud sends back an old snapshot
  (battery shows 0%). Those frames are flagged and left out of the stats.
- So **parked drain** is measured between the last reading before you park and the first reading
  after the car next wakes. If that first reading lands a few km into the next drive, the battery
  used for those km is estimated and subtracted.
- **Total range** is electric + petrol range. The car's own `cruiseRange` field isn't used: it repeats the
  petrol range in miles. While parked, the last real electric range is shown.
- **Fuel** arrives as a percentage on the Jaecoo 7. Litres are estimated from `FUEL_TANK_L` (default 60),
  in steps of about 0.6 L. Set `FUEL_UNIT=litres` if your car reports litres (the Omoda 9 does).
- **Electric vs petrol distance** comes from the car's electric-only odometer (`electricRange`).
- If sign-in fails, the app retries every minute, and says "expired" only after three failures in a
  row. Even then it keeps checking every 30 minutes.
- Logging only happens while the server is running. For complete history, run it 24/7 on an
  always-on machine (mini PC, NAS, Pi).
- **Full refresh** (Controls tab) turns the climate on for about a minute so you get live
  battery/odometer while parked. It's the only way to force a fresh reading, so it's a button
  and never automatic.


## Run it 24/7 on Ubuntu

`deploy/install.sh` sets the app up as a hardened systemd service (user `jaecoo`) on Ubuntu 22.04/24.04. It stays
bound to `127.0.0.1`, and `tailscale serve` publishes it on your private tailnet over HTTPS. Enable MagicDNS and
HTTPS certificates in the Tailscale admin console first.

| What | Where |
|---|---|
| code + venv | `/opt/jaecoo` (root-owned, read-only to the service) |
| data (token, DB, certs, session key) | `/var/lib/jaecoo` (mode 700, `jaecoo`) |
| config (the `.env` values) | `/etc/jaecoo/jaecoo.env` (mode 600, root) |

From your clone on the server:

```bash
sudo bash deploy/install.sh
sudo nano /etc/jaecoo/jaecoo.env          # JAECOO_EMAIL, JAECOO_PIN, WEB_PASSWORD; keep WEB_HOST=127.0.0.1
sudo systemctl restart jaecoo
sudo tailscale serve --bg --https=443 http://127.0.0.1:8765   # persistent, survives reboots
tailscale serve status                    # prints the https://<server>.<tailnet>.ts.net address
```

To stop publishing, run `sudo tailscale serve --https=443 off`.

Already running it on Windows? [`deploy/migrate.md`](deploy/migrate.md) moves your sign-in and history across.

**Update:** run `git pull` in your clone (or copy the new source over) and re-run `sudo bash deploy/install.sh`. It replaces the
code and venv packages, keeps data and config, and restarts the service.

**Logs:** `journalctl -u jaecoo -f`

**Backup:** everything that matters is in `/var/lib/jaecoo` (plus `/etc/jaecoo/jaecoo.env`):

```bash
sudo systemctl stop jaecoo
sudo tar -czf ~/jaecoo-backup-$(date +%F).tgz -C / var/lib/jaecoo etc/jaecoo
sudo systemctl start jaecoo
```

Stopping the service first gives you a consistent SQLite copy (the DB uses WAL). Alternatively,
leave it running and use `sudo sqlite3` (`apt install sqlite3`): `sudo sqlite3 /var/lib/jaecoo/jaecoo.db ".backup /root/jaecoo.db"`.

**Behind the proxy.** `tailscale serve` sends `X-Forwarded-For` (the tailnet client IP) and
`X-Forwarded-Proto: https`. `run.py` trusts these only from `127.0.0.1` (`TRUST_PROXY=1` and
`TRUSTED_PROXY_IPS=127.0.0.1` are the defaults). So the session cookie is marked `Secure`, and
the login rate limiter counts each device separately. A direct client can't spoof the headers.
The web password is still required. Tailscale's identity headers (`Tailscale-User-Login`) are
ignored. Set `TRUST_PROXY=0` to turn proxy-header handling off.


## Security and privacy

- The page can unlock the car, so `WEB_PASSWORD` is required. Failed logins are rate-limited, the session cookie is
  signed, HttpOnly and SameSite=Strict, and every API call that changes something needs a CSRF header.
- It listens on `127.0.0.1` by default. Don't port-forward it to the internet.
- The token, MQTT certificates, database and cookie key live in the data directory, never in the project folder.
- **The database holds your location history.** The CSV export, the Log tab's raw data and the API explorer can also
  include location. Check screenshots and logs before you post them in an issue.
- `.env`, tokens, databases and exports are git-ignored. Run `git status` before you commit anyway.
- The PIN is only used to get a command task ID. The core library stops after 2 wrong PINs, to avoid locking your account.
- The keys and certificate bundle in `vendor/omoda_core/`, and `CAR_SEED` in `app/car.py`, are constants from the
  official app, the same for everyone. They aren't anyone's personal credentials, but secret scanners may flag them.

## Limitations (backend, not this app)

- There's no remote charge-limit / target-SoC setting; set that on the car's screen.
- Remote engine start is refused by the backend (`A00084`).
- Climate and seat commands are refused while the car is switched on.
- Windows can only be opened or closed all together.
- No infotainment control at all (no sending destinations, media, volume or screen settings).
- Not available from the cloud: 12V battery voltage, outside temperature, service due, diagnostic trouble codes (only warning flags),
  trip or charging history (the dashboard builds its own history from what it logs).


## Troubleshooting

| Problem | Try |
|---|---|
| The app exits with "WEB_PASSWORD must be set" | set it in `.env` (8+ characters) and start again |
| You keep getting signed out | the official app is using the same account; use a second one (see [What you need](#what-you-need)) |
| Battery or odometer looks old | normal while parked; use **Full refresh** on Controls (runs the climate for about a minute) |
| A control is greyed out, or fails with `A00084` | Jaecoo doesn't allow that function on your car or account |
| "Car busy" (`A00082`) | it's retried automatically; wait a minute and try again |
| No vehicle found | check that the account can see the car in the official app |

## Layout

```
app/settings.py     .env config
app/core_bridge.py  loads vendor/omoda_core outside Home Assistant
app/car.py          session/OTP, reads, commands, MQTT, poller
app/permissions.py  adapts commands to the car's permission list (from omoda9-ha)
app/analysis.py     trip breakdown and parked-drain explanations (estimates, tested)
app/db.py           SQLite (samples + activity log)
app/stats.py        trips / charges / parked drain / daily distance (tested)
app/auth.py         web login
app/main.py         FastAPI routes
web/                single-page UI (Chart.js bundled in web/vendor/)
tests/              pytest
deploy/             Ubuntu installer, systemd unit, migration guide
vendor/omoda_core/  third-party protocol core (unmodified)
licenses/           licence of the ported command-routing code
```


Run the tests with `.venv/bin/python -m pytest -q` (Windows: `.venv\Scripts\python -m pytest -q`).

## Credits and licences

- `vendor/omoda_core/`: the protocol layer (sign-in, request signing, command catalogue, MQTT certificates) from
  [omoda-jaecoo-ha](https://github.com/chery-connect-ha/omoda-jaecoo-ha), unmodified, MIT
  ([licence](vendor/omoda_core/LICENSE), [version](vendor/omoda_core/UPSTREAM.txt)).
- `app/permissions.py`: ported from [omoda9-ha](https://github.com/chery-connect-ha/omoda9-ha), MIT
  ([licence](licenses/omoda9-ha-LICENSE)). It adapts commands to what Jaecoo allows on each car, as the official app does.
- `web/vendor/`: [Chart.js](https://www.chartjs.org/) 4.4.1, MIT ([licence](web/vendor/chart-LICENSE.md)).
