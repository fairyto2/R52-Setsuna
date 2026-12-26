/* EOS R5 Mark II 1.3.2. Reuse the V7.4.1 burst panel's two render layers
 * and its CtrlSrv event route. All drawing stays in owned GUI regions. */
#include <stdint.h>
#include <stddef.h>

#define FN(a,t) ((t)(uintptr_t)(a))
#define READ(a,t) (*(const volatile t *)(uintptr_t)(a))
typedef uint64_t (*Client)(void *, uint32_t, uint32_t, void *, void *);
typedef void (*Paint)(void *, void *, int, int, int, int);
typedef struct { int left, top, right, bottom; } Clip;
extern void *battery_region_create(int, int, int, int, Paint, void *, int);
extern void battery_clip_fill(void *, int, int, int, int, uint32_t, const Clip *);

/* Same GUI notification layout as v66_release/main/runtime/waku_message.c.
 * Scalar GUI values have bytes=0 and a pointer to scalar. Never treat an
 * ordinary battery *icon* notification as a percentage. */
typedef struct {
    uint32_t id, reserved;
    const uint8_t *data;
    uint32_t scalar, bytes;
} Property;
_Static_assert(sizeof(Property) == 24 && offsetof(Property, bytes) == 20, "FW132 GUI property");

enum {
    PROPERTY_EVENT = 0x10400001, BATTERY_REPORT = 0x8003001dU, UNKNOWN = 0xff,
    /* Share the calibrated top row of v72_dgo_rc2_15/buffer_bar.inc.
     * Coordinates are logical until the EVF layout origin is applied. */
    WIDTH = 64, HEIGHT = 32, X = 666 - WIDTH, REAR_Y = 46, EVF_Y = 28,
    FONT_H = 20, TEXT_Y = (HEIGHT - FONT_H) / 2, PAD = 3,
    DIGIT_STEP = 14, PERCENT_X = WIDTH - PAD - 16,
    CLEAR = 0x40000000, WHITE = 0x40000001
};
_Static_assert(PERCENT_X - 3 * DIGIT_STEP >= PAD, "100% must fit");

static struct {
    Client previous;
    void *regions[2];
    uint64_t last_report;
    volatile uint32_t level;
    uint32_t visible, evf;
} hud = {.level = UNKNOWN};

/* DIGIC X battery report header: pack count, then the first pack's charge
 * byte. Never guess a combined level for multiple packs. Do not retain a
 * pointer into the GUI-owned notification after the callback. */
static uint32_t percentage(const Property *property)
{
    const uint8_t *data = property->data;
    if (property->bytes < 27 || property->bytes > 256 ||
        (uintptr_t)data < 0x10000 || (uintptr_t)data > 0x5ffffffb ||
        data == (const uint8_t *)&property->scalar)
        return UNKNOWN;
    if (data[0] != 1 || data[1] || data[2] || data[3] || data[4] > 100)
        return UNKNOWN;
    return data[4];
}

#include "refresh.h"

/* Hand-drawn condensed figures in the style of the shooting counters.
 * One bit per GUI pixel, bit 0 on the left. Digits fit 12 columns
 * with a 2-pixel gap. The wider percent sign keeps its own fixed position. */
static const uint16_t glyphs[11][FONT_H] = {
    { /* 0 */
        0x00f0, 0x03fc, 0x07fe, 0x070e, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0e07,
        0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x070e, 0x07fe, 0x03fc, 0x00f0
    },
    { /* 1 */
        0x00c0, 0x00e0, 0x00f8, 0x00fc, 0x00fc, 0x00ec, 0x00e0, 0x00e0, 0x00e0, 0x00e0,
        0x00e0, 0x00e0, 0x00e0, 0x00e0, 0x00e0, 0x00e0, 0x00e0, 0x00e0, 0x00e0, 0x00e0
    },
    { /* 2 */
        0x00f0, 0x03fc, 0x07fe, 0x070e, 0x0e07, 0x0e07, 0x0e00, 0x0e00, 0x0700, 0x0780,
        0x03c0, 0x01e0, 0x00f0, 0x0078, 0x003c, 0x001e, 0x000e, 0x0fff, 0x0fff, 0x0fff
    },
    { /* 3 */
        0x00f8, 0x03fc, 0x07fe, 0x0707, 0x0e07, 0x0e00, 0x0e00, 0x0700, 0x03e0, 0x01e0,
        0x07e0, 0x0700, 0x0e00, 0x0e00, 0x0e00, 0x0e07, 0x0707, 0x07fe, 0x03fc, 0x00f8
    },
    { /* 4 */
        0x0780, 0x0780, 0x07c0, 0x07c0, 0x07e0, 0x07e0, 0x0770, 0x0770, 0x0738, 0x0738,
        0x071c, 0x071c, 0x070e, 0x0fff, 0x0fff, 0x0fff, 0x0700, 0x0700, 0x0700, 0x0700
    },
    { /* 5 */
        0x07fe, 0x07fe, 0x07fe, 0x000e, 0x000e, 0x000e, 0x00e7, 0x03ff, 0x07ff, 0x070f,
        0x0e00, 0x0e00, 0x0e00, 0x0e00, 0x0e00, 0x0e07, 0x070e, 0x07fe, 0x03fc, 0x00f0
    },
    { /* 6 */
        0x01f0, 0x03fc, 0x07fe, 0x070e, 0x0007, 0x0007, 0x0007, 0x01e7, 0x03ff, 0x07ff,
        0x070f, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x070e, 0x07fe, 0x03fc, 0x00f0
    },
    { /* 7 */
        0x0fff, 0x0fff, 0x0fff, 0x0e00, 0x0700, 0x0700, 0x0380, 0x0380, 0x01c0, 0x01c0,
        0x00e0, 0x00e0, 0x0070, 0x0070, 0x0038, 0x0038, 0x001c, 0x001c, 0x001c, 0x001c
    },
    { /* 8 */
        0x00f0, 0x03fc, 0x07fe, 0x070e, 0x070e, 0x070e, 0x070e, 0x039c, 0x03fc, 0x03fc,
        0x07fe, 0x070e, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x070e, 0x07fe, 0x03fc, 0x00f0
    },
    { /* 9 */
        0x00f0, 0x03fc, 0x07fe, 0x070e, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0e07, 0x0f0e,
        0x0ffe, 0x0ffc, 0x0e78, 0x0e00, 0x0e00, 0x0e00, 0x070e, 0x07fe, 0x03fc, 0x00f8
    },
    { /* % */
        0x601c, 0x703e, 0x3063, 0x1863, 0x1863, 0x0c63, 0x0e63, 0x063e, 0x031c, 0x0380,
        0x01c0, 0x38c0, 0x7c60, 0xc670, 0xc630, 0xc618, 0xc618, 0xc60c, 0x7c0e, 0x3806
    },
};

static void glyph(void *r, int x, unsigned digit, const Clip *clip)
{
    const uint16_t *rows = glyphs[digit];
    for (int row = 0; row < FONT_H; ) {
        int top = row;
        unsigned bits = rows[row++];
        /* Coalesce identical scan lines into rectangles for long strokes. */
        while (row < FONT_H && rows[row] == bits)
            ++row;
        int left = x;
        while (bits) {
            int gap = __builtin_ctz(bits);
            bits >>= gap;
            int width = __builtin_ctz(~bits);
            battery_clip_fill(r, left + gap, TEXT_Y + top, width, row - top, WHITE, clip);
            left += gap + width;
            bits >>= width;
        }
    }
}

static void draw(void *r, void *user, int x, int y, int w, int h)
{
    (void)user;
    if (w <= 0 || h <= 0 || x >= WIDTH || y >= HEIGHT || x <= -w || y <= -h)
        return;
    Clip clip = {x < 0 ? 0 : x, y < 0 ? 0 : y,
                 w > WIDTH - x ? WIDTH : x + w, h > HEIGHT - y ? HEIGHT : y + h};
    if (FN(0xe0b8d3d0, uint32_t (*)(void))() > 25)
        return;
    battery_clip_fill(r, 0, 0, WIDTH, HEIGHT, CLEAR, &clip);
    uint32_t n = hud.level;
    if (n > 100)
        return;
    int left = PERCENT_X - DIGIT_STEP * (n == 100 ? 3 : n >= 10 ? 2 : 1);
    /* Pick an opaque black from the current native palette for legibility
     * against a bright scene. Never hardcode a background palette index. */
    for (unsigned i = 2; i < 32; ++i) {
        if (FN(0xe0b8d3f0, uint32_t (*)(unsigned))(i) == 0xff000000U) {
            battery_clip_fill(r, left - PAD, TEXT_Y - PAD, WIDTH - left + PAD,
                              FONT_H + 2 * PAD, CLEAR | i, &clip);
            break;
        }
    }
    glyph(r, PERCENT_X, 10, &clip);
    int x_digit = PERCENT_X;
    do {
        x_digit -= DIGIT_STEP;
        glyph(r, x_digit, n % 10, &clip);
        n /= 10;
    } while (n);
}

static int live_handle(uintptr_t address)
{
    uintptr_t handle = READ(address, uintptr_t);
    return handle > 3 && !(handle & 1);
}

/* Match buffer_bar.inc's live-window and INFO checks, without its drive
 * mode or card-count restrictions. Single shots also need the battery HUD. */
static int shooting(void)
{
    if (live_handle(0x26a530) || live_handle(0x26a600) || live_handle(0x26b7c0))
        return 0;
    uintptr_t window = READ(0x1054d8, uintptr_t);
    if (window <= 3 || (window & 1) || READ(window, uintptr_t) != 0xe2cc5b50)
        return 0;
    uintptr_t region = READ(window + 8, uintptr_t);
    if (region <= 3 || (region & 1) || READ(region, uintptr_t) != 0xe2cf69e8 ||
        !READ(region + 8, uint32_t))
        return 0;
    if (FN(0xe06f5c60, uint32_t (*)(uint32_t))(1))
        return 1;
    const volatile uint32_t *temporary = FN(0xe07b7cd0, const volatile uint32_t *(*)(uint32_t))(9);
    return temporary && *temporary;
}

static void update(const Property *property)
{
    uint32_t before = hud.level;
    uint32_t sample = __atomic_load_n(&report_sample, __ATOMIC_ACQUIRE);
    static uint32_t consumed;
    if (property && property->id == BATTERY_REPORT) {
        hud.level = percentage(property);
        hud.last_report = FN(0xe139d440, uint64_t (*)(void))();
    } else if (sample != consumed) {
        hud.level = sample & 255;
        hud.last_report = FN(0xe139d440, uint64_t (*)(void))();
    } else if (before <= 100) {
        /* Expire a lost report stream. The same microsecond counter is
         * already used in the original CtrlSrv client and in DGO. */
        uint64_t now = FN(0xe139d440, uint64_t (*)(void))();
        if (now - hud.last_report >= 120000000)
            hud.level = UNKNOWN;
    }
    consumed = sample;
    unsigned live = shooting();
    __atomic_store_n(&report_wanted, live, __ATOMIC_RELEASE);
    unsigned show = hud.level <= 100 && live;
    if (!show && !hud.visible)
        return;
    unsigned evf = show ? FN(0xe064e020, uint32_t (*)(void))() == 1 : hud.evf;
    if (show == hud.visible && evf == hud.evf && before == hud.level)
        return;
    int x = X, y = REAR_Y;
    if (evf && !hud.evf) {
        FN(0xe0b830b0, void (*)(unsigned, int *, int *))(1, &x, &y);
        x += X;
        y += EVF_Y;
    }
    for (unsigned i = 0; i < 2; ++i) {
        void *r = hud.regions[i];
        if ((uintptr_t)r <= 3)
            continue;
        if (hud.visible && (!show || evf != hud.evf))
            FN(0xe0b940b0, void (*)(void *))(r);
        if (!show)
            continue;
        if (evf != hud.evf)
            FN(0xe0b93c90, uint32_t (*)(void *, int, int))(r, x, y);
        if (!hud.visible || evf != hud.evf)
            FN(0xe0b93f40, uint32_t (*)(void *))(r);
        else
            FN(0xe0b94180, void (*)(void *, int, int, int, int))(r, 0, 0, WIDTH, HEIGHT);
    }
    hud.visible = show;
    hud.evf = evf;
}

static uint64_t event(void *ctx, uint32_t kind, uint32_t arg, void *data, void *aux)
{
    uint64_t result = hud.previous(ctx, kind, arg, data, aux);
    if (kind == PROPERTY_EVENT)
        update(data);
    return result;
}

/* Called once in temp_gui_complete, after the burst panel has created both
 * of its own regions. Register the normal client even if allocation fails. */
uint64_t battery_install(Client previous, void *ctx)
{
    hud.previous = previous;
    for (int layer = 0; layer < 2; ++layer)
        hud.regions[layer] = battery_region_create(X, REAR_Y, WIDTH, HEIGHT, draw, NULL, layer);
    return FN(0xe0b81050, uint64_t (*)(Client, void *))(event, ctx);
}
