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

static void go_to_sleep(uint32_t seconds) {
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    Serial.printf("sleep_s: %lu\n", static_cast<unsigned long>(seconds));
    Serial.flush();
    esp_sleep_enable_timer_wakeup(static_cast<uint64_t>(seconds) * 1000000ULL);
    esp_deep_sleep_start();
}

static bool connect_wifi() {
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
            return false;
        }
        delay(100);
    }

    Serial.println("WiFi connected");
    return true;
}

static void remember_screen(uint8_t screen_kind, uint32_t content_hash) {
    last_screen_kind = screen_kind;
    last_content_hash = content_hash;
    rtc_ready = 1;
}

void setup() {
    Serial.begin(115200);
    delay(50);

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

    if (!connect_wifi()) {
        is_error = true;
        fetch.error_kind = ERROR_KIND_WIFI;
        strncpy(fetch.screen_line1, "BLAD POLACZENIA", sizeof(fetch.screen_line1) - 1);
        strncpy(fetch.screen_line2, "WiFi timeout retry 5 min", sizeof(fetch.screen_line2) - 1);
        strncpy(fetch.log_reason, "WiFi timeout", sizeof(fetch.log_reason) - 1);
    } else if (!fetch_departures(&fetch)) {
        is_error = true;
        Serial.printf("parse/fetch failed: %s\n", fetch.log_reason);
    } else {
        Serial.printf("parse ok, count=%d\n", fetch.response.count);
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
            draw_error_screen(display, fetch.screen_line1, fetch.screen_line2);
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
