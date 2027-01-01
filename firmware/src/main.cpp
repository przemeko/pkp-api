#include <Arduino.h>
#include <string.h>
#include <WiFi.h>
#include <Inkplate.h>

#include "api_client.h"
#include "config.h"
#include "display_ui.h"
#include "secrets.h"

Inkplate display;

RTC_DATA_ATTR uint32_t last_content_hash = 0;
RTC_DATA_ATTR uint8_t last_screen_kind = SCREEN_KIND_NONE;
RTC_DATA_ATTR uint8_t rtc_ready = 0;
RTC_DATA_ATTR uint8_t last_error_pending = 0;
RTC_DATA_ATTR uint8_t last_error_kind = 0;
RTC_DATA_ATTR int16_t last_error_code = 0;
RTC_DATA_ATTR int16_t last_error_http_status = 0;
RTC_DATA_ATTR int16_t last_error_rssi = 0;
RTC_DATA_ATTR uint16_t last_error_wifi_ms = 0;
RTC_DATA_ATTR uint16_t last_error_count = 0;
RTC_DATA_ATTR uint16_t wake_boot_count = 0;

static void go_to_sleep(uint32_t seconds) {
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    Serial.printf("sleep_s: %lu\n", static_cast<unsigned long>(seconds));
    Serial.flush();
    esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
    esp_deep_sleep_start();
}

static unsigned connect_wifi() {
    WiFi.mode(WIFI_STA);
    WiFi.persistent(false);
    if (USE_STATIC_IP) {
        WiFi.config(STATIC_IP, STATIC_GATEWAY, STATIC_SUBNET, STATIC_DNS);
    }

    Serial.printf("WiFi SSID: %s\n", WIFI_SSID);
    Serial.printf("API_BASE_URL: %s\n", API_BASE_URL);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    unsigned long start_ms = millis();
    while (WiFi.status() != WL_CONNECTED) {
        if ((millis() - start_ms) >= static_cast<unsigned long>(WIFI_CONNECT_TIMEOUT_MS)) {
            Serial.println("WiFi timeout");
            return clamp_device_wifi_ms(static_cast<unsigned>(millis() - start_ms));
        }
        delay(100);
    }

    Serial.println("WiFi connected");
    return clamp_device_wifi_ms(static_cast<unsigned>(millis() - start_ms));
}

static void remember_screen(uint8_t screen_kind, uint32_t content_hash) {
    last_screen_kind = screen_kind;
    last_content_hash = content_hash;
    rtc_ready = 1;
}

static DeviceLastError load_last_error() {
    DeviceLastError err;
    err.pending = last_error_pending;
    err.kind = last_error_kind;
    err.code = last_error_code;
    err.http_status = last_error_http_status;
    err.rssi = last_error_rssi;
    err.wifi_ms = last_error_wifi_ms;
    err.count = last_error_count;
    return err;
}

static void save_last_error(const DeviceLastError *err) {
    last_error_pending = err->pending;
    last_error_kind = err->kind;
    last_error_code = static_cast<int16_t>(err->code);
    last_error_http_status = static_cast<int16_t>(err->http_status);
    last_error_rssi = static_cast<int16_t>(err->rssi);
    last_error_wifi_ms = static_cast<uint16_t>(err->wifi_ms);
    last_error_count = static_cast<uint16_t>(err->count);
}

static void fill_wifi_error(FetchResult *fetch) {
    fetch->ok = false;
    fetch->error_kind = ERROR_KIND_WIFI;
    fetch->http_status = 0;
    strncpy(fetch->screen_line1, "BLAD POLACZENIA", sizeof(fetch->screen_line1) - 1);
    strncpy(fetch->log_reason, "WIFI_TIMEOUT", sizeof(fetch->log_reason) - 1);
    format_connection_error_lines(
        "WIFI_TIMEOUT",
        fetch->screen_line2,
        sizeof(fetch->screen_line2),
        fetch->screen_line3,
        sizeof(fetch->screen_line3)
    );
}

static void last_error_fields_from_fetch(
    const FetchResult &fetch,
    int *code,
    int *http_status
) {
    *code = 0;
    *http_status = 0;
    if (fetch.error_kind == ERROR_KIND_HTTP && fetch.http_status <= 0) {
        *code = fetch.http_status;
        return;
    }
    if (fetch.http_status > 0) {
        *http_status = fetch.http_status;
    }
}

void setup() {
    Serial.begin(115200);
    delay(50);

    wake_boot_count = static_cast<uint16_t>(wake_boot_count + 1);

    display.begin();
    Serial.printf("panel: %d x %d\n", display.width(), display.height());
    if (display.width() != DISPLAY_WIDTH || display.height() != DISPLAY_HEIGHT) {
        Serial.println("unexpected panel size");
    }

    FetchResult fetch;
    memset(&fetch, 0, sizeof(fetch));

    bool is_error = false;
    uint8_t screen_kind = SCREEN_KIND_ERROR;
    uint32_t content_hash = 0;
    DeviceLastError last_error = load_last_error();

    unsigned wifi_ms = connect_wifi();
    if (WiFi.status() != WL_CONNECTED) {
        is_error = true;
        fill_wifi_error(&fetch);
        device_last_error_store_failure(
            &last_error, ERROR_KIND_WIFI, 0, 0, 0, wifi_ms
        );
        save_last_error(&last_error);
    } else {
        DeviceWakeInfo wake;
        wake.rssi = clamp_device_rssi(WiFi.RSSI());
        wake.wifi_ms = wifi_ms;
        wake.boot = wake_boot_count;

        if (!fetch_departures(&fetch, &wake, &last_error)) {
            is_error = true;
            Serial.printf("parse/fetch failed: %s\n", fetch.log_reason);
            int code = 0;
            int http_status = 0;
            last_error_fields_from_fetch(fetch, &code, &http_status);
            int rssi = 0;
            if (WiFi.status() == WL_CONNECTED) {
                rssi = WiFi.RSSI();
            }
            device_last_error_store_failure(
                &last_error,
                fetch.error_kind,
                code,
                http_status,
                rssi,
                wifi_ms
            );
            save_last_error(&last_error);
        } else {
            Serial.printf("parse ok, count=%d\n", fetch.response.count);
            device_last_error_clear(&last_error);
            save_last_error(&last_error);
        }
    }

    if (is_error) {
        screen_kind = SCREEN_KIND_ERROR;
        content_hash = content_hash_error(fetch.error_kind, fetch.http_status);
    } else {
        screen_kind = screen_kind_for_success(fetch.response);
        content_hash = content_hash_success(screen_kind, fetch.response);
    }

    bool refresh = should_refresh_panel(
        rtc_ready, last_screen_kind, last_content_hash, screen_kind, content_hash
    );
    Serial.printf("panel refresh: %s\n", refresh ? "yes" : "no");

    if (refresh) {
        if (is_error) {
            draw_error_screen(
                display, fetch.screen_line1, fetch.screen_line2, fetch.screen_line3
            );
        } else if (screen_kind == SCREEN_KIND_EMPTY) {
            draw_empty_screen(display, fetch.response);
        } else {
            draw_success_screen(display, fetch.response);
        }
        display.display();
    }

    remember_screen(screen_kind, content_hash);

    uint32_t sleep_s = compute_sleep_seconds(fetch.response, is_error);
    int target_in_minutes = is_error ? -1 : sleep_target_in_minutes(fetch.response);
    Serial.printf("sleep target in_minutes: %d\n", target_in_minutes);
    go_to_sleep(sleep_s);
}

void loop() {
}
