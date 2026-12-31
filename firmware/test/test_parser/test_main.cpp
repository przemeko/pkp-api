#include <string.h>
#include <unity.h>

#include "api_client.h"
#include "display_ui.h"

void setUp(void) {}
void tearDown(void) {}

static const char TWO_ON_TIME[] =
    "{"
    "\"from\":\"Staniatki\","
    "\"to\":\"Krakow Glowny\","
    "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
    "\"departures\":["
    "{"
    "\"train_number\":\"43312\","
    "\"carrier\":\"KML\","
    "\"scheduled\":\"16:58\","
    "\"estimated\":\"17:03\","
    "\"departure_at\":\"2026-12-27T17:03:00+01:00\","
    "\"delay_min\":0,"
    "\"in_minutes\":11,"
    "\"platform\":\"1\","
    "\"track\":\"2\","
    "\"cancelled\":false"
    "},"
    "{"
    "\"train_number\":\"43314\","
    "\"carrier\":\"KML\","
    "\"scheduled\":\"17:40\","
    "\"estimated\":\"17:40\","
    "\"departure_at\":\"2026-12-27T17:40:00+01:00\","
    "\"delay_min\":0,"
    "\"in_minutes\":48,"
    "\"platform\":null,"
    "\"track\":null,"
    "\"cancelled\":false"
    "}"
    "]"
    "}";

static bool parse_ok(const char *json, DeparturesResponse *out) {
    return parse_departures_json(json, strlen(json), out);
}

static DeparturesResponse make_resp(int count, int in_minutes, bool cancelled0, bool cancelled1) {
    DeparturesResponse resp;
    memset(&resp, 0, sizeof(resp));
    strncpy(resp.generated_at, "2026-12-27T16:52:00+01:00", sizeof(resp.generated_at) - 1);
    resp.count = count;
    if (count >= 1) {
        strncpy(resp.departures[0].scheduled, "16:58", sizeof(resp.departures[0].scheduled) - 1);
        resp.departures[0].delay_min = 0;
        resp.departures[0].in_minutes = in_minutes;
        resp.departures[0].cancelled = cancelled0;
    }
    if (count >= 2) {
        strncpy(resp.departures[1].scheduled, "17:40", sizeof(resp.departures[1].scheduled) - 1);
        resp.departures[1].delay_min = 0;
        resp.departures[1].in_minutes = 40;
        resp.departures[1].cancelled = cancelled1;
    }
    return resp;
}

void test_parse_two_on_time_departures(void) {
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(TWO_ON_TIME, &resp));
    TEST_ASSERT_EQUAL_STRING("2026-12-27T16:52:00+01:00", resp.generated_at);
    TEST_ASSERT_EQUAL_INT(2, resp.count);
    TEST_ASSERT_EQUAL_STRING("16:58", resp.departures[0].scheduled);
    TEST_ASSERT_EQUAL_INT(0, resp.departures[0].delay_min);
    TEST_ASSERT_FALSE(resp.departures[0].cancelled);
    TEST_ASSERT_EQUAL_INT(11, resp.departures[0].in_minutes);
    TEST_ASSERT_EQUAL_STRING("17:40", resp.departures[1].scheduled);
    TEST_ASSERT_EQUAL_INT(48, resp.departures[1].in_minutes);
    TEST_ASSERT_FALSE(resp.has_perm_change_days);
    TEST_ASSERT_FALSE(resp.has_temp_change_days);
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
}

void test_parse_delayed_departure(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"estimated\":\"17:08\","
        "\"delay_min\":5,"
        "\"in_minutes\":16,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_EQUAL_INT(1, resp.count);
    TEST_ASSERT_EQUAL_STRING("16:58", resp.departures[0].scheduled);
    TEST_ASSERT_EQUAL_INT(5, resp.departures[0].delay_min);
    TEST_ASSERT_FALSE(resp.departures[0].cancelled);
    TEST_ASSERT_EQUAL_INT(16, resp.departures[0].in_minutes);
}

void test_parse_cancelled_departure(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"estimated\":\"17:03\","
        "\"delay_min\":0,"
        "\"in_minutes\":11,"
        "\"cancelled\":true"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_TRUE(resp.departures[0].cancelled);
    TEST_ASSERT_EQUAL_STRING("16:58", resp.departures[0].scheduled);
}

void test_parse_empty_departures(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T23:52:00+01:00\","
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_EQUAL_INT(0, resp.count);
}

void test_parse_one_departure(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"delay_min\":0,"
        "\"in_minutes\":11,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_EQUAL_INT(1, resp.count);
    TEST_ASSERT_EQUAL_STRING("16:58", resp.departures[0].scheduled);
}

void test_parse_missing_scheduled_is_error(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"estimated\":\"17:03\","
        "\"delay_min\":0,"
        "\"in_minutes\":11,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_FALSE(parse_ok(json, &resp));
}

void test_parse_missing_in_minutes_is_error(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"delay_min\":0,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_FALSE(parse_ok(json, &resp));
}

void test_parse_missing_delay_min_or_cancelled_is_error(void) {
    const char *missing_delay =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"in_minutes\":11,"
        "\"cancelled\":false"
        "}]"
        "}";
    const char *missing_cancelled =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"delay_min\":0,"
        "\"in_minutes\":11"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_FALSE(parse_ok(missing_delay, &resp));
    TEST_ASSERT_FALSE(parse_ok(missing_cancelled, &resp));
}

void test_parse_malformed_and_missing_fields(void) {
    DeparturesResponse resp;
    TEST_ASSERT_FALSE(parse_ok("{", &resp));
    TEST_ASSERT_FALSE(parse_ok("{\"departures\":[]}", &resp));
    TEST_ASSERT_FALSE(parse_ok("{\"generated_at\":\"2026-12-27T16:52:00+01:00\"}", &resp));
    TEST_ASSERT_FALSE(parse_ok(
        "{\"generated_at\":\"short\",\"departures\":[]}",
        &resp
    ));
}

void test_parse_ignores_extra_keys(void) {
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(TWO_ON_TIME, &resp));
    TEST_ASSERT_EQUAL_INT(2, resp.count);
    TEST_ASSERT_EQUAL_STRING("16:58", resp.departures[0].scheduled);
}

void test_parse_ignores_estimated_value(void) {
    const char *base =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"estimated\":\"17:03\","
        "\"delay_min\":5,"
        "\"in_minutes\":16,"
        "\"cancelled\":false"
        "}]"
        "}";
    const char *changed_estimated =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"estimated\":\"17:20\","
        "\"delay_min\":5,"
        "\"in_minutes\":16,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse a;
    DeparturesResponse b;
    TEST_ASSERT_TRUE(parse_ok(base, &a));
    TEST_ASSERT_TRUE(parse_ok(changed_estimated, &b));
    TEST_ASSERT_EQUAL_STRING("16:58", a.departures[0].scheduled);
    TEST_ASSERT_EQUAL_STRING("16:58", b.departures[0].scheduled);
    TEST_ASSERT_EQUAL_INT(a.departures[0].delay_min, b.departures[0].delay_min);
    TEST_ASSERT_EQUAL_INT(a.departures[0].in_minutes, b.departures[0].in_minutes);
}

void test_parse_truncates_to_two(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":["
        "{\"scheduled\":\"16:58\",\"delay_min\":0,\"in_minutes\":11,\"cancelled\":false},"
        "{\"scheduled\":\"17:40\",\"delay_min\":0,\"in_minutes\":48,\"cancelled\":false},"
        "{\"scheduled\":\"18:10\",\"delay_min\":0,\"in_minutes\":78,\"cancelled\":false}"
        "]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_EQUAL_INT(2, resp.count);
    TEST_ASSERT_EQUAL_STRING("16:58", resp.departures[0].scheduled);
    TEST_ASSERT_EQUAL_STRING("17:40", resp.departures[1].scheduled);
}

void test_parse_clamps_negative_in_minutes(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"delay_min\":0,"
        "\"in_minutes\":-4,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_EQUAL_INT(0, resp.departures[0].in_minutes);
}

void test_polish_to_ascii(void) {
    char out[32];
    polish_to_ascii("Staniątki", out, sizeof(out));
    TEST_ASSERT_EQUAL_STRING("Staniatki", out);

    polish_to_ascii("Kraków Główny", out, sizeof(out));
    TEST_ASSERT_EQUAL_STRING("Krakow Glowny", out);

    polish_to_ascii("KMŁ", out, sizeof(out));
    TEST_ASSERT_EQUAL_STRING("KML", out);

    polish_to_ascii("ĄĆĘŁŃÓŚŹŻ", out, sizeof(out));
    TEST_ASSERT_EQUAL_STRING("ACELNOSZZ", out);

    polish_to_ascii("ASCII-only 17:03", out, sizeof(out));
    TEST_ASSERT_EQUAL_STRING("ASCII-only 17:03", out);
}

void test_sleep_interval_cases(void) {
    DeparturesResponse overnight = make_resp(1, 330, false, false);
    TEST_ASSERT_EQUAL_UINT32(3600, compute_sleep_seconds(overnight, false));

    DeparturesResponse m45 = make_resp(1, 45, false, false);
    TEST_ASSERT_EQUAL_UINT32(900, compute_sleep_seconds(m45, false));

    DeparturesResponse m31 = make_resp(1, 31, false, false);
    TEST_ASSERT_EQUAL_UINT32(60, compute_sleep_seconds(m31, false));

    DeparturesResponse m30 = make_resp(1, 30, false, false);
    TEST_ASSERT_EQUAL_UINT32(1860, compute_sleep_seconds(m30, false));

    DeparturesResponse m12 = make_resp(1, 12, false, false);
    TEST_ASSERT_EQUAL_UINT32(780, compute_sleep_seconds(m12, false));

    DeparturesResponse m0 = make_resp(1, 0, false, false);
    TEST_ASSERT_EQUAL_UINT32(60, compute_sleep_seconds(m0, false));

    DeparturesResponse cancelled_then_next = make_resp(2, 11, true, false);
    TEST_ASSERT_EQUAL_UINT32(600, compute_sleep_seconds(cancelled_then_next, false));

    DeparturesResponse all_cancelled = make_resp(2, 11, true, true);
    TEST_ASSERT_EQUAL_UINT32(3600, compute_sleep_seconds(all_cancelled, false));

    DeparturesResponse empty = make_resp(0, 0, false, false);
    TEST_ASSERT_EQUAL_UINT32(3600, compute_sleep_seconds(empty, false));

    TEST_ASSERT_EQUAL_UINT32(300, compute_sleep_seconds(m12, true));
}

void test_parse_change_fields_present(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"perm_change_days\":73,"
        "\"temp_change_days\":10,"
        "\"temp_change_until\":null,"
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_TRUE(resp.has_perm_change_days);
    TEST_ASSERT_EQUAL_INT(73, resp.perm_change_days);
    TEST_ASSERT_TRUE(resp.has_temp_change_days);
    TEST_ASSERT_EQUAL_INT(10, resp.temp_change_days);
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
}

void test_parse_temp_change_until(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2027-01-20T08:00:00+01:00\","
        "\"perm_change_days\":53,"
        "\"temp_change_days\":null,"
        "\"temp_change_until\":\"6.02\","
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_TRUE(resp.has_perm_change_days);
    TEST_ASSERT_EQUAL_INT(53, resp.perm_change_days);
    TEST_ASSERT_FALSE(resp.has_temp_change_days);
    TEST_ASSERT_EQUAL_STRING("6.02", resp.temp_change_until);
}

void test_parse_change_fields_all_null(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"perm_change_days\":null,"
        "\"temp_change_days\":null,"
        "\"temp_change_until\":null,"
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_FALSE(resp.has_perm_change_days);
    TEST_ASSERT_FALSE(resp.has_temp_change_days);
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
}

void test_parse_change_fields_wrong_types_are_null(void) {
    const char *as_string =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"perm_change_days\":\"73\","
        "\"temp_change_days\":true,"
        "\"temp_change_until\":1.5,"
        "\"departures\":[]"
        "}";
    const char *as_float =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"perm_change_days\":1.5,"
        "\"temp_change_days\":1.5,"
        "\"temp_change_until\":\"6.02\","
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(as_string, &resp));
    TEST_ASSERT_FALSE(resp.has_perm_change_days);
    TEST_ASSERT_FALSE(resp.has_temp_change_days);
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);

    TEST_ASSERT_TRUE(parse_ok(as_float, &resp));
    TEST_ASSERT_FALSE(resp.has_perm_change_days);
    TEST_ASSERT_FALSE(resp.has_temp_change_days);
    TEST_ASSERT_EQUAL_STRING("6.02", resp.temp_change_until);
}

void test_parse_negative_change_days_are_null(void) {
    const char *json =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"perm_change_days\":-1,"
        "\"temp_change_days\":-3,"
        "\"temp_change_until\":null,"
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(json, &resp));
    TEST_ASSERT_FALSE(resp.has_perm_change_days);
    TEST_ASSERT_FALSE(resp.has_temp_change_days);
}

void test_parse_temp_change_until_rejects_bad_shapes(void) {
    const char *too_long =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"temp_change_until\":\"06.02.27\","
        "\"departures\":[]"
        "}";
    const char *short_month =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"temp_change_until\":\"6.2\","
        "\"departures\":[]"
        "}";
    const char *full_date =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"temp_change_until\":\"06.02.2027\","
        "\"departures\":[]"
        "}";
    const char *dashed =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"temp_change_until\":\"6-02\","
        "\"departures\":[]"
        "}";
    const char *accepted =
        "{"
        "\"generated_at\":\"2026-12-31T08:00:00+01:00\","
        "\"temp_change_until\":\"30.11\","
        "\"departures\":[]"
        "}";
    DeparturesResponse resp;
    TEST_ASSERT_TRUE(parse_ok(too_long, &resp));
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
    TEST_ASSERT_TRUE(parse_ok(short_month, &resp));
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
    TEST_ASSERT_TRUE(parse_ok(full_date, &resp));
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
    TEST_ASSERT_TRUE(parse_ok(dashed, &resp));
    TEST_ASSERT_EQUAL_STRING("", resp.temp_change_until);
    TEST_ASSERT_TRUE(parse_ok(accepted, &resp));
    TEST_ASSERT_EQUAL_STRING("30.11", resp.temp_change_until);
}

void test_content_hash_ignores_volatile_fields(void) {
    const char *base =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"train_number\":\"43312\","
        "\"carrier\":\"KML\","
        "\"scheduled\":\"16:58\","
        "\"estimated\":\"17:03\","
        "\"delay_min\":0,"
        "\"in_minutes\":11,"
        "\"platform\":\"1\","
        "\"track\":\"2\","
        "\"cancelled\":false"
        "}]"
        "}";
    const char *changed_volatile =
        "{"
        "\"generated_at\":\"2026-12-27T16:57:00+01:00\","
        "\"departures\":[{"
        "\"train_number\":\"99999\","
        "\"carrier\":\"PR\","
        "\"scheduled\":\"16:58\","
        "\"estimated\":\"17:20\","
        "\"delay_min\":0,"
        "\"in_minutes\":6,"
        "\"platform\":\"2\","
        "\"track\":\"4\","
        "\"cancelled\":false"
        "}]"
        "}";

    DeparturesResponse a;
    DeparturesResponse b;
    TEST_ASSERT_TRUE(parse_ok(base, &a));
    TEST_ASSERT_TRUE(parse_ok(changed_volatile, &b));

    uint8_t kind_a = screen_kind_for_success(a);
    uint8_t kind_b = screen_kind_for_success(b);
    TEST_ASSERT_EQUAL_UINT8(kind_a, kind_b);
    TEST_ASSERT_EQUAL_UINT32(
        content_hash_success(kind_a, a),
        content_hash_success(kind_b, b)
    );
}

void test_content_hash_changes_with_visible_fields(void) {
    DeparturesResponse base = make_resp(1, 11, false, false);
    uint8_t kind = screen_kind_for_success(base);
    uint32_t hash = content_hash_success(kind, base);

    DeparturesResponse count_changed = make_resp(2, 11, false, false);
    TEST_ASSERT_NOT_EQUAL(
        hash,
        content_hash_success(screen_kind_for_success(count_changed), count_changed)
    );

    DeparturesResponse scheduled_changed = base;
    strncpy(scheduled_changed.departures[0].scheduled, "17:08", 5);
    TEST_ASSERT_NOT_EQUAL(hash, content_hash_success(kind, scheduled_changed));

    DeparturesResponse delay_changed = base;
    delay_changed.departures[0].delay_min = 5;
    TEST_ASSERT_NOT_EQUAL(hash, content_hash_success(kind, delay_changed));

    DeparturesResponse cancelled_changed = base;
    cancelled_changed.departures[0].cancelled = true;
    TEST_ASSERT_NOT_EQUAL(hash, content_hash_success(kind, cancelled_changed));
}

void test_content_hash_includes_change_fields(void) {
    DeparturesResponse base = make_resp(1, 11, false, false);
    uint8_t kind = screen_kind_for_success(base);
    uint32_t hash = content_hash_success(kind, base);

    DeparturesResponse same_countdown = base;
    same_countdown.has_perm_change_days = true;
    same_countdown.perm_change_days = 73;
    same_countdown.has_temp_change_days = true;
    same_countdown.temp_change_days = 10;
    uint32_t countdown_hash = content_hash_success(kind, same_countdown);
    TEST_ASSERT_NOT_EQUAL(hash, countdown_hash);

    DeparturesResponse perm_changed = same_countdown;
    perm_changed.perm_change_days = 72;
    TEST_ASSERT_NOT_EQUAL(countdown_hash, content_hash_success(kind, perm_changed));

    DeparturesResponse temp_changed = same_countdown;
    temp_changed.temp_change_days = 9;
    TEST_ASSERT_NOT_EQUAL(countdown_hash, content_hash_success(kind, temp_changed));

    DeparturesResponse until_changed = same_countdown;
    until_changed.has_temp_change_days = false;
    strncpy(until_changed.temp_change_until, "6.02", sizeof(until_changed.temp_change_until) - 1);
    TEST_ASSERT_NOT_EQUAL(countdown_hash, content_hash_success(kind, until_changed));

    const char *absent =
        "{"
        "\"generated_at\":\"2026-12-27T16:52:00+01:00\","
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"delay_min\":0,"
        "\"in_minutes\":11,"
        "\"cancelled\":false"
        "}]"
        "}";
    const char *explicit_null =
        "{"
        "\"generated_at\":\"2026-12-27T16:57:00+01:00\","
        "\"perm_change_days\":null,"
        "\"temp_change_days\":null,"
        "\"temp_change_until\":null,"
        "\"departures\":[{"
        "\"scheduled\":\"16:58\","
        "\"delay_min\":0,"
        "\"in_minutes\":6,"
        "\"cancelled\":false"
        "}]"
        "}";
    DeparturesResponse a;
    DeparturesResponse b;
    TEST_ASSERT_TRUE(parse_ok(absent, &a));
    TEST_ASSERT_TRUE(parse_ok(explicit_null, &b));
    TEST_ASSERT_EQUAL_UINT32(
        content_hash_success(screen_kind_for_success(a), a),
        content_hash_success(screen_kind_for_success(b), b)
    );

    DeparturesResponse empty_a = make_resp(0, 0, false, false);
    DeparturesResponse empty_b = empty_a;
    empty_b.has_perm_change_days = true;
    empty_b.perm_change_days = 73;
    TEST_ASSERT_NOT_EQUAL(
        content_hash_success(SCREEN_KIND_EMPTY, empty_a),
        content_hash_success(SCREEN_KIND_EMPTY, empty_b)
    );

    DeparturesResponse sleep_base = make_resp(1, 12, false, false);
    DeparturesResponse sleep_changed = sleep_base;
    sleep_changed.has_perm_change_days = true;
    sleep_changed.perm_change_days = 3;
    TEST_ASSERT_EQUAL_UINT32(
        compute_sleep_seconds(sleep_base, false),
        compute_sleep_seconds(sleep_changed, false)
    );
}

void test_format_change_cell_cases(void) {
    ChangeCellView missing = format_change_cell(false, 0, nullptr);
    TEST_ASSERT_EQUAL_STRING("-", missing.text);
    TEST_ASSERT_EQUAL_UINT8(2, missing.size);
    TEST_ASSERT_FALSE(missing.red);

    ChangeCellView day0 = format_change_cell(true, 0, nullptr);
    TEST_ASSERT_EQUAL_STRING("dzis", day0.text);
    TEST_ASSERT_EQUAL_UINT8(2, day0.size);
    TEST_ASSERT_TRUE(day0.red);

    ChangeCellView day7 = format_change_cell(true, 7, nullptr);
    TEST_ASSERT_EQUAL_STRING("7d", day7.text);
    TEST_ASSERT_EQUAL_UINT8(2, day7.size);
    TEST_ASSERT_TRUE(day7.red);

    ChangeCellView day8 = format_change_cell(true, 8, nullptr);
    TEST_ASSERT_EQUAL_STRING("8d", day8.text);
    TEST_ASSERT_EQUAL_UINT8(2, day8.size);
    TEST_ASSERT_FALSE(day8.red);

    ChangeCellView day73 = format_change_cell(true, 73, nullptr);
    TEST_ASSERT_EQUAL_STRING("73d", day73.text);
    TEST_ASSERT_FALSE(day73.red);

    ChangeCellView day343 = format_change_cell(true, 343, nullptr);
    TEST_ASSERT_EQUAL_STRING("343d", day343.text);
    TEST_ASSERT_FALSE(day343.red);

    ChangeCellView until_short = format_change_cell(true, 10, "6.02");
    TEST_ASSERT_EQUAL_STRING("do 6.02", until_short.text);
    TEST_ASSERT_EQUAL_UINT8(1, until_short.size);
    TEST_ASSERT_TRUE(until_short.red);

    ChangeCellView until_long = format_change_cell(false, 0, "30.11");
    TEST_ASSERT_EQUAL_STRING("do 30.11", until_long.text);
    TEST_ASSERT_EQUAL_UINT8(1, until_long.size);
    TEST_ASSERT_TRUE(until_long.red);

    TEST_ASSERT_TRUE(strlen(missing.text) <= 8);
    TEST_ASSERT_TRUE(strlen(day0.text) <= 8);
    TEST_ASSERT_TRUE(strlen(day7.text) <= 8);
    TEST_ASSERT_TRUE(strlen(day8.text) <= 8);
    TEST_ASSERT_TRUE(strlen(day73.text) <= 8);
    TEST_ASSERT_TRUE(strlen(day343.text) <= 8);
    TEST_ASSERT_TRUE(strlen(until_short.text) <= 8);
    TEST_ASSERT_TRUE(strlen(until_long.text) <= 8);
}

void test_change_col_text_x_cases(void) {
    TEST_ASSERT_EQUAL_INT(168, change_col_text_x(36));
    TEST_ASSERT_EQUAL_INT(171, change_col_text_x(30));
    TEST_ASSERT_EQUAL_INT(162, change_col_text_x(48));
    TEST_ASSERT_EQUAL_INT(165, change_col_text_x(42));
    TEST_ASSERT_EQUAL_INT(180, change_col_text_x(12));
    TEST_ASSERT_EQUAL_INT(174, change_col_text_x(24));

    const int widths[] = {36, 30, 48, 42, 12, 24};
    for (size_t i = 0; i < sizeof(widths) / sizeof(widths[0]); ++i) {
        int x = change_col_text_x(widths[i]);
        TEST_ASSERT_TRUE(x >= 161);
        TEST_ASSERT_TRUE(x + widths[i] - 1 <= 210);
    }
}

void test_skip_refresh_rules(void) {
    DeparturesResponse resp = make_resp(1, 11, false, false);
    uint8_t kind = screen_kind_for_success(resp);
    uint32_t hash = content_hash_success(kind, resp);

    TEST_ASSERT_TRUE(should_refresh_panel(0, SCREEN_KIND_NONE, 0, kind, hash));
    TEST_ASSERT_FALSE(should_refresh_panel(1, kind, hash, kind, hash));

    TEST_ASSERT_TRUE(should_refresh_panel(1, kind, hash, SCREEN_KIND_EMPTY, hash));
    TEST_ASSERT_TRUE(should_refresh_panel(1, kind, hash, kind, hash ^ 1u));

    uint32_t error_hash = content_hash_error(ERROR_KIND_API, 503);
    TEST_ASSERT_TRUE(should_refresh_panel(1, SCREEN_KIND_ERROR, error_hash, kind, hash));
    TEST_ASSERT_FALSE(
        should_refresh_panel(1, SCREEN_KIND_ERROR, error_hash, SCREEN_KIND_ERROR, error_hash)
    );

    uint32_t other_error = content_hash_error(ERROR_KIND_API, 502);
    TEST_ASSERT_TRUE(
        should_refresh_panel(1, SCREEN_KIND_ERROR, error_hash, SCREEN_KIND_ERROR, other_error)
    );
}

int main(int argc, char **argv) {
    UNITY_BEGIN();
    RUN_TEST(test_parse_two_on_time_departures);
    RUN_TEST(test_parse_delayed_departure);
    RUN_TEST(test_parse_cancelled_departure);
    RUN_TEST(test_parse_empty_departures);
    RUN_TEST(test_parse_one_departure);
    RUN_TEST(test_parse_missing_scheduled_is_error);
    RUN_TEST(test_parse_missing_in_minutes_is_error);
    RUN_TEST(test_parse_missing_delay_min_or_cancelled_is_error);
    RUN_TEST(test_parse_malformed_and_missing_fields);
    RUN_TEST(test_parse_ignores_extra_keys);
    RUN_TEST(test_parse_ignores_estimated_value);
    RUN_TEST(test_parse_truncates_to_two);
    RUN_TEST(test_parse_clamps_negative_in_minutes);
    RUN_TEST(test_parse_change_fields_present);
    RUN_TEST(test_parse_temp_change_until);
    RUN_TEST(test_parse_change_fields_all_null);
    RUN_TEST(test_parse_change_fields_wrong_types_are_null);
    RUN_TEST(test_parse_negative_change_days_are_null);
    RUN_TEST(test_parse_temp_change_until_rejects_bad_shapes);
    RUN_TEST(test_polish_to_ascii);
    RUN_TEST(test_sleep_interval_cases);
    RUN_TEST(test_content_hash_ignores_volatile_fields);
    RUN_TEST(test_content_hash_changes_with_visible_fields);
    RUN_TEST(test_content_hash_includes_change_fields);
    RUN_TEST(test_format_change_cell_cases);
    RUN_TEST(test_change_col_text_x_cases);
    RUN_TEST(test_skip_refresh_rules);
    return UNITY_END();
}
