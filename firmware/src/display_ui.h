#pragma once

#include <stddef.h>
#include <stdint.h>

#include "api_client.h"

struct ChangeCellView {
    char text[9];   // "do 30.11" = 8 chars + NUL
    uint8_t size;   // 1 or 2
    bool red;
};

void polish_to_ascii(const char *input, char *output, size_t output_size);
ChangeCellView format_change_cell(bool has_days, int days, const char *until);
int change_col_text_x(int text_width_px);

#ifdef ARDUINO
class Inkplate;
void draw_success_screen(Inkplate &display, const DeparturesResponse &resp);
void draw_empty_screen(Inkplate &display, const DeparturesResponse &resp);
void draw_error_screen(
    Inkplate &display,
    const char *line1,
    const char *line2,
    const char *line3
);
#endif
