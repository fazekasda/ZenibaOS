// SPDX-License-Identifier: Apache-2.0
//
// Replays the draw calls the console fixture printed (test/console.py with
// ZENIBA_SHOTS set) into a 160 x 120 framebuffer with the badge's own font
// and fill (clockface.c), then through the panel conversion (frame.c), and
// writes what the 320 x 240 panel receives.
//
//   replay <output directory> < SHOT lines
//
//   SHOT F x y w h color         fill()
//   SHOT T x y scale color text  text()
//   SHOT P name                  present(): writes <name>.ppm
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "zb_clockface.h"
#include "zb_frame.h"

static uint16_t fb[ZB_LORES_PIXELS];
static uint16_t chunk[ZB_CHUNK_PIXELS];
static unsigned char panel[ZB_PANEL_HEIGHT][ZB_PANEL_WIDTH][3];

static void present(const char *dir, const char *name) {
    for (unsigned x = 0; x < ZB_LORES_WIDTH; x++) {
        zb_convert_column(fb, x, chunk);
        for (unsigned i = 0; i < ZB_CHUNK_PIXELS; i++) {
            // Big-endian RGB565 on the wire, one panel column after the other.
            const unsigned char *b = (const unsigned char *)&chunk[i];
            unsigned v = (unsigned)b[0] << 8 | b[1];
            unsigned char *p = panel[i % ZB_PANEL_HEIGHT][2 * x + i / ZB_PANEL_HEIGHT];
            p[0] = (unsigned char)((v >> 11) * 255 / 31);
            p[1] = (unsigned char)((v >> 5 & 63) * 255 / 63);
            p[2] = (unsigned char)((v & 31) * 255 / 31);
        }
    }
    char path[512];
    snprintf(path, sizeof path, "%s/%s.ppm", dir, name);
    FILE *f = fopen(path, "wb");
    if (!f || fprintf(f, "P6 %u %u 255\n", ZB_PANEL_WIDTH, ZB_PANEL_HEIGHT) < 0 ||
        fwrite(panel, sizeof panel, 1, f) != 1 || fclose(f)) {
        perror(path);
        exit(1);
    }
}

int main(int argc, char **argv) {
    char line[512];
    int shots = 0;
    if (argc != 2) {
        fprintf(stderr, "usage: replay <output directory>\n");
        return 2;
    }
    while (fgets(line, sizeof line, stdin)) {
        int x, y, w, h, at = 0;
        unsigned color;
        line[strcspn(line, "\n")] = '\0';
        if (sscanf(line, "SHOT F %d %d %d %d %u", &x, &y, &w, &h, &color) == 5) {
            zb_fill_rect(fb, x, y, w, h, (uint16_t)color);
        } else if (sscanf(line, "SHOT T %d %d %d %u%n", &x, &y, &w, &color, &at) == 4 && line[at] == ' ') {
            // The text starts after one space and may begin with more.
            zb_draw_text(fb, x, y, line + at + 1, w, (uint16_t)color);
        } else if (strncmp(line, "SHOT P ", 7) == 0) {
            present(argv[1], line + 7);
            shots++;
        } else {
            fprintf(stderr, "not a draw call: %s\n", line);
            return 1;
        }
    }
    printf("%d screens\n", shots);
    return shots ? 0 : 1;
}
