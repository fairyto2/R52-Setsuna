/* EOS R5 Mark II 1.3.2. Add a native caption to the shooting HUD from
 * the original CtrlSrv client's queued GUI event, after Canon's updates. */
#include <stdint.h>
#include <stddef.h>

#define FN(a,t) ((t)(uintptr_t)(a))
#define READ(a,t) (*(const volatile t *)(uintptr_t)(a))
typedef uint64_t (*Client)(void *, uint32_t, uint32_t, void *, void *);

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
    COUNTER = 0x3d, LABEL = 0xf430,
    /* Top-row geometry calibrated in v72_dgo_rc2_15/buffer_bar.inc. */
    RIGHT = 666, MAX_WIDTH = 96, HEIGHT = 32, REAR_Y = 46, EVF_Y = 28
};

static struct {
    Client previous;
    uintptr_t owner, widget;
    uint64_t last_report;
    uint32_t level, drawn, visible, evf;
    char text[5];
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

/* The label belongs to live-view resource 0x2f. Only the GUI client may
 * access it. Native children inherit the parent's clipping, display origin,
 * palette and lifetime. No private framebuffer, background or hit target. */
#define ITEM FN(0xe0b85cf0, uintptr_t (*)(uintptr_t, unsigned))
#define VISIBLE FN(0xe064de10, void (*)(uintptr_t, unsigned, unsigned))
#define PAINT FN(0xe0b85e60, void (*)(uintptr_t))

static int valid(uintptr_t handle)
{
    return handle > 0x19 && !(handle & 1);
}

static uintptr_t live_region(uintptr_t window)
{
    if (!valid(window) || READ(window, uintptr_t) != 0xe2cc5b50)
        return 0;
    uintptr_t region = READ(window + 8, uintptr_t);
    if (!valid(region) || READ(region, uintptr_t) != 0xe2cf69e8)
        return 0;
    return region;
}

/* See buffer_bar.inc. FW132 returns an address and a 16-bit byte count.
 * Copy scalar values immediately, never keep a pointer to another widget. */
static int scalar(uintptr_t window, unsigned id, unsigned key, unsigned bytes, uint32_t *out)
{
    uintptr_t address = 0;
    uint16_t size = 0;
    unsigned status = FN(0xe0b85b30, unsigned (*)(uintptr_t, unsigned, uintptr_t *,
                                                  uint16_t *, unsigned))
        (window, key, &address, &size, id);
    if (status || size != bytes || address < 0x10000 || (address & (bytes - 1)))
        return 0;
    *out = bytes == 1 ? READ(address, uint8_t) : READ(address, uint32_t);
    return 1;
}

static int shooting(uintptr_t window, uintptr_t region)
{
    if (!region || !READ(region + 8, uint32_t) ||
        valid(READ(0x26a530, uintptr_t)) || valid(READ(0x26a600, uintptr_t)) ||
        valid(READ(0x26b7c0, uintptr_t)))
        return 0;
    if (!FN(0xe06f5c60, uint32_t (*)(uint32_t))(1)) {
        const volatile uint32_t *temporary =
            FN(0xe07b7cd0, const volatile uint32_t *(*)(uint32_t))(9);
        if (!temporary || !*temporary)
            return 0;
    }
    /* Follow the native first row when present. Layouts without the
     * remaining-shots item still have the parent and INFO gates above. */
    uint32_t visible;
    return !scalar(window, COUNTER, 1, 4, &visible) || visible;
}

static unsigned set(uintptr_t window, unsigned key, const void *data, unsigned size)
{
    return FN(0xe0b85a80, unsigned (*)(uintptr_t, unsigned, const void *, unsigned, unsigned))
        (window, key, data, size, LABEL);
}

/* FW132 WinSys item wrapper, as in burst/menu_settings.inc. Class IDs
 * belong to the wrapped object, not the common wrapper vtable. */
static int is_text(uintptr_t wrapper)
{
    if (!valid(wrapper) || READ(wrapper, uintptr_t) != 0xe2cf5fb8)
        return 0;
    uintptr_t item = READ(wrapper + 8, uintptr_t);
    return valid(item) && READ(item, uint32_t) == 14;
}

/* Use only the scalar caption properties used by movie_size_window.c.
 * Borrow them from the row if both widgets have the same class. Otherwise
 * use the stock literal caption defaults (resource 0x251, item 8). */
static int style(uintptr_t window)
{
    static const struct {
        uint16_t key, size;
        uint32_t fallback;
    } fields[] = {
        {0x300, 4, 0}, {0x400, 4, 0}, {0xe00, 4, 1}, {0x1500, 1, 0xfe},
        {0x800, 4, 0x50000001}, {0xf00, 4, 0x50000001}
    };
    int same = is_text(ITEM(window, COUNTER));
    for (unsigned i = 0; i < sizeof fields / sizeof fields[0]; ++i) {
        unsigned key = fields[i].key, bytes = fields[i].size;
        uint32_t value;
        if (same && scalar(window, COUNTER, key, bytes, &value) &&
            !set(window, key, &value, bytes))
            continue;
        if (set(window, key, &fields[i].fallback, bytes))
            return 0;
    }
    return 1;
}

static int caption(uintptr_t window, unsigned level)
{
    char *p = hud.text;
    if (level == 100)
        *p++ = '1';
    if (level >= 10)
        *p++ = '0' + level / 10 % 10;
    *p++ = '0' + level % 10;
    *p++ = '%';
    *p++ = 0;
    /* FW132 literal text, including NUL. '%' never enters a formatter. */
    return !set(window, 11, hud.text, p - hud.text);
}

static int present(uintptr_t window, unsigned evf)
{
    int y = evf ? EVF_Y : REAR_Y;
    if (!hud.widget) {
        uintptr_t created = FN(0xe0b896e0, uintptr_t (*)(uintptr_t, unsigned, int, int,
                                                         int, int, unsigned))
            (window, 14, RIGHT - MAX_WIDTH, y, MAX_WIDTH, HEIGHT, LABEL);
        if (!valid(created))
            return 0;
        uintptr_t wrapper = ITEM(window, LABEL);
        if (!is_text(wrapper))
            return 0;
        hud.widget = wrapper;
        VISIBLE(window, LABEL, 0);
    }
    if ((!hud.visible || hud.drawn == UNKNOWN || hud.evf != evf) && !style(window))
        return 0;
    if (!caption(window, hud.level))
        return 0;
    /* As in native_ui.c, measure the shaped text before positioning.
     * The window already includes the EVF origin. */
    unsigned width = FN(0xe07706b0, unsigned (*)(uintptr_t, unsigned))(window, LABEL);
    if (!width || width > MAX_WIDTH)
        width = MAX_WIDTH;
    FN(0xe0b858d0, void (*)(uintptr_t, int, int, unsigned))(window, width, HEIGHT, LABEL);
    FN(0xe0b856a0, void (*)(uintptr_t, int, int, unsigned))(window, RIGHT - width, y, LABEL);
    return 1;
}

static void sync_label(uintptr_t window, int show)
{
    /* Never call through a stored handle. The GUI may rebuild its items
     * while reusing the same address for the parent. */
    if (window != hud.owner) {
        hud.owner = window;
        hud.widget = 0;
        hud.visible = 0;
        hud.drawn = UNKNOWN;
    }
    if (!window || (!show && !hud.widget))
        return;
    uintptr_t current = ITEM(window, LABEL);
    if (current != hud.widget) {
        hud.widget = 0;
        hud.visible = 0;
        hud.drawn = UNKNOWN;
        if (valid(current))  /* A foreign widget already owns our ID. */
            return;
    }
    /* An INFO change can reset item visibility without replacing the
     * window. Reconcile it even if the reported percentage did not change. */
    uint32_t visible;
    if (hud.widget && scalar(window, LABEL, 1, 4, &visible))
        hud.visible = !!visible;
    if (show) {
        unsigned evf = FN(0xe064e020, uint32_t (*)(void))() == 1;
        if (hud.visible && hud.evf == evf && hud.drawn == hud.level)
            return;
        if (present(window, evf)) {
            if (!hud.visible)
                VISIBLE(window, LABEL, 1);
            hud.visible = 1;
            hud.evf = evf;
            hud.drawn = hud.level;
            PAINT(window);
            return;
        }
    }
    hud.drawn = UNKNOWN;
    if (hud.visible) {
        hud.visible = 0;
        VISIBLE(window, LABEL, 0);
        PAINT(window);
    }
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
    uintptr_t window = READ(0x1054d8, uintptr_t);
    uintptr_t region = live_region(window);
    unsigned live = shooting(window, region);
    __atomic_store_n(&report_wanted, live, __ATOMIC_RELEASE);
    /* During layout changes a window may temporarily lack a usable region.
     * Do not paint it or give up the ID of a still attached caption. */
    if (region || window != hud.owner)
        sync_label(region ? window : 0, live && hud.level <= 100);
    else
        hud.drawn = UNKNOWN;
}

static uint64_t event(void *ctx, uint32_t kind, uint32_t arg, void *data, void *aux)
{
    uint64_t result = hud.previous(ctx, kind, arg, data, aux);
    if (kind == PROPERTY_EVENT)
        update(data);
    return result;
}

/* The original burst client still owns its two layers. */
uint64_t battery_install(Client previous, void *ctx)
{
    hud.previous = previous;
    return FN(0xe0b81050, uint64_t (*)(Client, void *))(event, ctx);
}
