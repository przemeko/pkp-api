#pragma once

#include <stddef.h>
#include <stdint.h>

#include "config.h"

struct Departure {
    char scheduled[6];
    int delay_min;
    int in_minutes;  // sleep calculation only; never rendered
    bool cancelled;
};

struct DeparturesResponse {
    char generated_at[32];
    Departure departures[MAX_DEPARTURES];
    int count;
    bool has_perm_change_days;
    int perm_change_days;
    bool has_temp_change_days;
    int temp_change_days;
    char temp_change_until[TEMP_CHANGE_UNTIL_MAX + 1];  // empty string = null
};

struct FetchResult {
    bool ok;
    int http_status;
    uint8_t error_kind;
    char screen_line1[24];
    char screen_line2[48];
    char log_reason[48];
    DeparturesResponse response;
};

bool parse_departures_json(const char *json, size_t length, DeparturesResponse *out);
bool extract_api_error(const char *json, size_t length, char *out, size_t out_size);

uint32_t compute_sleep_seconds(const DeparturesResponse &resp, bool is_error);
int sleep_target_in_minutes(const DeparturesResponse &resp);

uint8_t screen_kind_for_success(const DeparturesResponse &resp);
uint32_t content_hash_success(uint8_t screen_kind, const DeparturesResponse &resp);
uint32_t content_hash_error(uint8_t error_kind, int http_status);

bool should_refresh_panel(
    uint8_t rtc_ready,
    uint8_t last_screen_kind,
    uint32_t last_content_hash,
    uint8_t screen_kind,
    uint32_t content_hash
);

void header_clock_from_generated_at(const char *generated_at, char out[6]);

#ifdef ARDUINO
bool fetch_departures(FetchResult *result);
#endif
