# Device error diagnostics — Cursor implementation plan

This document is the executable specification for making Inkplate 2 connection failures visible in the API logs. Implement it as written.

It extends the live request log in `app/main.py`, the departures upstream path in `app/plk_client.py`, and the Inkplate 2 client in `firmware/src/*`. The current code on `main` is the baseline. Related contracts stay in [`docs/api-plan.md`](api-plan.md) and [`docs/firmware-plan.md`](firmware-plan.md).

This planning change is docs only. Application code, firmware, tests, `.env.example`, `docs/api-plan.md`, `docs/firmware-plan.md`, `docs/deploy-lxc.md`, and `README.md` are updated in the later implementation change.

Owner addition after merge: the error screen shows the raw HTTPClient code together with its symbolic name (`-11 READ_TIMEOUT`). `X-Device-Last-Error` keeps the numeric `c=` code only. Details are in §8.

---

## 1. Goal & scope

When the panel shows `BLAD POLACZENIA`, the owner currently finds nothing useful in `journalctl -u pkp-api`. After this change, the next wake that reaches the API carries the previous failure in one compact header, every request log line includes `duration_ms`, and the API finishes (success or `503`) before the device HTTP read timeout.

Hard scope:

- Route stays Staniątki → Kraków Główny. Firmware still calls `GET /api/v1/departures?limit=2`.
- No new HTTP route. No new SQLite table. No departures cache. No `stale` field.
- Keep the codebase flat. Header parse/sanitize lives in `app/main.py` next to the existing request-log helpers. RTC last-error state lives next to the existing `RTC_DATA_ATTR` hash in `firmware/src/main.cpp`. Host-testable formatters live in `firmware/src/api_client.*`.
- The last-error header is optional. An older firmware that sends no device headers still gets the same JSON contract.
- Headers never contain the Wi-Fi SSID, Wi-Fi password, `PLK_API_KEY`, MAC address, or any other secret or personal data.
- Never log `PLK_API_KEY`. Never echo a rejected raw header value into the log.

Out of scope: see §13.

---

## 2. Why the owner currently sees nothing

Verified against current `main`:

1. **Firmware logs only to `Serial`.** `firmware/src/main.cpp` prints `WiFi timeout` and `parse/fetch failed: ...` at 115200 baud. On battery with USB unplugged those lines never leave the board.
2. **Wi-Fi timeout and TCP connect failure never open an HTTP request.** `connect_wifi()` gives up after `WIFI_CONNECT_TIMEOUT_MS` (15000). `http.GET()` returning a negative HTTPClient code never reaches uvicorn, so the request-log middleware never runs.
3. **`HTTP timeout` also covers a read timeout after TCP succeeded.** `HTTP_READ_TIMEOUT_MS` is 10000. `http.setTimeout(10000)` applies to `GET()`. `read_http_body` has a second 10 s loop. If the API is still waiting on PKP PLK, the device draws `BLAD POLACZENIA` / `HTTP timeout retry 5 min` and sleeps. The API later finishes and logs a normal `200` or `503` line with **no duration**, so the line looks healthy.
4. **Negative HTTPClient codes are discarded.** On `http.begin` failure or `GET()` `<= 0`, `set_fetch_error(..., 0, ...)` stores `http_status = 0` and reason `HTTP timeout`. Codes such as `-1` (`HTTPC_ERROR_CONNECTION_REFUSED`) and `-11` (`HTTPC_ERROR_READ_TIMEOUT`) never reach the screen, the content hash, or any log.
5. **The request-log middleware has no duration.** `log_request` in `app/main.py` writes `METHOD path status ip=... user_agent=...` only. A 9 s departures call and a 200 ms call look the same.

`plk_logs` stores upstream PLK HTTP responses. Timeouts and connection errors produce no PLK HTTP response, so they insert no row (`docs/api-plan.md` §10). That table cannot explain a device-side Wi-Fi or TCP failure.

---

## 3. Worst-case `/api/v1/departures` latency (current `main`)

`fetch_upstream` in `app/plk_client.py`:

- Builds one `httpx.AsyncClient` with `timeout=httpx.Timeout(PLK_TIMEOUT_SECONDS)` and default `PLK_TIMEOUT_SECONDS=8.0`.
- Runs `fetch_schedules` and `fetch_operations` concurrently with `asyncio.gather`.
- `fetch_schedules` is **one** `GET /api/v1/schedules`.
- `fetch_operations` pages **sequentially**. Current code uses `pageSize=1000` and a hard cap of **10** pages. It follows `pagination.hasNextPage` until false, or fails at the cap.

There is **no overall deadline**. Each upstream GET can consume a full `PLK_TIMEOUT_SECONDS`.

Worst-case upstream time on current `main`:

```
schedules:     1 sequential call     →  1 × 8.0 s
operations:   10 sequential pages    → 10 × 8.0 s
gather:       max(schedules, operations)
worst case:   10 × 8.0 s = 80.0 s
```

Typical live traffic is one schedules call plus one operations page, in parallel, usually well under 8 s. The 80 s figure is the timeout ceiling the device can hit when PLK is slow or pagination runs long.

Device budget on current `main`, after Wi-Fi is up:

| Step | Budget |
| --- | --- |
| TCP connect (`HTTP_CONNECT_TIMEOUT_MS`) | 4000 ms, plus one connect retry |
| `HTTPClient::GET()` (`HTTP_READ_TIMEOUT_MS`) | 10000 ms |
| `read_http_body` second loop | another 10000 ms |

A departures handler that runs longer than about 10 s makes the device give up with `HTTP timeout` even though the API will later log `200` or `503`. `10000 ms < 80000 ms`, so the current budgets are inconsistent.

`httpx.Timeout(8.0)` is also a **per-phase** timeout (connect, read, write, pool). A single call can exceed 8.0 s of wall clock if connect and read each consume most of their phase budget. The overall deadline in §6 is wall-clock and covers that case too.

---

## 4. Locked decisions

| Topic | Decision |
| --- | --- |
| Transport | Optional request headers on the existing `GET /api/v1/departures`. No new route. No JSON field. |
| Persistence of last failure | `RTC_DATA_ATTR` on the ESP32. Survives deep sleep. Lost on power cycle / reset, which is acceptable. |
| API storage | Request log only (`journalctl`). **No new SQLite table.** The failure is delivered on the next successful TCP session; a table would add a writer, retention, and a reader for a single-board LAN client. |
| Always-on wake telemetry | **Yes.** One extra compact header on every departures GET after Wi-Fi is up. `WiFi.RSSI()` and the already-measured connect time cost no extra radio wake. They show whether a slow or failed path is weak signal even when no last-error is pending. |
| Timeout budget | **Cap API wall clock.** Do **not** raise the device read timeout to cover the current 80 s ceiling. Battery: a failed or slow wake must not keep Wi-Fi up for tens of seconds. |
| Deadline status | Keep `503` `{"error":"upstream_unavailable"}`. Firmware already maps every non-2xx to `BLAD API <status>`. A new `504` body is unnecessary. |
| Slow-request WARNING | **Yes.** One WARNING when `duration_ms` exceeds the device read timeout. Cheap, no new layer, catches a future budget regression. |
| Raw HTTPClient code | Keep the negative code. Put `<code> <NAME>` on the error screen, the code in the content hash, and the numeric code in the last-error header. |
| Clear last-error | After a **usable** departures response: HTTP 2xx **and** JSON parse success. A 2xx body that fails parse is still a failure the next wake must report. |
| Header secrets | Integers and short ASCII tokens only. No SSID, password, URL, or API key. |
| Rollout | API first (headers optional, `duration_ms` always). Firmware second. |

### 4.1 Why cap the API instead of raising the device timeout

Raising `HTTP_READ_TIMEOUT_MS` above 80 s would make a slow PLK day keep the ESP32 radio on for more than a minute per wake. Error wakes already retry every `SLEEP_ERROR_S` (300 s). A 15–21 s panel refresh is already the expensive part of a changed frame; an 80 s HTTP wait would dominate battery.

Capping the API at 8.0 s keeps the existing device 10 s read timeout, leaves about 2 s of LAN margin, and turns a too-slow upstream into `BLAD API 503`, which **does** produce an API log line. Typical successful departures stay well under 8 s, so the happy path does not change.

### 4.2 Why always-on wake telemetry is worth the header

The last-error header is absent on a healthy wake. RSSI and `wifi_ms` of the **current** wake still explain a later `duration_ms` spike or a sudden `-11` after a weak reconnect. Cost: one `WiFi.RSSI()` call, one integer already known from the connect loop, one RTC increment, and about 40 header bytes. No extra HTTP request and no extra wake.

Do **not** send current RSSI inside the last-error header. Last-error `rssi` is the RSSI **at failure**. Current RSSI belongs on `X-Device-Wake`.

---

## 5. Timeout budget (locked numbers)

| Constant | Value | Where |
| --- | --- | --- |
| `PLK_TIMEOUT_SECONDS` | `8.0` (unchanged default) | Per upstream GET, existing env var. |
| `DEPARTURES_DEADLINE_SECONDS` | `8.0` | **New** env var. Wall-clock cap around `fetch_upstream` only. |
| Device `HTTP_READ_TIMEOUT_MS` | `10000` (unchanged) | Firmware. Must stay **greater** than the API deadline plus LAN margin. |
| Device `HTTP_CONNECT_TIMEOUT_MS` | `4000` (unchanged) | TCP connect. Not part of the 10 s read timeout. |
| Slow WARNING threshold | `duration_ms > 10000` | Matches the device read timeout. |
| Worst-case API latency after this change | **8.0 s** of upstream wait, then `503`, plus a few milliseconds of JSON / SQLite countdown read. | |

Rules:

- Wrap `fetch_upstream(...)` in `asyncio.wait_for(..., timeout=settings.departures_deadline_seconds)`.
- On `TimeoutError`, return `503` `{"error":"upstream_unavailable"}`. Same body as any other upstream failure. Do not leak the deadline value.
- The per-call `PLK_TIMEOUT_SECONDS` stays. A single hung call still cannot outlive the overall 8.0 s deadline.
- If an operator sets `PLK_TIMEOUT_SECONDS` above `DEPARTURES_DEADLINE_SECONDS`, the deadline wins.
- Countdown SELECT and payload build stay **outside** the deadline. They are local and must not turn a live train list into `503`. They still count toward `duration_ms`.
- Do not change operations `pageSize` or the 10-page cap in this change. The deadline already stops a long pagination run.
- Do not raise `HTTP_READ_TIMEOUT_MS`. After the API cap, 10 s is already greater than worst-case API latency.

`.env.example` and the LXC env template gain:

```
DEPARTURES_DEADLINE_SECONDS=8.0
```

Missing or blank uses `8.0`. A non-float value fails process start the same way a bad `PLK_TIMEOUT_SECONDS` does today.

---

## 6. API request log

### 6.1 `duration_ms`

Measure with `time.perf_counter()` at the start of `log_request`, before `call_next`. In `finally`, `duration_ms = int((perf_counter() - start) * 1000)`. Integer milliseconds. Always present, including `/health`.

Keep the existing sanitizers for path, IP, and User-Agent.

### 6.2 Log line format

Healthy request, no device headers (curl, browser, older firmware):

```
GET /api/v1/departures?limit=2 200 ip=192.168.1.60 user_agent=curl/8.5.0 duration_ms=842
```

Inkplate wake with telemetry and a pending last error:

```
GET /api/v1/departures?limit=2 200 ip=192.168.1.60 user_agent=Inkplate2/1.0 duration_ms=1842 device_wake=rssi=-68;wifi_ms=2100;boot=17 device_last_error=k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3
```

Rules:

- Prefix is unchanged: `METHOD path status ip=... user_agent=...`, then `duration_ms=...`.
- Append `device_wake=` only when `X-Device-Wake` is present **and** accepted.
- Append `device_last_error=` only when `X-Device-Last-Error` is present **and** accepted.
- If a device header is present and rejected, append `device_wake=rejected` or `device_last_error=rejected`. Do **not** log the raw value.
- Omit a field entirely when the header is absent. Do not write `device_wake=-`.
- `/health` and timetable-changes lines also get `duration_ms`. They will not carry device headers in normal operation; if a client sends them anyway, apply the same parse rules.

Existing tests that assert `"GET /api/v1/departures?limit=3 200"` and `user_agent=...` still pass because those substrings remain. Tests that compare the full line must allow the new `duration_ms=` suffix.

### 6.3 Slow-request WARNING

After the INFO line, if `duration_ms > 10000`:

```
slow_request duration_ms=12345 method=GET path=/api/v1/departures?limit=2 status=200
```

Sanitize `path` with the existing helper. Do not include headers, query secrets, or the API key. Threshold is the integer `10000`, matching `HTTP_READ_TIMEOUT_MS`. Do not fail the request. Do not add an env var for the threshold in this change.

A correctly capped departures handler should stay under 10000 ms. A WARNING means the budget was missed (deadline not applied, process stall, or a non-departures path).

### 6.4 Header sanitization

Apply to `X-Device-Wake` and `X-Device-Last-Error` independently.

1. Missing header → omit the log field.
2. Replace `\r` and `\n` with space **before** any other check, same as `_sanitize_log_value`. If the original value contained CR or LF, reject. This blocks log injection even if a later parser is buggy.
3. Strip surrounding spaces. Empty after strip → reject.
4. Length cap **before** parse: `X-Device-Wake` max **64** bytes; `X-Device-Last-Error` max **96** bytes. Longer → reject.
5. Allowed bytes: `A–Z a–z 0–9 = ; . _ + -`. Any other byte → reject. This keeps spaces, quotes, and control characters out of the log line.
6. Parse `key=value` pairs separated by `;`. Unknown keys are ignored. Duplicate keys: last wins. A pair without `=` → reject.
7. Re-serialize accepted pairs in the canonical key order in §7, using only parsed integers and the allowed `k` token. Log that canonical string, never the raw header.

Integer rules:

| Key | Type | Accept |
| --- | --- | --- |
| `rssi` | int | `-120..0` |
| `wifi_ms` | int | `0..60000` |
| `boot` | int | `0..65535` |
| `c` | int | `-99..599` (HTTPClient negatives and HTTP statuses) |
| `s` | int | `0..599` |
| `n` | int | `1..65535` |
| `k` | token | exactly `wifi`, `http`, `json`, or `api` |

`X-Device-Wake` requires `rssi`, `wifi_ms`, and `boot`. `X-Device-Last-Error` requires `k`, `c`, `s`, `rssi`, `wifi_ms`, and `n`. A missing required key → reject.

Rejected headers do **not** change the HTTP status or body. Departures still returns the live payload or the existing error.

---

## 7. Firmware headers

Send both headers only on the departures GET, after Wi-Fi is connected. `http.addHeader(...)` before `GET()`. User-Agent stays `Inkplate2/1.0`.

### 7.1 Always-on `X-Device-Wake`

Canonical form, keys in this order, no spaces:

```
rssi=-68;wifi_ms=2100;boot=17
```

| Key | Meaning |
| --- | --- |
| `rssi` | `WiFi.RSSI()` after connect. Integer dBm, typically `-30..-90`. |
| `wifi_ms` | Milliseconds spent in `connect_wifi()` on **this** wake, `0..60000`. |
| `boot` | RTC wake counter. Starts at `0` on cold boot / power loss, increments once per `setup()` after RTC init, wraps at 65535. Deep sleep keeps the value. |

Max formatted length is well under 64 bytes (`rssi=-120;wifi_ms=60000;boot=65535` is 35 chars).

### 7.2 Pending `X-Device-Last-Error`

Send only when `last_error_pending == 1`. Canonical form:

```
k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3
```

| Key | Meaning |
| --- | --- |
| `k` | `wifi`, `http`, `json`, or `api`. Maps from `ERROR_KIND_*`. |
| `c` | Raw HTTPClient code when `k=http` (`-1`, `-11`, …). `0` when the failure was not an HTTPClient return (Wi-Fi timeout, JSON, API status). |
| `s` | HTTP status when the server answered (`503`, `200` on a body-read timeout). `0` when no status was received. |
| `rssi` | RSSI at failure if Wi-Fi was connected, else `0`. |
| `wifi_ms` | Wi-Fi connect time of the **failed** wake. |
| `n` | Consecutive failed wakes, including the stored failure. First failure is `1`. |

Example Wi-Fi timeout (never reached the API):

```
k=wifi;c=0;s=0;rssi=0;wifi_ms=15000;n=1
```

Example API `503`:

```
k=api;c=0;s=503;rssi=-64;wifi_ms=1800;n=2
```

Max formatted length stays under 96 bytes.

Do not add `boot` to the last-error header. Current `boot` is already on `X-Device-Wake`. Do not add uptime: `millis()` after deep sleep starts near zero every wake, so it does not identify the failed cycle.

Do **not** add the HTTPClient symbolic name to `X-Device-Last-Error`. The longest canonical value with max accepted integers is `k=http;c=-99;s=599;rssi=-120;wifi_ms=60000;n=65535` (51 bytes). Adding `;name=SEND_PAYLOAD_FAILED` would still fit the 96-byte cap, but the parser ignores unknown keys, the numeric `c=` value already identifies the failure, and the panel is where the owner reads the name. Keep the header numeric.

### 7.2.1 HTTPClient names

`httpc_error_name(int code)` is a pure host-compilable function. Names match ESP32 Arduino `HTTPClient.h` (`HTTPC_ERROR_*`) with the prefix stripped for the 212 px panel:

| Code | Screen name |
| --- | --- |
| `-1` | `CONNECTION_REFUSED` |
| `-2` | `SEND_HEADER_FAILED` |
| `-3` | `SEND_PAYLOAD_FAILED` |
| `-4` | `NOT_CONNECTED` |
| `-5` | `CONNECTION_LOST` |
| `-6` | `NO_STREAM` |
| `-7` | `NO_HTTP_SERVER` |
| `-8` | `TOO_LESS_RAM` |
| `-9` | `ENCODING` |
| `-10` | `STREAM_WRITE` |
| `-11` | `READ_TIMEOUT` |
| any other | `UNKNOWN` |

### 7.3 RTC state

Keep the existing hash fields. Add:

```cpp
RTC_DATA_ATTR uint8_t last_error_pending = 0;
RTC_DATA_ATTR uint8_t last_error_kind = 0;
RTC_DATA_ATTR int16_t last_error_code = 0;
RTC_DATA_ATTR int16_t last_error_http_status = 0;
RTC_DATA_ATTR int16_t last_error_rssi = 0;
RTC_DATA_ATTR uint16_t last_error_wifi_ms = 0;
RTC_DATA_ATTR uint16_t last_error_count = 0;
RTC_DATA_ATTR uint16_t wake_boot_count = 0;
```

On cold boot the zeros mean “no pending error”. Increment `wake_boot_count` once per `setup()`.

State transitions:

1. **Fail → store.** Set `last_error_pending = 1`, copy kind / code / status / rssi / wifi_ms from this wake, increment `last_error_count` (clamp at 65535).
2. **Fail → fail.** The next wake that reaches the API sends the **previously stored** header, then overwrites RTC with the new failure and increments `n`.
3. **Fail → success.** The successful GET sends the pending header, then clears pending, kind, code, status, rssi, wifi_ms, and count to `0`. `wake_boot_count` is **not** cleared.
4. **Success → success.** No last-error header. Wake header still sent.
5. **Wi-Fi fail.** Store `k=wifi` and sleep. No header can be sent until a later wake connects.

A GET that reaches the API and then returns `503` still delivered the previous last-error header. The API logs it on that `503` line. Firmware then stores the new `k=api` failure for the following wake.

### 7.4 Host-compilable helpers

Keep formatters and the RTC transition helpers free of `WiFi.h`, `HTTPClient.h`, and `Inkplate.h`, same pattern as parse / hash:

```cpp
struct DeviceWakeInfo {
    int rssi;
    unsigned wifi_ms;
    unsigned boot;
};

struct DeviceLastError {
    uint8_t pending;
    uint8_t kind;
    int code;
    int http_status;
    int rssi;
    unsigned wifi_ms;
    unsigned count;
};

void format_device_wake_header(const DeviceWakeInfo *info, char *out, size_t out_size);
void format_device_last_error_header(const DeviceLastError *err, char *out, size_t out_size);
void device_last_error_store_failure(DeviceLastError *err, uint8_t kind, int code,
                                     int http_status, int rssi, unsigned wifi_ms);
void device_last_error_clear(DeviceLastError *err);
```

`format_device_last_error_header` writes an empty string when `pending != 1`. Arduino `fetch_departures` copies RTC into these structs, formats, and sets headers. Native tests call the helpers directly.

Map `ERROR_KIND_WIFI/HTTP/JSON/API` to `wifi/http/json/api` inside the formatter.

---

## 8. Firmware error screen, raw HTTPClient code, hash

### 8.1 Keep the raw code

HTTPClient negative codes used by this firmware (ESP32 Arduino `HTTPClient.h`):

| Code | Name |
| --- | --- |
| `-1` | `HTTPC_ERROR_CONNECTION_REFUSED` |
| `-2` | `HTTPC_ERROR_SEND_HEADER_FAILED` |
| `-3` | `HTTPC_ERROR_SEND_PAYLOAD_FAILED` |
| `-4` | `HTTPC_ERROR_NOT_CONNECTED` |
| `-5` | `HTTPC_ERROR_CONNECTION_LOST` |
| `-6` | `HTTPC_ERROR_NO_STREAM` |
| `-7` | `HTTPC_ERROR_NO_HTTP_SERVER` |
| `-8` | `HTTPC_ERROR_TOO_LESS_RAM` |
| `-9` | `HTTPC_ERROR_ENCODING` |
| `-10` | `HTTPC_ERROR_STREAM_WRITE` |
| `-11` | `HTTPC_ERROR_READ_TIMEOUT` |

The panel and `httpc_error_name` use the suffix only (`READ_TIMEOUT`), not the `HTTPC_ERROR_` prefix. See §7.2.1.

On `http.begin` failure or `GET()` `<= 0`:

- `error_kind = ERROR_KIND_HTTP`
- `http_status` stays the HTTP status when `GET()` returned `> 0`; otherwise store the **raw negative code** (or `0` if `begin` failed without a GET code)
- `log_reason` becomes `HTTP -11` (or `HTTP 0` for begin failure)
- line 1 stays `BLAD POLACZENIA`
- the detail string is `<code> <NAME>`, for example `-11 READ_TIMEOUT` or `0 UNKNOWN`

Body-read timeout after a positive status keeps `http_status` as that status (today: `200`) and uses line 2 `HTTP timeout retry 5 min`. That path already kept the status; do not replace it with `-11`.

Wi-Fi timeout uses detail `WIFI_TIMEOUT`. API / JSON lines stay as today (`BLAD API <status>` and the existing reason + `retry 5 min`).

Panel width is 212 px. Default font at size 1 is 6 px per character, so one line holds at most **35** characters. Cursor x is 2.

Connection-error layout (ASCII only):

- Line 1 at `(2, 28)`, size 2, red: `BLAD POLACZENIA`
- If `strlen("<detail> retry 5 min") <= 35`: line 2 at `(2, 52)`, size 1, black: `<detail> retry 5 min`. Examples: `-11 READ_TIMEOUT retry 5 min` (28 chars), `-1 CONNECTION_REFUSED retry 5 min` (33 chars), `WIFI_TIMEOUT retry 5 min` (24 chars).
- If the combined line would exceed 35 chars: line 2 at `(2, 52)` is `<detail>` alone, and line 3 at `(2, 68)` is `retry 5 min`.

`FetchResult.http_status` is already `int`, so a negative code fits. `content_hash_error` already hashes `http_status`. After this change, `-1` and `-11` hash differently, so the panel redraws when the failure code changes. Repeated identical `-11` still skips `display.display()`.

`BLAD POLACZENIA` at size 2 is 16 × 12 = 192 px and still fits.

Success-screen hash is unchanged. Error hash changes only because `http_status` now carries the raw code instead of `0`.

### 8.2 `fetch_departures` signature

Pass wake telemetry and the pending last-error into the Arduino fetch so it can set headers. Keep parse / hash / sleep helpers host-compilable. Native tests do not call `HTTPClient`.

`connect_wifi()` must return the elapsed milliseconds to the caller (success or timeout) so both headers can fill `wifi_ms`.

---

## 9. Tests

### 9.1 API integration tests

Extend `tests/test_request_logging.py`. Keep existing assertions. Stub PKP PLK only when the case hits `/api/v1/departures`. `PLK_API_KEY=test-key`. Assert the key never appears in logs.

Required cases:

1. **`duration_ms` present.** `GET /health` log line contains `duration_ms=` followed by an integer `>= 0`.
2. **Departures success logs duration.** Stubbed upstream, `200`, line contains `duration_ms=`.
3. **Wake header accepted.** Send `X-Device-Wake: rssi=-68;wifi_ms=2100;boot=17`. Log contains `device_wake=rssi=-68;wifi_ms=2100;boot=17`. Status and body unchanged.
4. **Last-error header accepted.** Send `X-Device-Last-Error: k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3`. Log contains that canonical `device_last_error=` value.
5. **Both headers together.** Both canonical fields appear on one line.
6. **Unknown keys ignored.** `rssi=-68;wifi_ms=2100;boot=17;foo=1` still accepts and logs the canonical three keys.
7. **Oversized wake header.** 65+ bytes → `device_wake=rejected`, raw value absent from the log, HTTP still `200` on `/health`.
8. **Oversized last-error header.** 97+ bytes → `device_last_error=rejected`, raw value absent.
9. **CR/LF injection.** Header value containing `\n` or `\r` (or the sanitized space form that originally had a newline) → `rejected`. Log line stays one line. Raw payload absent.
10. **Disallowed bytes.** Space, quote, or `=` smuggling such as `rssi=-68 wifi_ms=1` → `rejected`.
11. **Out-of-range int.** `rssi=12` or `n=0` → `rejected`.
12. **Bad `k`.** `k=ssid;c=0;s=0;rssi=0;wifi_ms=1;n=1` → `rejected`. The token `ssid` must not appear in the log.
13. **Missing header.** No `device_wake=` and no `device_last_error=` on the line.
14. **Slow WARNING.** Monkeypatch the departures handler or `perf_counter` so duration exceeds 10000 ms. Assert one WARNING `slow_request` with `duration_ms=` and the path. The HTTP response is still whatever the handler returned.
15. **Deadline.** Stub schedules or operations to sleep longer than `DEPARTURES_DEADLINE_SECONDS` (set the env var to a small value such as `0.2` in that test). Expect `503` `{"error":"upstream_unavailable"}` and a request log line with `duration_ms` near the deadline, well under 10000. Existing upstream-timeout tests still return the same `503` body.
16. **Existing request-log tests stay green.** First-hop `X-Forwarded-For`, missing User-Agent, IP present.

Also add a unit-less integration check that a deadline `503` still writes `duration_ms`.

Do not add SQLite tables. Do not assert on `plk_logs` for this feature.

### 9.2 Native firmware tests

Extend `firmware/test/test_parser/test_main.cpp`. `pio test -e native` must cover the existing cases plus:

Header formatting:

- Wake `rssi=-68`, `wifi_ms=2100`, `boot=17` → `rssi=-68;wifi_ms=2100;boot=17`
- Last-error pending HTTP `-11` → `k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3`
- Last-error Wi-Fi → `k=wifi;c=0;s=0;rssi=0;wifi_ms=15000;n=1`
- Last-error API `503` → `k=api;c=0;s=503;...`
- `pending != 1` → empty last-error string
- Formatted wake length `<= 64` and last-error length `<= 96` for the max accepted integers

RTC transitions (operate on `DeviceLastError`, no Arduino RTC):

- Start cleared. Store HTTP `-11`. `pending=1`, `n=1`, header formats.
- Store a second failure (Wi-Fi). `n=2`, header shows the **new** stored values.
- Clear after success. `pending=0`, `n=0`, formatter returns empty.
- Fail → fail → success leaves the struct cleared.

Hash / screen:

- `content_hash_error(ERROR_KIND_HTTP, -11)` differs from `content_hash_error(ERROR_KIND_HTTP, -1)`
- `content_hash_error(ERROR_KIND_HTTP, -11)` differs from `content_hash_error(ERROR_KIND_HTTP, 0)`
- Repeated identical `-11` still skips refresh under the existing `should_refresh_panel` rules
- Existing `503` vs `502` error-hash test stays
- `httpc_error_name` maps `-1..-11` to the §7.2.1 names and any other code to `UNKNOWN`
- `-11 READ_TIMEOUT`, `-1 CONNECTION_REFUSED`, and `WIFI_TIMEOUT` keep `retry 5 min` on the same line; a detail that would exceed 35 chars splits `retry 5 min` onto line 3

Then `pio run -e inkplate2` must build.

---

## 10. Files the implementation change touches

| Path | Change |
| --- | --- |
| `app/config.py` | Read `DEPARTURES_DEADLINE_SECONDS`, default `8.0`. |
| `app/main.py` | `duration_ms` in `log_request`. Parse/sanitize the two optional headers. WARNING when `duration_ms > 10000`. `asyncio.wait_for` around `fetch_upstream`. |
| `app/plk_client.py` | No pagination change. Deadline is applied by the caller. |
| `tests/test_request_logging.py` | Cases in §9.1. |
| `tests/test_api.py` | Deadline `503` if that file already owns upstream-error cases; otherwise keep them in the logging test file. Existing train assertions stay. |
| `.env.example` | `DEPARTURES_DEADLINE_SECONDS=8.0`. |
| `firmware/include/config.h` | Header length caps `DEVICE_WAKE_HEADER_MAX=64`, `DEVICE_LAST_ERROR_HEADER_MAX=96`. Timeouts unchanged. |
| `firmware/src/api_client.h` / `.cpp` | Formatters, last-error struct helpers, keep raw HTTPClient code, set the two headers, line-2 `HTTP <code>`. |
| `firmware/src/main.cpp` | RTC last-error fields, wake counter, measure `wifi_ms`, store/clear last error, pass telemetry into fetch. |
| `firmware/test/test_parser/test_main.cpp` | Cases in §9.2. |
| `firmware/src/display_ui.cpp` | Optional third error line at `(2, 68)` when the combined detail does not fit. |
| `firmware/tools/render_preview.py` | Host-side previews of the connection-error screen. |
| `docs/img/inkplate-error-*.png` | Previews for `-11 READ_TIMEOUT`, `-1 CONNECTION_REFUSED`, and `WIFI_TIMEOUT`. |
| `docs/api-plan.md` | Document `duration_ms`, optional device headers, sanitization, deadline, WARNING. |
| `docs/firmware-plan.md` | Document RTC last-error, headers, raw HTTPClient code on line 2, hash impact, native tests. |
| `docs/deploy-lxc.md` | Add `DEPARTURES_DEADLINE_SECONDS=8.0` to the env template. Document `journalctl` greps in §11. |
| `README.md` | One sentence: request logs include `duration_ms`; the Inkplate may send optional diagnostic headers. |
| `AGENTS.md` | Point at this plan. Implementation keeps that pointer. |

No new Python dependency. No new firmware library. No schema change. `Dockerfile` already copies `app/`.

---

## 11. Implementation order and rollout

Implementation change:

1. Config + deadline + `duration_ms` + header parse/log + WARNING.
2. API tests. `uv run pytest`.
3. Firmware RTC, headers, raw code, screen line 2, hash.
4. `pio test -e native`, then `pio run -e inkplate2`.
5. Update the docs listed in §10.

**Rollout on the LXC and the board:**

1. Deploy the API first (`deploy.sh`). Old firmware keeps working: headers are optional, JSON is unchanged, `503` body is unchanged. Confirm `journalctl -u pkp-api` lines now contain `duration_ms=`.
2. Flash firmware second. After the next successful wake, logs may contain `device_wake=...`. After a forced failure and a later recovery wake, logs contain `device_last_error=...`.

Do not flash firmware that sends the new headers before the API that sanitizes them is live. An unsanitized header on the old logger would still be ignored (the old middleware does not read those headers), but the owner would still see no diagnostic fields. API-first keeps the log contract moving forward in one direction.

---

## 12. Verification

### 12.1 Automated

- [ ] `uv run pytest` passes, including §9.1.
- [ ] `pio test -e native` passes, including §9.2.
- [ ] `pio run -e inkplate2` builds.

### 12.2 Live API (curl)

Start the API with a real `PLK_API_KEY` in the environment. Never print the key.

```
curl -sS http://127.0.0.1:8000/health
curl -sS "http://127.0.0.1:8000/api/v1/departures?limit=2"
curl -sS -H "User-Agent: Inkplate2/1.0" \
  -H "X-Device-Wake: rssi=-68;wifi_ms=2100;boot=17" \
  -H "X-Device-Last-Error: k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3" \
  "http://127.0.0.1:8000/api/v1/departures?limit=2"
curl -sS -H "X-Device-Last-Error: k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3
injected=1" \
  "http://127.0.0.1:8000/health"
```

On the LXC:

```
journalctl -u pkp-api -n 50 --no-pager | grep duration_ms
journalctl -u pkp-api -n 50 --no-pager | grep device_last_error
journalctl -u pkp-api -n 50 --no-pager | grep device_wake
journalctl -u pkp-api -n 50 --no-pager | grep slow_request
```

Expect:

- Every request line has `duration_ms=`.
- The curl with both headers logs the canonical `device_wake=` and `device_last_error=` values.
- The injected newline case logs `device_last_error=rejected` and does **not** log `injected=1`.
- A normal departures `duration_ms` is well under `8000` on a healthy PLK day.
- `PLK_API_KEY` is absent from the log lines.

### 12.3 Real device (owner)

USB serial is optional. The point of this change is that battery operation still leaves evidence in `journalctl`.

1. Confirm the API is on the new build (`duration_ms=` in journalctl) **before** flashing.
2. Flash the new firmware. Wait for one successful wake.  
   `journalctl -u pkp-api -n 20 --no-pager | grep Inkplate2`  
   Expect `device_wake=rssi=...;wifi_ms=...;boot=...` and **no** `device_last_error=` if the previous wakes were healthy.
3. Force a failure the API cannot see by itself. Pick one:
   - Point `API_BASE_URL` at the same host and a dead port (example `:8001`), rebuild/flash, wait for one error wake (`BLAD POLACZENIA`, line 2 like `-1 CONNECTION_REFUSED retry 5 min` if the port refuses). Restore the real `API_BASE_URL`, flash again, wait for the recovery wake.
   - Or stop the API (`systemctl stop pkp-api`), wait for one error wake, start the API (`systemctl start pkp-api`), wait for the recovery wake. Stopping the service also tests connection refused.
4. On the recovery wake, grep:
   `journalctl -u pkp-api -n 50 --no-pager | grep device_last_error`
   Expect `k=http;c=-1;...` (refused) or `k=http;c=-11;...` (timeout), plus `n=` at least `1`.
5. Confirm the **following** successful wake no longer sends `device_last_error=` (`n` cleared).
6. Optional Wi-Fi check: temporarily set a wrong SSID in local `secrets.h`, flash, wait for `WiFi timeout` on the panel (serial optional). Restore the real SSID, flash, recovery wake should log `k=wifi;c=0;s=0;rssi=0;wifi_ms=15000;n=...`.
7. Restore production `secrets.h` and confirm a normal `200` with `device_wake=` only.

The panel error screen after step 3 should show the raw code and symbolic name on line 2 when the failure was an HTTPClient error. A repeated identical code should not flicker the panel.

---

## 13. Out of scope

- HTTPS, API authentication, or calling PKP PLK from the ESP32.
- A new HTTP route, metrics endpoint, or Home Assistant push of device errors.
- A SQLite table of device failures.
- Raising `HTTP_READ_TIMEOUT_MS` to cover the old 80 s pagination ceiling.
- Changing operations `pageSize`, the 10-page cap, or `PLK_TIMEOUT_SECONDS` default.
- OTA firmware update.
- Sending SSID, IP, MAC, or free-text serial logs to the API.
- Caching departures or adding a `stale` field.
- Changing sleep intervals, wake schedule, or the change-countdown column.

---

## 14. Definition of done (implementation change)

- [ ] Every request log line includes `duration_ms`.
- [ ] Optional `X-Device-Wake` and `X-Device-Last-Error` are parsed, sanitized, length-capped, and logged in the canonical form in §6–§7. Rejected values are logged as `rejected` and never echoed.
- [ ] Headers never contain SSID, password, or `PLK_API_KEY`. Logs never contain `PLK_API_KEY`.
- [ ] `fetch_upstream` is capped by `DEPARTURES_DEADLINE_SECONDS` (default 8.0). Overrun returns `503` `{"error":"upstream_unavailable"}` before the device 10 s read timeout.
- [ ] `duration_ms > 10000` emits one WARNING `slow_request`.
- [ ] Firmware stores the last failure in RTC, sends it on the next departures GET, and clears it after a usable 2xx parse.
- [ ] Negative HTTPClient codes are kept, shown on the error screen with the symbolic name, and included in the error content hash. `X-Device-Last-Error` keeps the numeric code only.
- [ ] `uv run pytest`, `pio test -e native`, and `pio run -e inkplate2` succeed.
- [ ] `docs/api-plan.md` and `docs/firmware-plan.md` match the implemented log line, headers, deadline, and screen line.
- [ ] JSON departures contract is unchanged. Older firmware without the new headers still works.
