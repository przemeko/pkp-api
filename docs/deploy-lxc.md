# Proxmox LXC deployment

Production runs on a Debian 12 LXC with **uv** and **systemd**. Do not install Docker inside the LXC. Local Docker remains documented in [`README.md`](../README.md).

The service listens on `0.0.0.0:8000`. It is intended for a trusted LAN (the Inkplate client). Keep `PLK_API_KEY` out of git, shell history dumps, and logs.

## Recommended LXC

| Setting | Value |
| --- | --- |
| Template | Debian 12 |
| Unprivileged | Yes |
| CPU | 1 vCPU |
| RAM | 512 MB |
| Disk | 4 GB |
| Network | Static LAN IP, or a DHCP reservation |
| Start at boot | Yes |
| Features | `nesting=1` (needed for systemd in an unprivileged LXC) |

The container needs outbound HTTPS to GitHub, PyPI, `astral.sh`, and `https://pdp-api.plk-sa.pl`.

## One-time bootstrap

Run these commands as `root` inside the LXC.

Install packages (`tzdata` is required for `Europe/Warsaw`):

```bash
apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates tzdata
```

Install `uv` system-wide so both `root` and `pkp-api` can run `/usr/local/bin/uv`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL=/usr/local/bin sh
```

Create the service user and clone the repository:

```bash
useradd --system --user-group --home-dir /opt/pkp-api --no-create-home --shell /usr/sbin/nologin pkp-api
git clone https://github.com/przemeko/pkp-api.git /opt/pkp-api
chown -R pkp-api:pkp-api /opt/pkp-api
```

Install managed Python 3.12 under `/opt/uv-python`. The systemd unit sets `ProtectHome=true`, which hides `/root`, `/home`, and `/run/user`. If uv stored CPython in `/root/.local/share/uv/python` or a home directory, `/opt/pkp-api/.venv/bin/python` would break when the service starts.

```bash
install -d -o pkp-api -g pkp-api -m 755 /opt/uv-python
runuser -u pkp-api -- env \
  HOME=/opt/pkp-api \
  PATH=/usr/local/bin:/usr/bin:/bin \
  UV_PYTHON_INSTALL_DIR=/opt/uv-python \
  UV_CACHE_DIR=/opt/pkp-api/.cache/uv \
  /usr/local/bin/uv python install 3.12
```

Create `/etc/pkp-api.env` owned by `root:pkp-api` with mode `640` (readable by systemd and the `pkp-api` group, never world-readable). Replace the placeholder key before starting the service:

```bash
umask 027
cat >/etc/pkp-api.env <<'EOF'
PLK_API_KEY=replace-me
PLK_API_BASE_URL=https://pdp-api.plk-sa.pl
PLK_TIMEOUT_SECONDS=8.0
DEPARTURES_DEADLINE_SECONDS=8.0
FROM_STATION_ID=79632
TO_STATION_ID=80416
FROM_STATION_NAME=Staniątki
TO_STATION_NAME=Kraków Główny
PLK_LOG_DB_PATH=/var/lib/pkp-api/plk_logs.db
TIMETABLE_WATCH_TIMEOUT_SECONDS=20.0
TIMETABLE_MIN_DAILY_REMAINING=100
TIMETABLE_MIN_HOURLY_REMAINING=15
TIMETABLE_SIGNIFICANT_CHANGED=3
TIMETABLE_STALE_AFTER_HOURS=48
TIMETABLE_BASELINE_LOOKBACK_DAYS=14
EOF
chown root:pkp-api /etc/pkp-api.env
chmod 640 /etc/pkp-api.env
```

Deploy and enable the unit:

```bash
/opt/pkp-api/deploy/deploy.sh
systemctl enable pkp-api
```

`deploy.sh` pulls `main`, runs `uv sync --frozen --no-dev --python-preference only-managed` as `pkp-api` with `UV_PYTHON_INSTALL_DIR=/opt/uv-python`, installs `deploy/pkp-api.service`, restarts the unit, and checks `GET /health`. After a healthy restart it installs `deploy/pkp-api-timetable-watch.service` and `deploy/pkp-api-timetable-watch.timer`, then enables the daily 07:30 timer. The script does not start the oneshot watch job on every deploy. The script fails if `.venv/bin/python` does not resolve under `/opt/uv-python`.

## Day-2 operations

Redeploy after pushing to `main`:

```bash
ssh root@<lxc-ip> /opt/pkp-api/deploy/deploy.sh
```

Logs:

```bash
journalctl -u pkp-api -f
journalctl -u pkp-api -n 50 --no-pager | grep duration_ms
journalctl -u pkp-api -n 50 --no-pager | grep device_last_error
journalctl -u pkp-api -n 50 --no-pager | grep device_wake
journalctl -u pkp-api -n 50 --no-pager | grep slow_request
```

Every request line includes `duration_ms=`. After the Inkplate firmware that sends diagnostic headers is flashed, a successful wake may also log `device_wake=` and, after a recovered failure, `device_last_error=`. Rejected headers log `rejected` and never echo the raw value.

Status and verification:

```bash
systemctl status pkp-api
systemctl list-timers pkp-api-timetable-watch.timer
curl -sS http://<lxc-ip>:8000/health
curl -sS "http://<lxc-ip>:8000/api/v1/departures?limit=1"
curl -sS http://<lxc-ip>:8000/api/v1/timetable-changes
curl -sS http://<lxc-ip>:8000/api/v1/timetable-changes/next
```

Expected `/health` body: `{"status":"ok"}`. A missing or blank `PLK_API_KEY` still leaves `/health` at `200`; `/api/v1/departures` then returns `503` `{"error":"missing_api_key"}`.

The systemd unit sets `ProtectSystem=strict` and `StateDirectory=pkp-api`, which creates writable `/var/lib/pkp-api` owned by `pkp-api`. Upstream PLK calls are stored in `/var/lib/pkp-api/plk_logs.db` (`PLK_LOG_DB_PATH`). The same file holds timetable-watch snapshots and ready-to-serve change rows. `ExecStart` uses `--no-access-log` because the app already logs each request.

The timetable watch timer runs daily at 07:30 (`Persistent=true`). Logs and a manual run:

```bash
journalctl -u pkp-api-timetable-watch.service
systemctl start pkp-api-timetable-watch.service
```

Inspect stored changes:

```bash
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT kind, effective_date, valid_to, changed_count, significant, matches_official_correction, first_seen_at FROM timetable_changes ORDER BY effective_date, id;"
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT last_success_at, last_attempt_at, last_nonempty_date, official_status_json FROM timetable_watch_meta;"
```

Inspect recent upstream calls:

```bash
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT datetime(requested_at, 'unixepoch', 'localtime') AS requested_at, endpoint, http_status, hourly_remaining, daily_remaining, user_agent FROM plk_logs ORDER BY id DESC LIMIT 20;"
```

Hourly call counts and remaining quota:

```bash
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT requested_at/3600*3600 AS hour, COUNT(*), MIN(hourly_remaining) FROM plk_logs GROUP BY 1;"
```
