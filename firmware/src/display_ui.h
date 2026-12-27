#pragma once

#include <stddef.h>

#include "api_client.h"

void polish_to_ascii(const char *input, char *output, size_t output_size);

#ifdef ARDUINO
class Inkplate;
void draw_success_screen(Inkplate &display, const DeparturesResponse &resp);
void draw_empty_screen(Inkplate &display, const DeparturesResponse &resp);
void draw_error_screen(Inkplate &display, const char *line1, const char *line2);
#endif
