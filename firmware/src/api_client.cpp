#include "api_client.h"

#include <stdio.h>
#include <string.h>

#include <ArduinoJson.h>

#ifdef ARDUINO
#include <HTTPClient.h>
#include <WiFi.h>

#include "secrets.h"
#endif

static void copy_cstr(char *dest, size_t dest_size, const char *src) {
    if (dest_size == 0) {
        return;
    }
    if (src == nullptr) {
        dest[0] = '\0';
        return;
    }
    strncpy(dest, src, dest_size - 1);
    dest[dest_size - 1] = '\0';
}

static uint32_t fnv1a32(const char *text) {
    uint32_t hash = 2166136261u;
    if (text == nullptr) {
        return hash;
    }
    for (const unsigned char *p = reinterpret_cast<const unsigned char *>(text); *p != 0; ++p) {
        hash ^= *p;
        hash *= 16777619u;
    }
    return hash;
}

static bool is_d_mm(const char *text) {
    if (text == nullptr) {
        return false;
    }
    size_t length = strlen(text);
    if (length < 4 || length > TEMP_CHANGE_UNTIL_MAX) {
        return false;
    }

    size_t index = 0;
    if (text[index] < '0' || text[index] > '9') {
        return false;
    }
    index += 1;
    if (text[index] >= '0' && text[index] <= '9') {
        index += 1;
    }
    if (text[index] != '.') {
        return false;
    }
    index += 1;
    if (text[index] < '0' || text[index] > '9') {
        return false;
    }
    index += 1;
    if (text[index] < '0' || text[index] > '9') {
        return false;
    }
    index += 1;
    return text[index] == '\0';
}

static void parse_optional_change_fields(JsonDocument &doc, DeparturesResponse *out) {
    if (doc["perm_change_days"].is<int>()) {
        int days = doc["perm_change_days"].as<int>();
        if (days >= 0) {
            out->has_perm_change_days = true;
            out->perm_change_days = days;
        }
    }
    if (doc["temp_change_days"].is<int>()) {
        int days = doc["temp_change_days"].as<int>();
        if (days >= 0) {
            out->has_temp_change_days = true;
            out->temp_change_days = days;
        }
    }
    if (doc["temp_change_until"].is<const char *>()) {
        const char *until = doc["temp_change_until"].as<const char *>();
        if (until != nullptr && is_d_mm(until)) {
            copy_cstr(out->temp_change_until, sizeof(out->temp_change_until), until);
        }
    }
}

static bool parse_kept_departure(JsonObject item, Departure *out) {
    if (item["scheduled"].isNull() || !item["scheduled"].is<const char *>()) {
        return false;
    }
    if (item["delay_min"].isNull() || !item["delay_min"].is<int>()) {
        return false;
    }
    if (item["cancelled"].isNull() || !item["cancelled"].is<bool>()) {
        return false;
    }
    if (item["in_minutes"].isNull() || !item["in_minutes"].is<int>()) {
        return false;
    }

    copy_cstr(out->scheduled, sizeof(out->scheduled), item["scheduled"].as<const char *>());
    out->delay_min = item["delay_min"].as<int>();
    out->cancelled = item["cancelled"].as<bool>();
    out->in_minutes = item["in_minutes"].as<int>();
    if (out->in_minutes < 0) {
        out->in_minutes = 0;
    }
    return true;
}

bool parse_departures_json(const char *json, size_t length, DeparturesResponse *out) {
    if (json == nullptr || out == nullptr || length == 0 || length > HTTP_BODY_MAX_BYTES) {
        return false;
    }

    JsonDocument doc;
    DeserializationError err = deserializeJson(doc, json, length);
    if (err || !doc.is<JsonObject>()) {
        return false;
    }

    if (!doc["generated_at"].is<const char *>()) {
        return false;
    }
    const char *generated_at = doc["generated_at"].as<const char *>();
    if (generated_at == nullptr || strlen(generated_at) < 16) {
        return false;
    }

    if (!doc["departures"].is<JsonArray>()) {
        return false;
    }

    memset(out, 0, sizeof(*out));
    copy_cstr(out->generated_at, sizeof(out->generated_at), generated_at);

    JsonArray departures = doc["departures"].as<JsonArray>();
    int kept = 0;
    for (JsonObject item : departures) {
        if (kept >= MAX_DEPARTURES) {
            break;
        }
        if (!parse_kept_departure(item, &out->departures[kept])) {
            return false;
        }
        kept += 1;
    }
    out->count = kept;
    parse_optional_change_fields(doc, out);
    return true;
}

bool extract_api_error(const char *json, size_t length, char *out, size_t out_size) {
    if (out == nullptr || out_size == 0) {
        return false;
    }
    out[0] = '\0';
    if (json == nullptr || length == 0 || length > HTTP_BODY_MAX_BYTES) {
        return false;
    }

    JsonDocument doc;
    if (deserializeJson(doc, json, length) || !doc.is<JsonObject>()) {
        return false;
    }
    if (!doc["error"].is<const char *>()) {
        return false;
    }
    copy_cstr(out, out_size, doc["error"].as<const char *>());
    return out[0] != '\0';
}

uint32_t compute_sleep_seconds(const DeparturesResponse &resp, bool is_error) {
    if (is_error) {
        return SLEEP_ERROR_S;
    }

    const Departure *target = nullptr;
    for (int i = 0; i < resp.count && i < MAX_DEPARTURES; ++i) {
        if (!resp.departures[i].cancelled) {
            target = &resp.departures[i];
            break;
        }
    }
    if (target == nullptr) {
        return SLEEP_EMPTY_S;
    }

    int minutes = target->in_minutes;
    if (minutes < 0) {
        minutes = 0;
    }

    if (minutes > PRE_DEPARTURE_WAKE_MIN) {
        int sleep_min = minutes - PRE_DEPARTURE_WAKE_MIN;
        if (sleep_min > (MAX_SLEEP_S / 60)) {
            sleep_min = MAX_SLEEP_S / 60;
        }
        return static_cast<uint32_t>(sleep_min) * 60u;
    }

    return static_cast<uint32_t>(minutes + POST_DEPARTURE_BUFFER_MIN) * 60u;
}

int sleep_target_in_minutes(const DeparturesResponse &resp) {
    for (int i = 0; i < resp.count && i < MAX_DEPARTURES; ++i) {
        if (!resp.departures[i].cancelled) {
            return resp.departures[i].in_minutes < 0 ? 0 : resp.departures[i].in_minutes;
        }
    }
    return -1;
}

uint8_t screen_kind_for_success(const DeparturesResponse &resp) {
    return resp.count <= 0 ? SCREEN_KIND_EMPTY : SCREEN_KIND_DEPARTURES;
}

uint32_t content_hash_success(uint8_t screen_kind, const DeparturesResponse &resp) {
    char canonical[160];
    int written = snprintf(canonical, sizeof(canonical), "k=%u|n=%d", screen_kind, resp.count);
    if (written < 0) {
        written = 0;
    }

    int count = resp.count;
    if (count > MAX_DEPARTURES) {
        count = MAX_DEPARTURES;
    }
    for (int i = 0; i < count; ++i) {
        int n = snprintf(
            canonical + written,
            sizeof(canonical) - static_cast<size_t>(written),
            "|%s,%d,%d",
            resp.departures[i].scheduled,
            resp.departures[i].delay_min,
            resp.departures[i].cancelled ? 1 : 0
        );
        if (n < 0) {
            break;
        }
        written += n;
        if (static_cast<size_t>(written) >= sizeof(canonical)) {
            break;
        }
    }

    char perm[12];
    char temp[12];
    const char *until = "-";
    if (resp.has_perm_change_days) {
        snprintf(perm, sizeof(perm), "%d", resp.perm_change_days);
    } else {
        copy_cstr(perm, sizeof(perm), "-");
    }
    if (resp.has_temp_change_days) {
        snprintf(temp, sizeof(temp), "%d", resp.temp_change_days);
    } else {
        copy_cstr(temp, sizeof(temp), "-");
    }
    if (resp.temp_change_until[0] != '\0') {
        until = resp.temp_change_until;
    }
    if (written >= 0 && static_cast<size_t>(written) < sizeof(canonical)) {
        snprintf(
            canonical + written,
            sizeof(canonical) - static_cast<size_t>(written),
            "|p=%s|t=%s|u=%s",
            perm,
            temp,
            until
        );
    }
    return fnv1a32(canonical);
}

uint32_t content_hash_error(uint8_t error_kind, int http_status) {
    char canonical[32];
    snprintf(canonical, sizeof(canonical), "k=%u|e=%u|s=%d", SCREEN_KIND_ERROR, error_kind, http_status);
    return fnv1a32(canonical);
}

bool should_refresh_panel(
    uint8_t rtc_ready,
    uint8_t last_screen_kind,
    uint32_t last_content_hash,
    uint8_t screen_kind,
    uint32_t content_hash
) {
    if (rtc_ready != 1) {
        return true;
    }
    if (last_screen_kind == SCREEN_KIND_ERROR && screen_kind != SCREEN_KIND_ERROR) {
        return true;
    }
    if (last_screen_kind != screen_kind || last_content_hash != content_hash) {
        return true;
    }
    return false;
}

void header_clock_from_generated_at(const char *generated_at, char out[6]) {
    out[0] = '\0';
    if (generated_at == nullptr || strlen(generated_at) < 16) {
        return;
    }
    memcpy(out, generated_at + 11, 5);
    out[5] = '\0';
}

#ifdef ARDUINO

static bool http_connect_failed(int code) {
    return code == HTTPC_ERROR_CONNECTION_REFUSED || code == HTTPC_ERROR_CONNECTION_LOST
        || code == HTTPC_ERROR_NOT_CONNECTED || code == HTTPC_ERROR_NO_HTTP_SERVER;
}

enum BodyReadStatus {
    BODY_OK = 0,
    BODY_TIMEOUT = 1,
    BODY_TOO_LARGE = 2,
};

static BodyReadStatus read_http_body(HTTPClient &http, char *body, size_t body_size, size_t *out_length) {
    *out_length = 0;
    WiFiClient *stream = http.getStreamPtr();
    if (stream == nullptr) {
        return BODY_TIMEOUT;
    }

    int declared = http.getSize();
    if (declared > static_cast<int>(HTTP_BODY_MAX_BYTES)) {
        return BODY_TOO_LARGE;
    }

    unsigned long start_ms = millis();
    while (http.connected() || stream->available()) {
        while (stream->available()) {
            if (*out_length >= HTTP_BODY_MAX_BYTES) {
                return BODY_TOO_LARGE;
            }
            int value = stream->read();
            if (value < 0) {
                break;
            }
            body[*out_length] = static_cast<char>(value);
            *out_length += 1;
        }
        if (declared >= 0 && static_cast<int>(*out_length) >= declared) {
            break;
        }
        if (!http.connected() && !stream->available()) {
            break;
        }
        if ((millis() - start_ms) > static_cast<unsigned long>(HTTP_READ_TIMEOUT_MS)) {
            return BODY_TIMEOUT;
        }
        delay(1);
    }

    if (*out_length >= body_size) {
        return BODY_TOO_LARGE;
    }
    body[*out_length] = '\0';
    if (declared >= 0 && static_cast<int>(*out_length) != declared && *out_length == 0) {
        return BODY_TIMEOUT;
    }
    return BODY_OK;
}

static void set_fetch_error(
    FetchResult *result,
    uint8_t error_kind,
    int http_status,
    const char *line1,
    const char *reason
) {
    result->ok = false;
    result->http_status = http_status;
    result->error_kind = error_kind;
    copy_cstr(result->screen_line1, sizeof(result->screen_line1), line1);
    copy_cstr(result->log_reason, sizeof(result->log_reason), reason);

    char line2[48];
    snprintf(line2, sizeof(line2), "%s retry 5 min", reason);
    copy_cstr(result->screen_line2, sizeof(result->screen_line2), line2);
}

bool fetch_departures(FetchResult *result) {
    memset(result, 0, sizeof(*result));

    char url[128];
    snprintf(url, sizeof(url), "%s/api/v1/departures?limit=%d", API_BASE_URL, MAX_DEPARTURES);

    HTTPClient http;
    http.setConnectTimeout(HTTP_CONNECT_TIMEOUT_MS);
    http.setTimeout(HTTP_READ_TIMEOUT_MS);
    http.setReuse(false);
    http.setUserAgent("Inkplate2/1.0");

    int status = 0;
    char body[HTTP_BODY_MAX_BYTES + 1];
    size_t body_length = 0;
    BodyReadStatus body_status = BODY_TIMEOUT;

    const int attempts = 1 + HTTP_CONNECT_RETRIES;
    for (int attempt = 0; attempt < attempts; ++attempt) {
        if (WiFi.status() != WL_CONNECTED) {
            set_fetch_error(result, ERROR_KIND_WIFI, 0, "BLAD POLACZENIA", "WiFi timeout");
            return false;
        }

        if (!http.begin(url)) {
            if (attempt + 1 < attempts) {
                continue;
            }
            set_fetch_error(result, ERROR_KIND_HTTP, 0, "BLAD POLACZENIA", "HTTP timeout");
            return false;
        }

        status = http.GET();
        if (status > 0) {
            body_status = read_http_body(http, body, sizeof(body), &body_length);
            http.end();
            break;
        }

        http.end();
        bool connect_failed = http_connect_failed(status) || WiFi.status() != WL_CONNECTED;
        if (connect_failed && attempt + 1 < attempts) {
            continue;
        }

        set_fetch_error(result, ERROR_KIND_HTTP, 0, "BLAD POLACZENIA", "HTTP timeout");
        return false;
    }

    result->http_status = status;
    Serial.printf("HTTP status: %d\n", status);

    if (status >= 200 && status < 300 && body_status == BODY_TIMEOUT) {
        set_fetch_error(result, ERROR_KIND_HTTP, status, "BLAD POLACZENIA", "HTTP timeout");
        return false;
    }

    if (status < 200 || status >= 300) {
        char api_error[48];
        char line1[24];
        snprintf(line1, sizeof(line1), "BLAD API %d", status);
        if (body_status == BODY_OK && extract_api_error(body, body_length, api_error, sizeof(api_error))) {
            Serial.printf("API error: %s\n", api_error);
            set_fetch_error(result, ERROR_KIND_API, status, line1, api_error);
        } else {
            set_fetch_error(result, ERROR_KIND_API, status, line1, "API");
        }
        return false;
    }

    if (body_status != BODY_OK || !parse_departures_json(body, body_length, &result->response)) {
        set_fetch_error(result, ERROR_KIND_JSON, status, "BLAD API", "JSON");
        return false;
    }

    result->ok = true;
    result->error_kind = 0;
    return true;
}

#endif
