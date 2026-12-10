// SPDX-License-Identifier: Apache-2.0
#include "zb_clockface.h"

#include <stddef.h>

#include "zb_buttons.h"
#include "zb_frame.h"

typedef struct {
    char ch;
    uint8_t rows[ZB_GLYPH_H];  // bit 4 is the leftmost column
} glyph_t;

static const glyph_t font[] = {
    {' ', {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00}},
    {'-', {0x00, 0x00, 0x00, 0x1f, 0x00, 0x00, 0x00}},
    {':', {0x00, 0x0c, 0x0c, 0x00, 0x0c, 0x0c, 0x00}},
    {'.', {0x00, 0x00, 0x00, 0x00, 0x00, 0x0c, 0x0c}},
    {'/', {0x01, 0x01, 0x02, 0x04, 0x08, 0x10, 0x10}},
    {'=', {0x00, 0x00, 0x1f, 0x00, 0x1f, 0x00, 0x00}},
    // Punctuation, in ASCII order. Every printable ASCII character has a
    // glyph; anything else draws unknown_glyph.
    {'!', {0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04}},
    {'"', {0x0a, 0x0a, 0x00, 0x00, 0x00, 0x00, 0x00}},
    {'#', {0x0a, 0x0a, 0x1f, 0x0a, 0x1f, 0x0a, 0x0a}},
    {'$', {0x04, 0x0f, 0x14, 0x0e, 0x15, 0x0f, 0x04}},
    {'%', {0x11, 0x12, 0x04, 0x08, 0x05, 0x0a, 0x11}},
    {'&', {0x0c, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0d}},
    {'\'', {0x04, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00}},
    {'(', {0x04, 0x08, 0x10, 0x10, 0x10, 0x08, 0x04}},
    {')', {0x10, 0x08, 0x04, 0x04, 0x04, 0x08, 0x10}},
    {'*', {0x00, 0x0a, 0x04, 0x1f, 0x04, 0x0a, 0x00}},
    {'+', {0x00, 0x04, 0x04, 0x1f, 0x04, 0x04, 0x00}},
    {',', {0x00, 0x00, 0x00, 0x00, 0x00, 0x0c, 0x08}},
    {';', {0x00, 0x0c, 0x0c, 0x00, 0x00, 0x0c, 0x08}},
    {'<', {0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02}},
    {'>', {0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08}},
    {'?', {0x0e, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04}},
    {'@', {0x0e, 0x11, 0x17, 0x15, 0x17, 0x10, 0x0e}},
    {'[', {0x0e, 0x08, 0x08, 0x08, 0x08, 0x08, 0x0e}},
    {'\\', {0x10, 0x10, 0x08, 0x04, 0x02, 0x01, 0x01}},
    {']', {0x0e, 0x02, 0x02, 0x02, 0x02, 0x02, 0x0e}},
    {'^', {0x04, 0x0a, 0x11, 0x00, 0x00, 0x00, 0x00}},
    {'_', {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1f}},
    {'`', {0x08, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00}},
    {'{', {0x06, 0x08, 0x08, 0x10, 0x08, 0x08, 0x06}},
    {'|', {0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
    {'}', {0x0c, 0x02, 0x02, 0x01, 0x02, 0x02, 0x0c}},
    {'~', {0x00, 0x00, 0x08, 0x15, 0x02, 0x00, 0x00}},
    {'0', {0x0e, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0e}},
    {'1', {0x04, 0x0c, 0x04, 0x04, 0x04, 0x04, 0x0e}},
    {'2', {0x0e, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1f}},
    {'3', {0x1f, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0e}},
    {'4', {0x02, 0x06, 0x0a, 0x12, 0x1f, 0x02, 0x02}},
    {'5', {0x1f, 0x10, 0x1e, 0x01, 0x01, 0x11, 0x0e}},
    {'6', {0x06, 0x08, 0x10, 0x1e, 0x11, 0x11, 0x0e}},
    {'7', {0x1f, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
    {'8', {0x0e, 0x11, 0x11, 0x0e, 0x11, 0x11, 0x0e}},
    {'9', {0x0e, 0x11, 0x11, 0x0f, 0x01, 0x02, 0x0c}},
    {'A', {0x0e, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11}},
    {'B', {0x1e, 0x11, 0x11, 0x1e, 0x11, 0x11, 0x1e}},
    {'C', {0x0e, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0e}},
    {'D', {0x1c, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1c}},
    {'E', {0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x1f}},
    {'F', {0x1f, 0x10, 0x10, 0x1e, 0x10, 0x10, 0x10}},
    {'G', {0x0e, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0f}},
    {'H', {0x11, 0x11, 0x11, 0x1f, 0x11, 0x11, 0x11}},
    {'I', {0x0e, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0e}},
    {'J', {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0c}},
    {'K', {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}},
    {'L', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1f}},
    {'M', {0x11, 0x1b, 0x15, 0x15, 0x11, 0x11, 0x11}},
    {'N', {0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11}},
    {'O', {0x0e, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e}},
    {'P', {0x1e, 0x11, 0x11, 0x1e, 0x10, 0x10, 0x10}},
    {'Q', {0x0e, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0d}},
    {'R', {0x1e, 0x11, 0x11, 0x1e, 0x14, 0x12, 0x11}},
    {'S', {0x0f, 0x10, 0x10, 0x0e, 0x01, 0x01, 0x1e}},
    {'T', {0x1f, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
    {'U', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0e}},
    {'V', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0a, 0x04}},
    {'W', {0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0a}},
    {'X', {0x11, 0x11, 0x0a, 0x04, 0x0a, 0x11, 0x11}},
    {'Y', {0x11, 0x11, 0x11, 0x0a, 0x04, 0x04, 0x04}},
    {'Z', {0x1f, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1f}},
};

static const uint8_t unknown_glyph[ZB_GLYPH_H] = {0x1f, 0x1f, 0x1f, 0x1f, 0x1f, 0x1f, 0x1f};

static const uint8_t *glyph_rows(char c) {
    if (c >= 'a' && c <= 'z') {
        c = (char)(c - 'a' + 'A');
    }
    for (size_t i = 0; i < sizeof(font) / sizeof(font[0]); i++) {
        if (font[i].ch == c) {
            return font[i].rows;
        }
    }
    return unknown_glyph;
}

void zb_fill_rect(uint16_t *fb, int x, int y, int w, int h, uint16_t color) {
    int x0 = x < 0 ? 0 : x;
    int y0 = y < 0 ? 0 : y;
    int x1 = x + w > (int)ZB_LORES_WIDTH ? (int)ZB_LORES_WIDTH : x + w;
    int y1 = y + h > (int)ZB_LORES_HEIGHT ? (int)ZB_LORES_HEIGHT : y + h;
    for (int row = y0; row < y1; row++) {
        uint16_t *line = fb + row * (int)ZB_LORES_WIDTH;
        for (int col = x0; col < x1; col++) {
            line[col] = color;
        }
    }
}

int zb_text_width(const char *text, int scale) {
    int n = 0;
    for (const char *p = text; *p; p++) {
        n++;
    }
    return n == 0 ? 0 : (n * (ZB_GLYPH_W + 1) - 1) * scale;
}

int zb_draw_text(uint16_t *fb, int x, int y, const char *text, int scale, uint16_t color) {
    int cx = x;
    for (const char *p = text; *p; p++) {
        const uint8_t *rows = glyph_rows(*p);
        for (int r = 0; r < ZB_GLYPH_H; r++) {
            for (int c = 0; c < ZB_GLYPH_W; c++) {
                if (rows[r] & (0x10u >> c)) {
                    zb_fill_rect(fb, cx + c * scale, y + r * scale, scale, scale, color);
                }
            }
        }
        cx += (ZB_GLYPH_W + 1) * scale;
    }
    return zb_text_width(text, scale);
}

static char *put_u32(char *p, uint32_t v) {
    char tmp[10];
    int n = 0;
    do {
        tmp[n++] = (char)('0' + v % 10u);
        v /= 10u;
    } while (v);
    while (n) {
        *p++ = tmp[--n];
    }
    return p;
}

static char *put_str(char *p, const char *s) {
    while (*s) {
        *p++ = *s++;
    }
    return p;
}

static void centered(uint16_t *fb, int y, const char *text, int scale, uint16_t color) {
    int x = ((int)ZB_LORES_WIDTH - zb_text_width(text, scale)) / 2;
    zb_draw_text(fb, x, y, text, scale, color);
}

void zb_clockface_render(uint16_t *fb, const zb_clockface_t *s) {
    const uint16_t bg = zb_rgb565(0, 0, 0);
    const uint16_t grey = zb_rgb565(128, 128, 128);
    const uint16_t white = zb_rgb565(255, 255, 255);
    const uint16_t green = zb_rgb565(0, 200, 0);
    const uint16_t amber = zb_rgb565(255, 176, 0);
    const uint16_t red = zb_rgb565(255, 0, 0);

    zb_fill_rect(fb, 0, 0, (int)ZB_LORES_WIDTH, (int)ZB_LORES_HEIGHT, bg);
    centered(fb, 3, "ZENIBA BOARD TEST", 1, grey);

    char line[48];  // longest: "IN " + 10 digits + " BUSY " + 10 digits
    bool have_time = s->rtc == ZB_RTC_OK || s->rtc == ZB_RTC_UNSET;
    uint16_t time_color = s->rtc == ZB_RTC_OK ? white : have_time ? amber : red;
    if (have_time) {
        char full[20];
        zb_time_format(&s->time, full, sizeof full);
        full[10] = '\0';
        centered(fb, 16, full, 1, grey);
        centered(fb, 28, full + 11, 3, time_color);
    } else {
        centered(fb, 28, "--:--:--", 3, time_color);
    }

    char *p = put_str(line, "RTC ");
    switch (s->rtc) {
    case ZB_RTC_OK:
        p = put_str(p, "OK");
        break;
    case ZB_RTC_UNSET:
        p = put_str(p, "UNSET - SET OVER USB");
        break;
    case ZB_RTC_INVALID:
        p = put_str(p, "INVALID");
        break;
    case ZB_RTC_IO_ERROR:
        p = put_str(p, "NO ANSWER");
        break;
    case ZB_RTC_NOT_INITIALIZED:
        p = put_str(p, "NOT STARTED");
        break;
    }
    *p = '\0';
    centered(fb, 56, line, 1, time_color);

    // Button boxes, in front panel order.
    static const struct {
        uint8_t bit;
        char label[2];
    } boxes[ZB_BUTTON_COUNT] = {
        {ZB_BUTTON_HOME, "H"}, {ZB_BUTTON_A, "A"},  {ZB_BUTTON_B, "B"},
        {ZB_BUTTON_C, "C"},    {ZB_BUTTON_UP, "U"}, {ZB_BUTTON_DOWN, "D"},
    };
    const int box_w = 22, box_h = 15, gap = 4, top = 70;
    int x = ((int)ZB_LORES_WIDTH - (int)ZB_BUTTON_COUNT * box_w - ((int)ZB_BUTTON_COUNT - 1) * gap) / 2;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        bool held = (s->buttons_held & boxes[i].bit) != 0;
        bool last = s->last_pressed == boxes[i].bit;
        uint16_t frame = last ? amber : grey;
        zb_fill_rect(fb, x, top, box_w, box_h, frame);
        zb_fill_rect(fb, x + 1, top + 1, box_w - 2, box_h - 2, held ? green : bg);
        zb_draw_text(fb, x + (box_w - ZB_GLYPH_W) / 2, top + (box_h - ZB_GLYPH_H) / 2,
                     boxes[i].label, 1, held ? bg : white);
        x += box_w + gap;
    }

    p = put_str(line, "IN ");
    p = put_u32(p, s->presses);
    p = put_str(p, " DMA ");
    p = put_u32(p, s->presses_by_context[ZB_PRESS_STREAMING]);
    *p = '\0';
    centered(fb, 94, line, 1, grey);

    p = put_str(line, "FRAME ");
    p = put_u32(p, s->frames);
    *p = '\0';
    centered(fb, 106, line, 1, grey);
}

zb_press_context_t zb_press_context(const zb_display_sample_t *before,
                                    const zb_display_sample_t *after) {
    if (before->state != after->state || before->frame_seq != after->frame_seq) {
        return ZB_PRESS_MIXED;
    }
    switch (before->state) {
    case ZB_DISPLAY_STATE_OFF:
        return ZB_PRESS_DISPLAY_OFF;
    case ZB_DISPLAY_STATE_IDLE:
        return ZB_PRESS_IDLE;
    case ZB_DISPLAY_STATE_WAIT_TE:
        return ZB_PRESS_WAIT_TE;
    case ZB_DISPLAY_STATE_STREAMING:
        if ((before->dma_busy && after->dma_busy) || after->chunks_done != before->chunks_done) {
            return ZB_PRESS_STREAMING;
        }
        return ZB_PRESS_UNCONFIRMED;
    }
    return ZB_PRESS_MIXED;
}

const char *zb_press_context_name(zb_press_context_t context) {
    switch (context) {
    case ZB_PRESS_DISPLAY_OFF:
        return "display-off";
    case ZB_PRESS_IDLE:
        return "idle";
    case ZB_PRESS_WAIT_TE:
        return "wait-te";
    case ZB_PRESS_STREAMING:
        return "streaming";
    case ZB_PRESS_MIXED:
        return "mixed";
    case ZB_PRESS_UNCONFIRMED:
        return "unconfirmed";
    case ZB_PRESS_CONTEXTS:
        break;
    }
    return "?";
}

void zb_clockface_count_presses(zb_clockface_t *s, uint8_t pressed, zb_press_context_t context) {
    unsigned n = 0;
    for (unsigned i = 0; i < ZB_BUTTON_COUNT; i++) {
        n += (pressed >> i) & 1u;
    }
    if (n == 0 || (unsigned)context >= ZB_PRESS_CONTEXTS) {
        return;
    }
    s->presses += n;
    s->presses_by_context[context] += n;
}
