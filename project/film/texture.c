/* Freestanding SDR JPEG row filter. All state is local to this call. */
#include "texture.h"

static int clamp8(int x) { return x < 0 ? 0 : x > 255 ? 255 : x; }
static int magnitude(int x) { return x < 0 ? -x : x; }
static int smaller(int a, int b) { return a < b ? a : b; }

/* Coordinate noise stays identical when the decoder changes band size.
 * Two uniform bytes yield a zero-centered triangular luma distribution. */
static int noise(uint32_t seed, uint32_t x, uint32_t y) {
    uint32_t v = seed ^ (x * 0x9e3779b9u + y * 0x85ebca6bu);
    v ^= v >> 16;
    v *= 0x7feb352du;
    v ^= v >> 15;
    v *= 0x846ca68bu;
    v ^= v >> 16;
    return (int)(v & 255) - (int)((v >> 8) & 255);
}

static int bright(int y) { return y > 176 ? y - 176 : 0; }
static int column(const uint8_t *const y[5], unsigned x) {
    return bright(y[0][x]) + bright(y[4][x]) +
           2 * (bright(y[1][x]) + bright(y[2][x]) + bright(y[3][x]));
}

static int warmth(int cb, int cr) {
    int u = cb - 106, v = cr - 151;
    return clamp8((800 - u*u - v*v) / 2);
}
static int cross(const uint8_t *const p[5], unsigned l, unsigned x, unsigned r) {
    return (p[1][x] + p[3][x] + p[2][l] + p[2][r] + 2) >> 2;
}

static int overlaps(const uint8_t *a, const uint8_t *b, uint32_t w) {
    uintptr_t d = (uintptr_t)a - (uintptr_t)b;
    return d < w || (uintptr_t)(0 - d) < w;
}

int film_texture_row(const FilmTexture *p,
                     const uint8_t *const y[5], const uint8_t *const cb[5],
                     const uint8_t *const cr[5], uint8_t *out_y,
                     uint8_t *out_cb, uint8_t *out_cr,
                     uint32_t width, uint32_t x0, uint32_t y0) {
    if (!p || !width || width > 65535 || x0 > UINT32_MAX - (width - 1) ||
        !y || !cb || !cr || !out_y || !out_cb || !out_cr ||
        p->grain > 100 || p->glow > 100 || p->skin > 100) return 0;
    uint8_t *out[3] = {out_y, out_cb, out_cr};
    for (unsigned k = 0; k < 3; k++) {
        if (overlaps(out[k], out[(k+1)%3], width)) return 0;
        for (unsigned j = 0; j < 5; j++) {
            if (!y[j] || !cb[j] || !cr[j] || overlaps(out[k], y[j], width) ||
                overlaps(out[k], cb[j], width) || overlaps(out[k], cr[j], width)) return 0;
        }
    }

    int grain = p->grain, glow = p->glow, skin = p->skin;
    /* Rolling separable weights [1,2,2,2,1] in each direction, sum 64. */
    int a = glow ? column(y, 0) : 0, b = a, c = a;
    int d = glow && width > 1 ? column(y, 1) : a;
    for (unsigned x = 0; x < width; x++) {
        int lum = y[2][x], u = cb[2][x], v = cr[2][x];
        int protect = 0, soften = 0, lift = 0, speck = 0;
        if (skin) {
            int mask = smaller(warmth(u, v), clamp8(8 * smaller(lum-16, 249-lum)));
            if (mask) {
                unsigned l = x ? x-1 : x, r = x+1 < width ? x+1 : x;
                int nearby = warmth(cross(cb,l,x,r), cross(cr,l,x,r));
                protect = (smaller(mask, nearby) * skin) >> 7;
                int t = y[1][x]-lum, f = y[3][x]-lum;
                int g = y[2][l]-lum, h = y[2][r]-lum;
                int edge = magnitude(t)+magnitude(f)+magnitude(g)+magnitude(h);
                /* Reduce small variations. Preserve strong local contours. */
                if (edge < 96) soften = (t+f+g+h) * (96-edge) * protect / 131072;
            }
        }
        if (glow) {
            int e = column(y, x+2 < width ? x+2 : width-1);
            int excess = a + 2*(b+c+d) + e - 64*bright(lum);
            a = b; b = c; c = d; d = e;
            if (excess > 0) {
                int gain = (glow * (256-protect) + 128) >> 8;
                lift = (excess * gain * (255-lum) + (1<<20)) >> 21;
            }
        }
        if (grain) {
            int gain = (grain * (256-protect) + 128) >> 8;
            int tone = (lum * (255-lum)) >> 6;
            int z = noise(p->seed, x0+x, y0) * gain * tone;
            speck = (z + (z < 0 ? -65536 : 65536)) / 131072;
        }
        out_y[x] = (uint8_t)clamp8(lum + soften + lift + speck);
        out_cb[x] = (uint8_t)clamp8(u - (lift+4)/8);
        out_cr[x] = (uint8_t)clamp8(v + (lift+2)/4);
    }
    return 1;
}
