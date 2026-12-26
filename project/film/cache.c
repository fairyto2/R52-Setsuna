/* FW 1.3.2, V7.4.2-dev. The serialized OGSettings worker owns publication.
 * Only the first native producer supplies the shared photo17 base. The
 * secondary producer can carry per-shot DGO changes and stays independent. */
#include "cache.h"
#include "image_worker.h"

/* Existing image_worker.c state, including the stock prepared-copy reader.
 * Addresses are pinned in project/release_slim/build.py. */
#define BANKS       (*(uint8_t **)0x3fee10)
#define PUBLISHED   ((uint64_t *)0x3fee18)
#define REQUESTED   ((uint64_t *)0x3fee20)
#define CLOCK_MS    ((uint32_t *)0x3fee28)
#define READER_BANK ((uint32_t *)0x3fee38)
#define LOAD(p)     __atomic_load_n((p), __ATOMIC_ACQUIRE)
#define STORE(p,v)  __atomic_store_n((p), (v), __ATOMIC_RELEASE)

typedef uint32_t Word __attribute__((may_alias));
_Static_assert(offsetof(LutState, header) % 4 == 0 && PLUT_HEADER % 4 == 0, "photo17 alignment");
_Static_assert(192 + PLUT_WORDS * 4 <= PHOTO_TABLE_BYTES, "photo17 bank size");
typedef struct {
    Word *raw, *result;
    const Word *address;
} History;

/* Each producer serializes only its own history. No callback waits on a
 * writer, the native scheduling path remains in charge of retry timing. */
static History history[3];  /* primary, secondary, primary shadow */
enum { WRITING = 1, MISSED = 2, RECOVERING = 4 };
static uint32_t lane[2], asked;
static uint32_t source_epoch, ready_epoch;
static uint64_t published_selection;

int film_worker_prepare(void) {
    /* Retain the original two work banks. The raw primary already lives in
     * photo.baseline. Five extra snapshots recognize in-place callbacks. */
    const uint32_t bytes = 2 * PHOTO_TABLE_BYTES + 5 * PLUT_WORDS * 4;
    BANKS = ((void *(*)(uint64_t))0xe144ba00)(bytes);
    if (!BANKS) return 0;
    Word *extra = (Word *)(BANKS + 2 * PHOTO_TABLE_BYTES);
    for (unsigned i = 0; i < 3; i++) {
        history[i].address = 0;
        history[i].raw = i ? extra + (2 * i - 1) * PLUT_WORDS : photo.baseline;
        history[i].result = extra + 2 * i * PLUT_WORDS;
    }
    return 1;
}

static int same(const Word *a, const Word *b, uint32_t n) {
    for (uint32_t i = 0; i < n; i++)
        if (a[i] != b[i]) return 0;
    return 1;
}

/* A native calculation can interrupt a worker snapshot. Use atomic words
 * even for a snapshot that will subsequently fail the epoch check. */
static void save_words(Word *out, const Word *in, uint32_t n) {
    for (uint32_t i = 0; i < n; i++)
        __atomic_store_n(out + i, in[i], __ATOMIC_RELAXED);
}

static void read_words(Word *out, const Word *in, uint32_t n) {
    for (uint32_t i = 0; i < n; i++)
        out[i] = __atomic_load_n(in + i, __ATOMIC_RELAXED);
}

static void recover(History *h, Word *words) {
    if (words == h->address && same(words, h->result, PLUT_WORDS))
        read_words(words, h->raw, PLUT_WORDS);
    h->address = 0;
}

int film_need_source(void) {
    uint32_t state = LOAD(&lane[0]);
    if ((state & WRITING) || (LOAD(&photo.have_baseline) && !(state & MISSED))) return 0;
    return !__atomic_exchange_n(&asked, 1, __ATOMIC_ACQ_REL);
}

static int source_pending(void) {
    return LOAD(&lane[0]) & (MISSED | RECOVERING);
}

static void finish(unsigned route) {
    /* A nested callback may have set MISSED during any stage of this write.
     * Preserve it until the next complete native recalculation. */
    __atomic_fetch_and(&lane[route], MISSED, __ATOMIC_RELEASE);
}

int film_capture(unsigned route, const void *descriptor, uint32_t *shadow, uint32_t packed) {
    if (!BANKS || !photo.baseline) return 0;
    uint32_t prior = LOAD(&lane[route]);
    uint32_t active = WRITING | ((prior & MISSED) ? RECOVERING : 0);
    if ((prior & WRITING) || !__atomic_compare_exchange_n(&lane[route], &prior, active,
            0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        if (!route) __atomic_fetch_or(&lane[0], MISSED, __ATOMIC_RELEASE);
        return 0;
    }
    Word *words = (Word *)((uintptr_t)descriptor + PLUT_HEADER);
    History *h = &history[route];
    recover(h, words);
    if (shadow) recover(&history[2], shadow);
    if (!route) {
        STORE(&asked, 0);
        Word *header = (Word *)photo.header;
        if (!LOAD(&photo.have_baseline) || !same(header, descriptor, PLUT_HEADER / 4)
                || !same(photo.baseline, words, PLUT_WORDS)) {
            uint32_t epoch = LOAD(&source_epoch);
            STORE(&source_epoch, epoch + 1);  /* odd while writing */
            __atomic_thread_fence(__ATOMIC_RELEASE);
            save_words(header, descriptor, PLUT_HEADER / 4);
            save_words(photo.baseline, words, PLUT_WORDS);
            STORE(&photo.have_baseline, 1);
            STORE(&source_epoch, epoch + 2);
        }
    }
    if (!(packed & 63u) || (packed & 63u) > PLUT_CAPACITY) {
        finish(route);
        return 0;
    }
    if (route) save_words(h->raw, words, PLUT_WORDS);
    if (shadow) save_words(history[2].raw, shadow, PLUT_WORDS);
    return 1;
}

void film_remember(unsigned route, uint32_t *words, uint32_t *shadow) {
    save_words(history[route].result, words, PLUT_WORDS);
    history[route].address = words;
    if (shadow) {
        save_words(history[2].result, shadow, PLUT_WORDS);
        history[2].address = shadow;
    }
    finish(route);
}

uint64_t film_published_selection(void) {
    return LOAD(&published_selection);
}

uint64_t film_consumer_token(void) {
    uint32_t ready = LOAD(&ready_epoch);
    uint64_t token = photo_prepared_token();
    if (ready != LOAD(&source_epoch) || source_pending()) return 0;
    return token;
}

void film_cache_tick(uint32_t now) {
    STORE(CLOCK_MS, now);
    uint64_t wanted = LOAD(REQUESTED);
    /* Publish the display immediately. Only the PLPF writer needs to wait
     * for photo_selection_settled() after a Q dial or tone edit. */
    if (!photo.ready || photo.fault || !(wanted & PHOTO_PREPARED_VALID) ||
        (uint32_t)(wanted >> 32) != LOAD(&photo.revision) ||
        (wanted & PHOTO_PREPARED_PACKED) != LOAD(&photo.request) ||
        wanted != LOAD(REQUESTED)) return;
    uint32_t epoch = LOAD(&source_epoch);
    uint32_t packed = wanted & PHOTO_PREPARED_PACKED, slot = packed & 63u;
    if (wanted == LOAD(&published_selection) && (!slot || epoch == LOAD(&ready_epoch))) return;
    uint64_t current = photo_prepared_token();
    uint32_t bank = (current & PHOTO_PREPARED_BANK) ? 0 : 1;
    /* A style change can occur without any menu revision. A publication
     * serial invalidates all four route copies and both hardware tokens. */
    uint64_t token = ((current >> 32) + 1) << 32 | packed | PHOTO_PREPARED_VALID |
                      (bank ? PHOTO_PREPARED_BANK : 0);
    if (slot) {
        if (slot > PLUT_CAPACITY || !BANKS || !LOAD(&photo.have_baseline) ||
            (epoch & 1) || source_pending() || LOAD(READER_BANK) == bank + 1) return;
        uint8_t *out = BANKS + bank * PHOTO_TABLE_BYTES;
        Word *grid = (Word *)(out + 192);
        read_words((Word *)out, (const Word *)photo.header, PLUT_HEADER / 4);
        read_words(grid, photo.baseline, PLUT_WORDS);
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (epoch != LOAD(&source_epoch)) return;
        LutSelection selection = photo_unpack(packed);
        if (!photo_transform(grid, grid, PLUT_WORDS, &photo.assets[slot - 1],
                             photo.curves, &selection)) return;
        if (epoch != LOAD(&source_epoch) || source_pending()) return;
    }
    if (wanted != LOAD(REQUESTED)) return;
    STORE(PUBLISHED, token);
    STORE(&ready_epoch, epoch);
    STORE(&published_selection, wanted);
}
