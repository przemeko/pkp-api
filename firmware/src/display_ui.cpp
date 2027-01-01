#include "display_ui.h"

#include <stdio.h>
#include <string.h>

#include "config.h"

struct PolishMap {
    unsigned char b0;
    unsigned char b1;
    char ascii;
};

static const PolishMap POLISH_MAP[] = {
    {0xC4, 0x85, 'a'}, {0xC4, 0x84, 'A'},
    {0xC4, 0x87, 'c'}, {0xC4, 0x86, 'C'},
    {0xC4, 0x99, 'e'}, {0xC4, 0x98, 'E'},
    {0xC5, 0x82, 'l'}, {0xC5, 0x81, 'L'},
    {0xC5, 0x84, 'n'}, {0xC5, 0x83, 'N'},
    {0xC3, 0xB3, 'o'}, {0xC3, 0x93, 'O'},
    {0xC5, 0x9B, 's'}, {0xC5, 0x9A, 'S'},
    {0xC5, 0xBA, 'z'}, {0xC5, 0xB9, 'Z'},
    {0xC5, 0xBC, 'z'}, {0xC5, 0xBB, 'Z'},
};

void polish_to_ascii(const char *input, char *output, size_t output_size) {
    if (output_size == 0) {
        return;
    }
    output[0] = '\0';
    if (input == nullptr) {
        return;
    }

    size_t written = 0;
    const unsigned char *bytes = reinterpret_cast<const unsigned char *>(input);
    while (*bytes != 0 && written + 1 < output_size) {
        if (*bytes < 0x80) {
            output[written++] = static_cast<char>(*bytes);
            bytes += 1;
            continue;
        }

        bool matched = false;
        if (bytes[1] != 0) {
            for (size_t i = 0; i < sizeof(POLISH_MAP) / sizeof(POLISH_MAP[0]); ++i) {
                if (bytes[0] == POLISH_MAP[i].b0 && bytes[1] == POLISH_MAP[i].b1) {
                    output[written++] = POLISH_MAP[i].ascii;
                    bytes += 2;
                    matched = true;
                    break;
                }
            }
        }
        if (!matched) {
            bytes += (*bytes >= 0xC0 && bytes[1] != 0) ? 2 : 1;
        }
    }
    output[written] = '\0';
}

ChangeCellView format_change_cell(bool has_days, int days, const char *until) {
    ChangeCellView view;
    memset(&view, 0, sizeof(view));
    view.size = 2;
    view.red = false;

    if (until != nullptr && until[0] != '\0') {
        snprintf(view.text, sizeof(view.text), "do %s", until);
        view.size = 1;
        view.red = true;
        return view;
    }

    if (!has_days || days < 0) {
        strncpy(view.text, "-", sizeof(view.text) - 1);
        return view;
    }

    if (days == 0) {
        strncpy(view.text, "dzis", sizeof(view.text) - 1);
        view.red = true;
        return view;
    }

    int shown = days;
    if (shown > 999) {
        shown = 999;
    }
    snprintf(view.text, sizeof(view.text), "%dd", shown);
    view.red = days <= CHANGE_ALERT_DAYS;
    return view;
}

int change_col_text_x(int text_width_px) {
    return CHANGE_COL_INNER_X + (CHANGE_COL_INNER_W - text_width_px) / 2;
}

#ifdef ARDUINO

#include "Inkplate.h"

static int text_width_px(const char *text, int size) {
    return static_cast<int>(strlen(text)) * 6 * size;
}

static void print_ascii(Inkplate &display, const char *text) {
    char ascii[64];
    polish_to_ascii(text, ascii, sizeof(ascii));
    display.print(ascii);
}

static void draw_header(Inkplate &display, const char *generated_at) {
    display.setTextWrap(false);
    display.setTextSize(1);
    display.setTextColor(INKPLATE2_BLACK);
    display.setCursor(2, 3);
    print_ascii(display, "STANIATKI -> KRAKOW");

    char clock[6];
    header_clock_from_generated_at(generated_at, clock);
    if (clock[0] != '\0') {
        display.setCursor(DISPLAY_WIDTH - 2 - text_width_px(clock, 1), 3);
        print_ascii(display, clock);
    }

    display.drawFastHLine(0, 14, DISPLAY_WIDTH, INKPLATE2_BLACK);
}

static uint16_t time_color(const Departure &dep) {
    if (dep.cancelled || dep.delay_min > 0) {
        return INKPLATE2_RED;
    }
    return INKPLATE2_BLACK;
}

static void draw_train1(Inkplate &display, const Departure &dep) {
    display.setTextSize(4);
    display.setTextColor(time_color(dep));
    display.setCursor(2, 22);
    print_ascii(display, dep.scheduled);

    if (dep.cancelled) {
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(TRAIN1_BADGE_X, TRAIN1_BADGE_Y);
        print_ascii(display, "ODWOLANY");
        return;
    }

    if (dep.delay_min > 0) {
        char status[12];
        snprintf(status, sizeof(status), "+%dm", dep.delay_min);
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(TRAIN1_BADGE_X, TRAIN1_BADGE_Y);
        print_ascii(display, status);
    }
}

static void draw_train2(Inkplate &display, const Departure &dep) {
    display.setTextSize(2);
    display.setTextColor(time_color(dep));
    display.setCursor(2, TRAIN2_Y);
    print_ascii(display, dep.scheduled);

    if (dep.cancelled) {
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(TRAIN2_BADGE_X, TRAIN2_Y);
        print_ascii(display, "ODW");
        return;
    }

    if (dep.delay_min > 0) {
        char status[12];
        snprintf(status, sizeof(status), "+%dm", dep.delay_min);
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(TRAIN2_BADGE_X, TRAIN2_Y);
        print_ascii(display, status);
    }
}

static void draw_change_cell(
    Inkplate &display,
    const ChangeCellView &view,
    int value_slot_y
) {
    char ascii[16];
    polish_to_ascii(view.text, ascii, sizeof(ascii));
    int width = text_width_px(ascii, view.size);
    int cursor_y = value_slot_y;
    if (view.size == 1) {
        cursor_y = value_slot_y + 4;
    }
    display.setTextSize(view.size);
    display.setTextColor(view.red ? INKPLATE2_RED : INKPLATE2_BLACK);
    display.setCursor(change_col_text_x(width), cursor_y);
    display.print(ascii);
}

static void draw_change_column(Inkplate &display, const DeparturesResponse &resp) {
    display.drawRect(CHANGE_COL_X, CHANGE_COL_Y, CHANGE_COL_W, CHANGE_COL_H, INKPLATE2_BLACK);
    display.drawFastHLine(CHANGE_COL_X, CHANGE_SEP_Y, CHANGE_COL_W, INKPLATE2_BLACK);

    display.setTextSize(1);
    display.setTextColor(INKPLATE2_BLACK);
    display.setCursor(change_col_text_x(text_width_px("ZMIANA", 1)), CHANGE_ROW1_INNER_Y + 8);
    print_ascii(display, "ZMIANA");
    display.setCursor(change_col_text_x(text_width_px("TYMCZ", 1)), CHANGE_ROW2_INNER_Y + 8);
    print_ascii(display, "TYMCZ");

    ChangeCellView perm = format_change_cell(
        resp.has_perm_change_days, resp.perm_change_days, nullptr
    );
    const char *until = resp.temp_change_until[0] != '\0' ? resp.temp_change_until : nullptr;
    ChangeCellView temp = format_change_cell(
        resp.has_temp_change_days, resp.temp_change_days, until
    );
    draw_change_cell(display, perm, 34);
    draw_change_cell(display, temp, 78);
}

void draw_success_screen(Inkplate &display, const DeparturesResponse &resp) {
    display.clearDisplay();
    display.fillScreen(INKPLATE2_WHITE);
    draw_header(display, resp.generated_at);
    if (resp.count >= 1) {
        draw_train1(display, resp.departures[0]);
    }
    if (resp.count >= 2) {
        draw_train2(display, resp.departures[1]);
    }
    draw_change_column(display, resp);
}

void draw_empty_screen(Inkplate &display, const DeparturesResponse &resp) {
    display.clearDisplay();
    display.fillScreen(INKPLATE2_WHITE);
    draw_header(display, resp.generated_at);

    display.setTextSize(2);
    display.setTextColor(INKPLATE2_BLACK);
    display.setCursor(2, 32);
    print_ascii(display, "Brak");
    display.setCursor(2, 52);
    print_ascii(display, "pociagow");

    char clock[6];
    header_clock_from_generated_at(resp.generated_at, clock);
    if (clock[0] != '\0') {
        display.setTextSize(1);
        display.setCursor(2, 72);
        print_ascii(display, clock);
    }
    draw_change_column(display, resp);
}

void draw_error_screen(
    Inkplate &display,
    const char *line1,
    const char *line2,
    const char *line3
) {
    display.clearDisplay();
    display.fillScreen(INKPLATE2_WHITE);
    display.setTextWrap(false);

    display.setTextSize(2);
    display.setTextColor(INKPLATE2_RED);
    display.setCursor(2, 28);
    print_ascii(display, line1);

    display.setTextSize(1);
    display.setTextColor(INKPLATE2_BLACK);
    display.setCursor(2, 52);
    print_ascii(display, line2);

    if (line3 != nullptr && line3[0] != '\0') {
        display.setCursor(2, 68);
        print_ascii(display, line3);
    }
}

#endif
