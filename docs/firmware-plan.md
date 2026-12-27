# Inkplate 2 firmware — Cursor implementation plan

This document is the executable specification for the Inkplate 2 client. Implement it as written. Do not add firmware source in the planning change that introduced this file; the next implementation step creates `firmware/` from this blueprint.

The HTTP payload is the live v1 contract on `main`, produced by `app/departures.py` and `app/main.py`. Field names, types, and error bodies below match that code.

---

## 1. Goal & Hardware Constraints (Soldered Inkplate 2)

Build PlatformIO firmware that wakes the soldered Inkplate 2, fetches `GET /api/v1/departures?limit=3` from the LAN API, draws the next direct trains from Staniątki to Kraków Główny, and returns to deep sleep.

Hard constraints:

- MCU: ESP32. Panel: 2.13" 3-color e-paper, **212 × 104 px** in landscape.
- Colors: `INKPLATE2_WHITE` (0), `INKPLATE2_BLACK` (1), `INKPLATE2_RED` (2). Use these named constants. Do not use the generic `BLACK` / `WHITE` macros from the library; those values are inverted for this board.
- Native panel geometry in `Inkplate-Arduino-library` v11.2.1 is `E_INK_WIDTH=104`, `E_INK_HEIGHT=212`. `display.begin()` already calls `setRotation(1)`, which yields `width()==212` and `height()==104`. After `begin()`, assert that size. If the image is upside down, use `setRotation(3)` and keep the same 212×104 layout.
- Full refresh only. `display.display()` takes about **15–21 s** and the panel flickers. The 3-color panel has no partial update. Draw the complete frame in RAM, then call `display()` at most once per wake.
- Deep sleep draw: **~8 µA**. Sleep with `esp_sleep_enable_timer_wakeup(...)` then `esp_deep_sleep_start()`. Deep sleep resets the chip; all work runs from `setup()`.
- USB-C programming and serial go through **CH340C** at **115200** baud. macOS includes the driver. List ports with `ls /dev/cu.*` and expect `/dev/cu.wchusbserial*`.
- Wi-Fi is **2.4 GHz only**. The ESP32 cannot join a 5 GHz SSID. Attach the external antenna before relying on Wi-Fi.
- Library v11.2.1 allocates the framebuffer with `ps_malloc`. If `begin()` fails on hardware, check the serial log and PSRAM; add `-DBOARD_HAS_PSRAM` only if the smoke test proves it is required.
- Operating temperature of the panel is 0–40 °C.

Out of scope for this firmware v1:

- HTTPS, API authentication, or calling PKP PLK directly from the ESP32.
- NTP / `configTime`. The hour used for sleep comes from `generated_at`.
- Partial refresh, LVGL, a second route, or on-device caching of previous JSON beyond the RTC content hash.
- Changing `app/`, `tests/`, `deploy/`, `pyproject.toml`, `uv.lock`, `Dockerfile`, or `docker-compose.yml`.

---

## 2. Target Directory Layout (`firmware/` in this monorepo)

Create exactly this layout when implementing. One responsibility per file:

| Path | Responsibility |
| --- | --- |
| `firmware/platformio.ini` | Device env `inkplate2` and optional host env `native`. |
| `firmware/include/secrets.h.example` | Committed placeholders for Wi-Fi and API URL. |
| `firmware/include/secrets.h` | Local copy with real values. **Gitignored.** |
| `firmware/include/config.h` | Timeouts, sleep intervals, day/night hours, layout constants. |
| `firmware/src/main.cpp` | Setup-only lifecycle: wake → Wi-Fi → HTTP GET → parse → compare RTC hash → render if needed → deep sleep. `loop()` stays empty. |
| `firmware/src/api_client.h` | Plain C++ structs and parse / fetch declarations. |
| `firmware/src/api_client.cpp` | `HTTPClient` GET and ArduinoJson parse into those structs. |
| `firmware/src/display_ui.h` | Draw success, empty, and error screens. Polish → ASCII helper declaration. |
| `firmware/src/display_ui.cpp` | 212×104 layout using the default Adafruit GFX font. |
| `firmware/test/test_parser/` | Optional native tests for JSON parsing, Polish → ASCII, and sleep-interval calculation. |

Keep JSON parsing, Polish transliteration, sleep-interval selection, and the content-hash input string free of `Inkplate.h`, `WiFi.h`, and `HTTPClient.h` so `[env:native]` can compile them on the host.

### 2.1 Secrets

`firmware/include/secrets.h.example` (committed) must contain placeholders only:

```cpp
#pragma once

#define WIFI_SSID "replace-me"
#define WIFI_PASSWORD "replace-me"

// LAN API origin, no trailing slash. Example: http://192.168.1.50:8000
#define API_BASE_URL "http://192.168.x.x:8000"

// Set to 1 and fill the four addresses to skip DHCP.
#define USE_STATIC_IP 0
#define STATIC_IP IPAddress(192, 168, 1, 60)
#define STATIC_GATEWAY IPAddress(192, 168, 1, 1)
#define STATIC_SUBNET IPAddress(255, 255, 255, 0)
#define STATIC_DNS IPAddress(192, 168, 1, 1)
```

Copy to `firmware/include/secrets.h` and fill real values locally. Never commit, print, or log `WIFI_PASSWORD`. Serial logs may print the SSID and `API_BASE_URL`.

### 2.2 Root `.gitignore`

When implementing `firmware/`, add these lines to the repository root `.gitignore`:

```
firmware/.pio/
firmware/include/secrets.h
```

Also ignore PlatformIO clutter if it appears: `firmware/.vscode/.browse.c_cpp.db*`, `firmware/.vscode/c_cpp_properties.json`, `firmware/.vscode/launch.json`, `firmware/.vscode/ipch`.

---

## 3. PlatformIO Configuration (`firmware/platformio.ini`)

Use two environments.

`Inkplate-Arduino-library` v11.x targets Arduino-ESP32 3.x / ESP-IDF 5.5. The older official PlatformIO `espressif32` platform does not provide that core, so the device env must use `pioarduino`.

```ini
[platformio]
default_envs = inkplate2
src_dir = src
include_dir = include
test_dir = test

[env:inkplate2]
platform = https://github.com/pioarduino/platform-espressif32/releases/download/55.03.37/platform-espressif32.zip
board = esp32dev
framework = arduino
monitor_speed = 115200
build_flags = -DARDUINO_INKPLATE2
lib_deps =
    https://github.com/SolderedElectronics/Inkplate-Arduino-library.git#11.2.1
    bblanchon/ArduinoJson@^7

[env:native]
platform = native
lib_deps =
    bblanchon/ArduinoJson@^7
build_flags = -std=gnu++17 -I include -I src
test_build_src = true
```

Notes:

- Pin the Inkplate library at git tag `11.2.1`. Do not float to `master`.
- `board = esp32dev` is intentional. Inkplate 2 has no official PlatformIO board in this library pin; `-DARDUINO_INKPLATE2` selects the driver.
- `[env:native]` is host-only. It must not pull the Inkplate library or ESP32 Arduino headers.
- Run device commands from `firmware/`: `pio run -e inkplate2`, `pio run -e inkplate2 -t upload`, `pio device monitor -b 115200`.
- Run host tests from `firmware/`: `pio test -e native`.

`firmware/include/config.h` must define at least:

| Constant | Value | Meaning |
| --- | --- | --- |
| `WIFI_CONNECT_TIMEOUT_MS` | `15000` | Give up associating and show a Wi-Fi error. |
| `HTTP_CONNECT_TIMEOUT_MS` | `4000` | TCP connect timeout. |
| `HTTP_READ_TIMEOUT_MS` | `10000` | Response timeout. The LAN API may wait several seconds on PKP PLK. |
| `HTTP_CONNECT_RETRIES` | `1` | One extra attempt after a transient connect failure. |
| `ACTIVE_HOUR_START` | `5` | Active window starts at 05:00. |
| `ACTIVE_HOUR_END` | `23` | Active window ends at 23:00. |
| `SLEEP_ACTIVE_S` | `300` | 5 minutes during 05:00–23:00. Set to `600` for longer battery life. |
| `SLEEP_NIGHT_S` | `3600` | 60 minutes during 23:00–05:00. |
| `SLEEP_ERROR_S` | `300` | 5 minutes after Wi-Fi, HTTP, or JSON failure. `600` is acceptable; keep `300` for quicker recovery. |
| `DISPLAY_WIDTH` | `212` | Landscape width. |
| `DISPLAY_HEIGHT` | `104` | Landscape height. |
| `MAX_DEPARTURES` | `3` | Firmware always requests `limit=3`. |

---

## 4. API Contract Consumed (`GET /api/v1/departures?limit=3`)

Request:

```
GET {API_BASE_URL}/api/v1/departures?limit=3
```

Plain HTTP on the trusted LAN. No auth header. Always send `limit=3`.

### 4.1 Success body (`200`)

Top-level fields, matching `build_departures_payload()` in `app/departures.py`:

| Field | Type | Meaning |
| --- | --- | --- |
| `from` | string | Origin station name. Default `Staniątki`. |
| `to` | string | Destination station name. Default `Kraków Główny`. |
| `generated_at` | string | ISO-8601 timestamp in `Europe/Warsaw` with numeric offset, seconds precision. Example winter: `2026-12-27T16:52:00+01:00`. Example summer: `...+02:00`. |
| `departures` | array | Zero to three objects, already sorted by `departure_at` ascending. |

Each `departures[]` item:

| Field | Type | Meaning |
| --- | --- | --- |
| `train_number` | string | Never null. May be `""` if both upstream numbers are missing. |
| `carrier` | string | Carrier code. May be `""`. Default live value is often `KMŁ`. |
| `scheduled` | string | Planned clock time at Staniątki, `"HH:MM"`. |
| `estimated` | string | Effective clock time, `"HH:MM"`. Equals `scheduled` when there is no delay information. |
| `departure_at` | string | Effective departure instant, ISO-8601 with Warsaw offset. |
| `delay_min` | int | Delay in minutes. `0` if unknown or on time. May be negative if the train is early. |
| `in_minutes` | int | Whole minutes from `generated_at` until `departure_at`, clamped to `>= 0`. |
| `platform` | string \| null | JSON `null` when unknown. |
| `track` | string \| null | JSON `null` when unknown. |
| `cancelled` | bool | `true` when the joined operations record is cancelled. |

Example success body:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-27T16:52:00+01:00",
  "departures": [
    {
      "train_number": "43312",
      "carrier": "KMŁ",
      "scheduled": "16:58",
      "estimated": "17:03",
      "departure_at": "2026-12-27T17:03:00+01:00",
      "delay_min": 5,
      "in_minutes": 11,
      "platform": "1",
      "track": "2",
      "cancelled": false
    }
  ]
}
```

Empty upcoming list is still `200` with `"departures": []`.

The firmware uses `generated_at`, `departures[].estimated`, `delay_min`, `train_number`, `carrier`, `platform`, `track`, and `cancelled`. `in_minutes` may be ignored or optionally parsed; rendering does not use it. Parse `from`, `to`, `scheduled`, and `departure_at` into the structs for completeness; the default layout does not draw `from` / `to` because the header is the fixed ASCII label in §5.

### 4.2 Error responses on current `main`

`app/main.py` returns:

| Condition | Status | Body |
| --- | --- | --- |
| Missing or blank `PLK_API_KEY` | `503` | `{"error": "missing_api_key"}` |
| PKP PLK timeout, connection error, non-2xx, or invalid JSON | `503` | `{"error": "upstream_unavailable"}` |
| `limit` outside `1..10` | `422` | FastAPI validation body |

The firmware always sends `limit=3`, so `422` should not appear in normal operation. Treat every non-2xx status as an API error, including `502`, `503`, and `504` if a proxy or a later API revision returns them. If the body is JSON with an `error` string, keep that string for the serial log. The screen shows `BLAD API <status>` (example: `BLAD API 503`).

### 4.3 HTTP client settings

- `HTTPClient::setConnectTimeout(HTTP_CONNECT_TIMEOUT_MS)` → 4 s.
- `HTTPClient::setTimeout(HTTP_READ_TIMEOUT_MS)` → 10 s.
- One retry only, and only when the first attempt fails to connect (connection refused, connect timeout, or Wi-Fi drop during connect). Do not retry HTTP 4xx/5xx, read timeouts after a connection was established, or JSON parse failures.
- Never spin in a retry loop. After the single retry fails, apply the §6.2 refresh rule for the error screen and sleep `SLEEP_ERROR_S`.
- Cap the response body at 4 KiB. A `limit=3` payload is a few hundred bytes; a larger body is a parse error.

Parse with ArduinoJson 7 into fixed buffers. Reject the payload when:

- the root is not an object
- `generated_at` is missing or shorter than 16 characters
- `departures` is missing or not an array
- a kept departure is missing `estimated`, `train_number`, `delay_min`, or `cancelled`

`platform` / `track` JSON `null` become empty C strings and `has_platform` / `has_track` = false. Ignore extra JSON keys. Keep at most the first three array elements.

Suggested structs:

```cpp
struct Departure {
    char train_number[12];
    char carrier[12];
    char scheduled[6];
    char estimated[6];
    char departure_at[32];
    int delay_min;
    int in_minutes;  // optional; unused by the display
    char platform[8];
    char track[8];
    bool has_platform;
    bool has_track;
    bool cancelled;
};

struct DeparturesResponse {
    char from_station[32];
    char to_station[32];
    char generated_at[32];
    Departure items[3];
    int count;
};
```

Extract the header clock as `generated_at[11..15]` (`HH:MM`). Extract the hour as an integer from `generated_at[11..12]`. That hour is already `Europe/Warsaw`.

---

## 5. Display Layout (212 × 104 px, Black / White / Red)

Use the default Adafruit GFX 5×7 font. Size 1 occupies 6×8 px per character, size 2 occupies 12×16, size 3 occupies 18×24. Keep every glyph inside `x=0..211`, `y=0..103`. Background is `INKPLATE2_WHITE`. Call `setTextWrap(false)`.

Readable from 1–2 meters: the next departure time is size 3; secondary rows are size 1.

### 5.1 Header bar (`y: 0..16`)

- Left, size 1, black, cursor `(2, 4)`: `STANIATKI -> KRAKOW`
- Right, size 1, black: `HH:MM` from `generated_at`, right-aligned with 2 px margin (`x = 212 - 2 - 5*6 = 180`, `y = 4`). This clock is the last screen refresh time. It is drawn only when `display.display()` runs, and it is not part of the RTC content hash.
- Thin black horizontal divider: `drawFastHLine(0, 16, 212, INKPLATE2_BLACK)`

### 5.2 Primary next train (`y: 20..60`)

Applies to `departures[0]`.

The screen does not render `in_minutes`. There is no `za XXm` countdown and no `TERAZ` label.

- Large time: `estimated` (example `08:14`), size 3, cursor `(2, 22)`. Color `INKPLATE2_BLACK` when on time and not cancelled. Color `INKPLATE2_RED` when `cancelled == true` or `delay_min > 0`. Early trains (`delay_min < 0`) stay black.
- Right side, size 2:
  - If `cancelled`: red `ODWOLANY`
  - Else if `delay_min > 0`: red badge `+Xm`
  - Else: leave the right side empty
- Sub-line, size 1, black, `y = 50`: transliterated `carrier` + space + `train_number` (example `KML 43312`). If `carrier` is empty, draw `train_number` only.
- If `platform` or `track` is present, append a compact token: `P1/T2` when both exist, `P1` when only platform exists, `T2` when only track exists.

If the combined sub-line is wider than 208 px, drop the platform/track token first, then truncate `train_number`.

### 5.3 Next 2 trains (`y: 66..102`)

Two compact size-1 rows at `y = 70` and `y = 86`. Each row shows `estimated`, `train_number`, and a status token when needed. Do not draw `in_minutes`.

- on time: `estimated` and `train_number` in black
- delayed (`delay_min > 0` and not cancelled): red `+Xm`
- cancelled: red `ODW`

Example on-time row: `17:40  43320`  
Example delayed row: `17:03  +5m  43312` with `+5m` in red  
Example cancelled row: `17:10  ODW  43314` with `ODW` in red

If fewer than three departures exist, leave unused rows blank. Draw a thin divider at `y = 64` between the primary block and these rows.

### 5.4 Edge states

**Empty `departures`:** header as in §5.1, then size 2 black `Brak pociagow` centered vertically, and size 1 `generated_at` clock under it.

**Wi-Fi / HTTP / JSON error:** two-line error card, then deep sleep immediately.

- Line 1, size 2, red: `BLAD POLACZENIA` for Wi-Fi or TCP failure; `BLAD API 503` (or the actual status) for a non-2xx HTTP response; `BLAD API` for malformed JSON after HTTP 200.
- Line 2, size 1, black: short reason (`WiFi timeout`, `HTTP timeout`, `JSON`, or the API `error` string if it fits) plus the next retry interval (`retry 5 min`).

The first failed fetch replaces the previous departure frame so a stale board is obvious. A later wake with the same error kind and status skips `display.display()` (§6.2).

### 5.5 Polish diacritics

The default Adafruit GFX font is ASCII-only. Transliterate every drawn string that can contain UTF-8 Polish letters, including `carrier` (`KMŁ` → `KML`) and any future use of `from` / `to`.

| UTF-8 | ASCII |
| --- | --- |
| `ą` `Ą` | `a` `A` |
| `ć` `Ć` | `c` `C` |
| `ę` `Ę` | `e` `E` |
| `ł` `Ł` | `l` `L` |
| `ń` `Ń` | `n` `N` |
| `ó` `Ó` | `o` `O` |
| `ś` `Ś` | `s` `S` |
| `ź` `Ź` `ż` `Ż` | `z` `Z` |

Walk the input as bytes. When a two-byte UTF-8 sequence matches the table, emit the ASCII letter. Copy ASCII bytes unchanged. Drop any other non-ASCII byte so unknown glyphs never reach the panel. `Staniątki` becomes `Staniatki`; `Kraków Główny` becomes `Krakow Glowny`.

UI strings in this plan are already ASCII (`Brak pociagow`, `ODWOLANY`, `BLAD POLACZENIA`).

---

## 6. Power & Deep Sleep Strategy

### 6.1 Lifecycle

`setup()` order:

1. `Serial.begin(115200)`
2. `display.begin()`, confirm 212×104
3. Connect Wi-Fi (static IP first when `USE_STATIC_IP` is 1)
4. `GET /api/v1/departures?limit=3`
5. Parse JSON
6. Compute the content hash and decide whether to refresh
7. Draw and call `display.display()` only when a refresh is required
8. `WiFi.disconnect(true); WiFi.mode(WIFI_OFF);`
9. Choose the sleep interval
10. `esp_sleep_enable_timer_wakeup(seconds * 1000000ULL); esp_deep_sleep_start();`

`loop()` is empty.

Optional `USE_STATIC_IP` cuts association from about 3 s to under 1 s. When enabled, call `WiFi.config(STATIC_IP, STATIC_GATEWAY, STATIC_SUBNET, STATIC_DNS)` before `WiFi.begin`.

Disconnect Wi-Fi before every sleep, including error paths.

### 6.2 RTC content hash

Keep in `RTC_DATA_ATTR`:

- `uint32_t last_content_hash`
- `uint8_t last_screen_kind` (`0` = none / cold boot, `1` = departures, `2` = empty, `3` = error)
- `uint8_t rtc_ready` (set to `1` after the first completed cycle)

Hash the rendered content with FNV-1a 32-bit over a canonical ASCII string:

- `screen_kind`
- for each of the up to 3 departures: `estimated`, `delay_min`, `cancelled`, `train_number`, `platform`, `track`
- for an error screen: the error kind and HTTP status

Leave `generated_at`, the header `HH:MM`, and `in_minutes` out of the hash. Those values change on every successful fetch even when the visible train summary is unchanged. Because `in_minutes` is not drawn, an unchanged hash means the panel already shows the correct frame. The header clock then stays at the last actual refresh, which is the intended meaning of that field.

Refresh rules, applied **day and night**:

- Cold boot (`rtc_ready == 0`): always draw.
- `screen_kind` or content hash differs from the previous cycle: always draw. This covers a departed train, a delay change, a cancellation change, a platform/track change, and a switch between departures, empty, and error screens.
- Error recovery (previous kind was error, current kind is success or empty): always draw.
- Repeated identical error (same error kind and status as the previous cycle): skip `display.display()`.
- Matching `screen_kind` and hash: skip `display.display()`.

A skipped refresh still fetches live data, updates RTC state as needed, disconnects Wi-Fi, and sleeps. Unchanged wakes then cost about 2–3 s of Wi-Fi + HTTP instead of a 15–21 s panel refresh.

### 6.3 Adaptive sleep interval

Parse the hour from `generated_at`. Do not call NTP.

| Condition | Sleep |
| --- | --- |
| Successful parse, hour in `05..22` | `SLEEP_ACTIVE_S` (300 s). `600` is an easy `config.h` tweak for longer battery life. |
| Successful parse, hour in `23, 0, 1, 2, 3, 4` | `SLEEP_NIGHT_S` (3600 s) |
| Wi-Fi, HTTP, or JSON error | `SLEEP_ERROR_S` (300 s), including at night. `600` is acceptable; keep `300` for quicker recovery. |
| `generated_at` hour cannot be parsed | `SLEEP_ERROR_S` |

Active-hour 5-minute wakes are cheap when the hashed summary is unchanged: the device spends about 2–3 s on Wi-Fi + HTTP and skips the 15–21 s display refresh.

Never busy-loop on failure. After handling the error screen, disconnect Wi-Fi and sleep.

---

## 7. Implementation & Verification Checklist (Cursor + macOS flashing)

Work from `firmware/` after creating the layout in §2. Host tests do not need the board. Device steps need USB-C, the 2.4 GHz SSID, and a reachable API.

### Step 1: Smoke test

1. Install PlatformIO Core (`pio`) on macOS.
2. Copy `include/secrets.h.example` to `include/secrets.h` only after the smoke sketch no longer needs secrets. The first flash can be a minimal `main.cpp` that calls `display.begin()`, draws `INKPLATE2` in black and a red bar, and prints `width` / `height` at 115200.
3. Plug in USB-C. Confirm the port: `ls /dev/cu.*` → `/dev/cu.wchusbserial*`.
4. `pio run -e inkplate2 -t upload`
5. `pio device monitor -b 115200 --port /dev/cu.wchusbserial*` (use the actual device name).
6. Confirm a full refresh, readable black/red pixels, and `212` × `104`. If `begin()` fails, check PSRAM / `ps_malloc` as in §1.

The official library example `Inkplate2_Hello_World` is an acceptable smoke sketch if `-DARDUINO_INKPLATE2` is set.

### Step 2: Native unit tests

`pio test -e native` must cover:

JSON parsing:

- normal on-time payload with three departures
- delayed departure (`delay_min > 0`, `estimated` ≠ `scheduled`)
- cancelled departure (`cancelled: true`)
- empty `departures: []`
- `platform` / `track` JSON `null`
- malformed JSON, missing `generated_at`, missing `departures`
- extra unknown keys ignored
- missing `in_minutes` still accepted
- more than three array items truncated to three

Polish → ASCII:

- `Staniątki` → `Staniatki`
- `Kraków Główny` → `Krakow Glowny`
- `KMŁ` → `KML`
- uppercase `ĄĆĘŁŃÓŚŹŻ`
- already-ASCII input unchanged

Sleep interval:

- hour `5` and hour `22` → 300 s
- hour `23` and hour `4` → 3600 s
- error flag → 300 s even at hour `2`

Content hash and skip-refresh:

- two payloads that differ only in `generated_at` and `in_minutes` produce the same hash
- changing `estimated`, `delay_min`, `cancelled`, `train_number`, `platform`, or `track` changes the hash
- matching `screen_kind` and hash → skip refresh, including during active hours
- cold boot, hash/kind change, or error recovery → refresh
- repeated identical error kind/status → skip refresh

### Step 3: Live end-to-end test

1. Confirm the Proxmox LXC API: `curl -sS "http://<lxc-ip>:8000/api/v1/departures?limit=3"`
2. Set `API_BASE_URL` to `http://<lxc-ip>:8000` in `secrets.h`. Use the 2.4 GHz SSID.
3. `pio run -e inkplate2 -t upload` and open the serial monitor at 115200.
4. On the physical panel, verify:
   - header `STANIATKI -> KRAKOW` and the `generated_at` clock from the last actual refresh
   - primary `estimated` time, carrier/train, platform/track when present, and no `za XXm` / `TERAZ`
   - red time and `+Xm` on a delayed train
   - red `ODWOLANY` / `ODW` on a cancelled train
   - `Brak pociagow` when the API returns an empty list
   - `BLAD POLACZENIA` with the API stopped or the SSID wrong, then a new wake about 5 minutes later
   - a second identical error wake that does not flicker the panel
5. Serial log must show Wi-Fi connect, HTTP status, parse result, whether the panel refreshed, sleep seconds, then silence until the next timer wake.
6. Day and night, confirm that an unchanged hashed summary skips `display.display()`. Confirm a redraw when a train departs, a delay changes, or a cancellation changes. Overnight, confirm a 60-minute sleep.

### Implementation order

1. Add `firmware/platformio.ini`, `include/config.h`, `include/secrets.h.example`, and the `.gitignore` lines from §2.2.
2. Smoke-test display + serial on hardware.
3. Implement pure parse / transliteration / sleep helpers and `pio test -e native`.
4. Implement `api_client`, `display_ui`, and the `setup()` sleep lifecycle.
5. Run native tests again, then the live LXC + panel check.

### Definition of Done

Firmware implementation is done only when all of the following are true:

- [ ] `firmware/` matches the layout in §2. `secrets.h` is gitignored and absent from git.
- [ ] `pio test -e native` passes the cases in Step 2.
- [ ] `pio run -e inkplate2` builds with the pinned pioarduino platform and Inkplate library `11.2.1`.
- [ ] The board uploads over CH340C and the serial monitor works at 115200.
- [ ] Live `GET /api/v1/departures?limit=3` renders on the 212×104 panel with the layout in §5.
- [ ] Polish carrier/station text never draws missing-glyph boxes.
- [ ] Wi-Fi is disconnected before deep sleep. Error paths sleep 5 minutes and do not retry in a tight loop.
- [ ] The panel never draws `in_minutes` (`za XXm` / `TERAZ`).
- [ ] Day and night, matching `screen_kind` and content hash skip `display.display()`. Cold boot, hash/kind change, and error recovery redraw. Repeated identical errors skip redraw.
- [ ] `PLK_API_KEY` is unused by the firmware and remains only on the API host.
