#ifndef R52_FILM_JPEG_H
#define R52_FILM_JPEG_H
#include <stdint.h>
#include "texture.h"

#define FILM_JPEG_WORK_BYTES (1536u * 1024u)
typedef int (*FilmJpegRead)(void *src, void *buf, uint32_t size);
typedef int (*FilmJpegWrite)(void *dst, const void *buf, uint32_t size);

/* The callbacks return bytes transferred, zero for EOF or negative for error.
 * src and dst MUST be separate streams. Publish dst only for result == 1.
 * The caller owns the 8-byte aligned workspace and must close both streams. */
int film_jpeg_process(FilmJpegRead read, void *src, FilmJpegWrite write, void *dst,
                      void *workspace, uint32_t size, const FilmTexture *p);
#endif
