#include "display_ui.h"

#include <string.h>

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

#ifdef ARDUINO

#include <stdio.h>
#include <string.h>

#include "Inkplate.h"
#include "config.h"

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
    print_ascii(display, dep.estimated);

    if (dep.cancelled) {
        const char *status = "ODWOLANY";
        display.setTextSize(1);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(162, 34);
        print_ascii(display, status);
        return;
    }

    if (dep.delay_min > 0) {
        char status[12];
        snprintf(status, sizeof(status), "+%dm", dep.delay_min);
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(DISPLAY_WIDTH - 2 - text_width_px(status, 2), 30);
        print_ascii(display, status);
    }
}

static void draw_train2(Inkplate &display, const Departure &dep) {
    display.setTextSize(2);
    display.setTextColor(time_color(dep));
    display.setCursor(2, 74);
    print_ascii(display, dep.estimated);

    if (dep.cancelled) {
        const char *status = "ODW";
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(DISPLAY_WIDTH - 2 - text_width_px(status, 2), 74);
        print_ascii(display, status);
        return;
    }

    if (dep.delay_min > 0) {
        char status[12];
        snprintf(status, sizeof(status), "+%dm", dep.delay_min);
        display.setTextSize(2);
        display.setTextColor(INKPLATE2_RED);
        display.setCursor(DISPLAY_WIDTH - 2 - text_width_px(status, 2), 74);
        print_ascii(display, status);
    }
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
}

void draw_empty_screen(Inkplate &display, const DeparturesResponse &resp) {
    display.clearDisplay();
    display.fillScreen(INKPLATE2_WHITE);
    draw_header(display, resp.generated_at);

    const char *message = "Brak pociagow";
    display.setTextSize(2);
    display.setTextColor(INKPLATE2_BLACK);
    display.setCursor((DISPLAY_WIDTH - text_width_px(message, 2)) / 2, 44);
    print_ascii(display, message);

    char clock[6];
    header_clock_from_generated_at(resp.generated_at, clock);
    if (clock[0] != '\0') {
        display.setTextSize(1);
        display.setCursor((DISPLAY_WIDTH - text_width_px(clock, 1)) / 2, 66);
        print_ascii(display, clock);
    }
}

void draw_error_screen(Inkplate &display, const char *line1, const char *line2) {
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
}

#endif
