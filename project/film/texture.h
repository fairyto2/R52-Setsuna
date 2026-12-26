#ifndef R52_FILM_TEXTURE_H
#define R52_FILM_TEXTURE_H
#include <stdint.h>

/* Set seed once per photo. All three strengths are 0..100. */
typedef struct {
    uint32_t seed, grain, glow, skin;
} FilmTexture;

/* Full-range JPEG YCbCr 4:4:4, 8 bits per sample.
 * Each input is five read-only row pointers, centered on [2]. Clamp the
 * first/last two rows by repeating pointers. Pass the full visible width.
 * Supply three separate output rows, disjoint from all inputs and metadata.
 * x0/y0 are the absolute coordinates of the first output pixel.
 * Returns 1 on success or 0 before writing for invalid arguments. */
int film_texture_row(const FilmTexture *p,
                     const uint8_t *const y[5], const uint8_t *const cb[5],
                     const uint8_t *const cr[5], uint8_t *out_y,
                     uint8_t *out_cb, uint8_t *out_cr,
                     uint32_t width, uint32_t x0, uint32_t y0);

#endif
