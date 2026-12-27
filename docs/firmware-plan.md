# Inkplate 2 firmware — Cursor implementation plan

This document is the executable specification for the Inkplate 2 client. Implement it as written. Do not add firmware source in the planning change that introduced this file; the next implementation step creates `firmware/` from this blueprint.

The HTTP payload is the live v1 contract on `main`, produced by `app/departures.py` and `app/main.py`. Field names, types, and error bodies below match that code.

---

## 1. Goal & Hardware Constraints (Soldered Inkplate 2)

Build PlatformIO firmware that wakes the soldered Inkplate 2, fetches `GET /api/v1/departures?limit=2` from the LAN API, draws the next two direct departure times from Staniątki to Kraków Główny, and returns to deep sleep.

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
- NTP / `configTime`. Sleep duration comes from the next non-cancelled train's `in_minutes`.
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
| `firmware/include/config.h` | Timeouts, train-driven sleep constants, layout constants. |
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
| `PRE_DEPARTURE_WAKE_MIN` | `30` | Wake once about 30 min before departure to catch delays. |
| `POST_DEPARTURE_BUFFER_MIN` | `1` | Wake 1 min after departure to advance to the next train. |
| `MAX_SLEEP_S` | `3600` | Cap a single sleep at 60 min to limit ESP32 internal RC RTC drift overnight. |
| `SLEEP_EMPTY_S` | `3600` | 60 min when no non-cancelled trains are returned. |
| `SLEEP_ERROR_S` | `300` | 5 min after Wi-Fi, HTTP, or JSON failure. |
| `DISPLAY_WIDTH` | `212` | Landscape width. |
| `DISPLAY_HEIGHT` | `104` | Landscape height. |
| `MAX_DEPARTURES` | `2` | Firmware always requests `limit=2`. |

---

## 4. API Contract Consumed (`GET /api/v1/departures?limit=2`)

Request:

```
GET {API_BASE_URL}/api/v1/departures?limit=2
```

Plain HTTP on the trusted LAN. No auth header. Always send `limit=2`.

### 4.1 Success body (`200`)

Top-level fields, matching `build_departures_payload()` in `app/departures.py`:

| Field | Type | Meaning |
| --- | --- | --- |
| `from` | string | Origin station name. Default `Staniątki`. |
| `to` | string | Destination station name. Default `Kraków Główny`. |
| `generated_at` | string | ISO-8601 timestamp in `Europe/Warsaw` with numeric offset, seconds precision. Example winter: `2026-12-27T16:52:00+01:00`. Example summer: `...+02:00`. |
| `departures` | array | Zero to two objects when `limit=2`, already sorted by `departure_at` ascending. |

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

The firmware uses `generated_at` plus each kept departure's `scheduled`, `delay_min`, `cancelled`, and `in_minutes`. The screen always shows the planned `scheduled` time (`HH:MM`) and delay/cancellation status. When `delay_min > 0`, that planned time is drawn in red with a `+Xm` badge. `in_minutes` is required for sleep calculation only: the API computes it from the effective `departure_at`, so the board still wakes after a delayed train actually departs. Ignore `from`, `to`, `train_number`, `carrier`, `estimated`, `departure_at`, `platform`, and `track`.

### 4.2 Error responses on current `main`

`app/main.py` returns:

| Condition | Status | Body |
| --- | --- | --- |
| Missing or blank `PLK_API_KEY` | `503` | `{"error": "missing_api_key"}` |
| PKP PLK timeout, connection error, non-2xx, or invalid JSON | `503` | `{"error": "upstream_unavailable"}` |
| `limit` outside `1..10` | `422` | FastAPI validation body |

The firmware always sends `limit=2`, so `422` should not appear in normal operation. Treat every non-2xx status as an API error, including `502`, `503`, and `504` if a proxy or a later API revision returns them. If the body is JSON with an `error` string, keep that string for the serial log. The screen shows `BLAD API <status>` (example: `BLAD API 503`).

### 4.3 HTTP client settings

- `HTTPClient::setConnectTimeout(HTTP_CONNECT_TIMEOUT_MS)` → 4 s.
- `HTTPClient::setTimeout(HTTP_READ_TIMEOUT_MS)` → 10 s.
- One retry only, and only when the first attempt fails to connect (connection refused, connect timeout, or Wi-Fi drop during connect). Do not retry HTTP 4xx/5xx, read timeouts after a connection was established, or JSON parse failures.
- Never spin in a retry loop. After the single retry fails, apply the §6.2 refresh rule for the error screen and sleep `SLEEP_ERROR_S`.
- Cap the response body at 4 KiB. A `limit=2` payload is a few hundred bytes; a larger body is a parse error.

Parse with ArduinoJson 7 into fixed buffers. Reject the payload when:

- the root is not an object
- `generated_at` is missing or shorter than 16 characters
- `departures` is missing or not an array
- a kept departure is missing `scheduled`, `delay_min`, `cancelled`, or `in_minutes`

Ignore extra JSON keys, including `estimated`, `train_number`, `carrier`, `platform`, and `track`. Keep at most the first two array elements. Clamp parsed `in_minutes` to `>= 0`. Sleep calculation continues to use `in_minutes`.

Suggested structs:

```cpp
struct Departure {
    char scheduled[6];
    int delay_min;
    int in_minutes;  // sleep calculation only; never rendered
    bool cancelled;
};

struct DeparturesResponse {
    char generated_at[32];
    Departure departures[2];
    int count;
};
```

Extract the header clock as `generated_at[11..15]` (`HH:MM`). Sleep duration does not use the hour.

---

## 5. Display Layout (212 × 104 px, Black / White / Red)

Use the default Adafruit GFX 5×7 font. Size 1 occupies 6×8 px per character, size 2 occupies 12×16, size 4 occupies 24×32. Keep every glyph inside `x=0..211`, `y=0..103`. Background is `INKPLATE2_WHITE`. Call `setTextWrap(false)`.

The screen shows only departure times and delay/cancellation status. Do not draw carrier, train number, platform, track, or `in_minutes`.

Readable from 1–2 meters: train #1 uses size 4; train #2 uses size 2.

### 5.1 Header bar (`y: 0..14`)

- Left, size 1, black, cursor `(2, 3)`: `STANIATKI -> KRAKOW`
- Right, size 1, black: last-refresh `HH:MM` from `generated_at`, right-aligned with 2 px margin (`x = 212 - 2 - 5*6 = 180`, `y = 3`). Draw this clock only when `display.display()` runs. It is not part of the RTC content hash.
- Thin black horizontal divider: `drawFastHLine(0, 14, 212, INKPLATE2_BLACK)`

### 5.2 Train #1, nearest (`y: 18..62`)

Applies to `departures[0]`.

- Large time: `scheduled` (example `08:14`), `setTextSize(4)`, cursor `(2, 22)`. Width is 120 px, height 32 px, so the glyphs occupy `x=2..121`, `y=22..53`. Always render the planned `scheduled` time. Color `INKPLATE2_BLACK` when on time and not cancelled. Color `INKPLATE2_RED` when `cancelled == true` or `delay_min > 0`. Early trains (`delay_min < 0`) stay black.
- Status beside the time, right-aligned with a 2 px margin, vertically centered on the large time:
  - If `cancelled`: red `ODWOLANY` at size 1, cursor `(162, 34)`. Size 1 is required here: size 2 `ODWOLANY` is 96 px wide and would collide with the size-4 time.
  - Else if `delay_min > 0`: red `+Xm` at size 2. Example `+5m` is 36 px wide, cursor `(174, 30)`.
  - Else: leave the right side empty
- `setTextSize(5)` is allowed for the large time only if the status token still fits with zero clipping. Default to size 4.

### 5.3 Train #2, next (`y: 66..102`)

Applies to `departures[1]` when `count >= 2`.

- Time: `scheduled`, `setTextSize(2)`, cursor `(2, 74)`. Width is 60 px, height 16 px. Always render the planned `scheduled` time. Same black/red rule as train #1.
- Status beside the time, size 2, right-aligned with a 2 px margin:
  - If `cancelled`: red `ODW`, cursor `(174, 74)`
  - Else if `delay_min > 0`: red `+Xm`
  - Else: leave the right side empty

If only one departure exists, leave the train #2 band blank. If `count == 0`, use the empty screen in §5.4.

### 5.4 Edge states

**Empty `departures`:** header as in §5.1, then size 2 black `Brak pociagow` centered vertically, and size 1 `generated_at` clock under it.

**Wi-Fi / HTTP / JSON error:** two-line error card, then deep sleep immediately.

- Line 1, size 2, red: `BLAD POLACZENIA` for Wi-Fi or TCP failure; `BLAD API 503` (or the actual status) for a non-2xx HTTP response; `BLAD API` for malformed JSON after HTTP 200.
- Line 2, size 1, black: short reason (`WiFi timeout`, `HTTP timeout`, `JSON`, or the API `error` string if it fits) plus the next retry interval (`retry 5 min`).

The first failed fetch replaces the previous departure frame so a stale board is obvious. A later wake with the same error kind and status skips `display.display()` (§6.2).

### 5.5 Polish diacritics

The default Adafruit GFX font is ASCII-only. The 2-train layout draws ASCII UI strings and `"HH:MM"` times. Still run every drawn string through the transliteration helper so any future non-ASCII text cannot produce missing-glyph boxes.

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
4. `GET /api/v1/departures?limit=2`
5. Parse JSON
6. Compute the content hash and decide whether to refresh
7. Draw and call `display.display()` only when a refresh is required
8. `WiFi.disconnect(true); WiFi.mode(WIFI_OFF);`
9. Compute the sleep interval with `compute_sleep_seconds(resp, is_error)`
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
- departure `count`
- for each of the up to 2 departures: `scheduled`, `delay_min`, `cancelled`
- for an error screen: the error kind and HTTP status

Leave `generated_at`, the header `HH:MM`, `estimated`, and `in_minutes` out of the hash. Those values can change on a successful fetch even when the visible planned times are unchanged. An unchanged hash means the panel already shows the correct frame. The header clock then stays at the last actual refresh, which is the intended meaning of that field.

Refresh rules, applied **day and night**:

- Cold boot (`rtc_ready == 0`): always draw.
- `screen_kind` or content hash differs from the previous cycle: always draw. This covers a departed train, a count change, a delay change, a cancellation change, and a switch between departures, empty, and error screens.
- Error recovery (previous kind was error, current kind is success or empty): always draw.
- Repeated identical error (same error kind and status as the previous cycle): skip `display.display()`.
- Matching `screen_kind` and hash: skip `display.display()`.

A skipped refresh still fetches live data, updates RTC state as needed, disconnects Wi-Fi, and sleeps. Unchanged wakes then cost about 2–3 s of Wi-Fi + HTTP instead of a 15–21 s panel refresh.

### 6.3 Train-driven sleep interval

Do not call NTP and do not branch on the hour from `generated_at`. Implement:

```cpp
uint32_t compute_sleep_seconds(const DeparturesResponse& resp, bool is_error);
```

Algorithm:

1. If `is_error`: return `SLEEP_ERROR_S` (300 s).
2. Pick the first departure where `cancelled == false`. If none exist (`count == 0` or every kept departure is cancelled): return `SLEEP_EMPTY_S` (3600 s).
3. Let `m = target.in_minutes`, already clamped to `>= 0`.
4. If `m > PRE_DEPARTURE_WAKE_MIN` (`m > 30`):  
   `sleep_min = min(m - 30, 60)`  
   return `sleep_min * 60` seconds. This wakes at T-30, and never sleeps longer than `MAX_SLEEP_S`.
5. Else (`m <= 30`): return `(m + POST_DEPARTURE_BUFFER_MIN) * 60` seconds. When `m == 0`, this is the 60 s minimum.

The display still shows `generated_at` `HH:MM` as the last refresh time in the header. Sleep still uses `in_minutes` from the effective `departure_at`. The 24/7 skip-refresh rule in §6.2 is unchanged: hash `screen_kind`, `count`, `scheduled`, `delay_min`, and `cancelled`. Changing `estimated` alone does not change the hash.

Unchanged wakes stay cheap: about 2–3 s of Wi-Fi + HTTP, and `display.display()` is skipped when the hash matches.

Never busy-loop on failure. After handling the error screen, disconnect Wi-Fi and sleep `SLEEP_ERROR_S`.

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

- normal on-time payload with two departures; parsed struct keeps `scheduled`, `delay_min`, `cancelled`, and `in_minutes`
- delayed departure (`delay_min > 0`); parsed time is the planned `scheduled` value
- cancelled departure (`cancelled: true`)
- empty `departures: []`
- one departure only (`count == 1`)
- missing `scheduled` is a parse error
- missing `in_minutes` is a parse error
- malformed JSON, missing `generated_at`, missing `departures`
- extra unknown keys ignored, including `estimated`, `train_number`, `carrier`, `platform`, and `track`
- changing `estimated` alone does not change the parsed `scheduled` value
- more than two array items truncated to two

Polish → ASCII:

- `Staniątki` → `Staniatki`
- `Kraków Główny` → `Krakow Glowny`
- `KMŁ` → `KML`
- uppercase `ĄĆĘŁŃÓŚŹŻ`
- already-ASCII input unchanged

Sleep interval (`compute_sleep_seconds`):

- `m = 330` (overnight) → `3600` s (60 min cap)
- `m = 45` → `900` s (15 min, wakes at T-30)
- `m = 31` → `60` s (1 min, wakes at T-30)
- `m = 30` → `1860` s (31 min, wakes at T+1)
- `m = 12` → `780` s (13 min, wakes at T+1)
- `m = 0` → `60` s (1 min)
- first departure cancelled, second has `m = 40` → uses the second train (`600` s)
- all cancelled or empty → `3600` s
- error → `300` s

Content hash and skip-refresh:

- two payloads that differ only in `generated_at`, `in_minutes`, `estimated`, `train_number`, `carrier`, `platform`, or `track` produce the same hash
- changing `count`, `scheduled`, `delay_min`, or `cancelled` changes the hash
- matching `screen_kind` and hash → skip refresh, day and night
- cold boot, hash/kind change, or error recovery → refresh
- repeated identical error kind/status → skip refresh

### Step 3: Live end-to-end test

1. Confirm the Proxmox LXC API: `curl -sS "http://<lxc-ip>:8000/api/v1/departures?limit=2"`
2. Set `API_BASE_URL` to `http://<lxc-ip>:8000` in `secrets.h`. Use the 2.4 GHz SSID.
3. `pio run -e inkplate2 -t upload` and open the serial monitor at 115200.
4. On the physical panel, verify:
   - header `STANIATKI -> KRAKOW` and the last-refresh `HH:MM`
   - train #1 large planned `scheduled` time, with red `+Xm` or size-1 `ODWOLANY` beside it when needed, and no clipping at 212 px. A delayed train keeps the planned clock in red
   - train #2 smaller planned `scheduled` time, with red `+Xm` or `ODW` beside it when needed
   - no carrier, train number, platform, track, or `in_minutes` on screen
   - `Brak pociagow` when the API returns an empty list
   - `BLAD POLACZENIA` with the API stopped or the SSID wrong, then a new wake about 5 minutes later
   - a second identical error wake that does not flicker the panel
5. Serial log must show Wi-Fi connect, HTTP status, parse result, whether the panel refreshed, `in_minutes` of the sleep target, computed sleep seconds, then silence until the next timer wake.
6. Day and night, confirm that an unchanged hashed summary skips `display.display()`. Confirm a redraw when a train departs, a delay changes, or a cancellation changes. Confirm sleep follows §6.3: about T-30 when the next train is more than 30 min away, T+1 inside the last 30 min, 60 min when empty or overnight-capped, and 5 min after an error.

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
- [ ] Live `GET /api/v1/departures?limit=2` renders on the 212×104 panel with the layout in §5.
- [ ] The panel shows only the two planned `scheduled` times plus delay/cancellation status. A delayed train keeps that planned time in red with a `+Xm` badge. Carrier, train number, platform, track, and `in_minutes` stay off screen.
- [ ] Train #1 status text, including `ODWOLANY`, fits inside 212 px with zero clipping.
- [ ] Wi-Fi is disconnected before deep sleep. Error paths sleep 5 minutes and do not retry in a tight loop.
- [ ] Sleep duration comes from `compute_sleep_seconds` and the next non-cancelled `in_minutes`. `in_minutes` is parsed, never drawn, and never hashed. It still follows the effective `departure_at`, so a delayed train keeps the board asleep until that train actually departs.
- [ ] Day and night, matching `screen_kind` and content hash skip `display.display()`. Cold boot, hash/kind change, and error recovery redraw. Repeated identical errors skip redraw.
- [ ] `PLK_API_KEY` is unused by the firmware and remains only on the API host.
