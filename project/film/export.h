#ifndef R52_FILM_EXPORT_H
#define R52_FILM_EXPORT_H
#include <stdint.h>

enum {
    FILM_EXPORT_IDLE, FILM_EXPORT_WAIT, FILM_EXPORT_BUSY, FILM_EXPORT_OK,
    FILM_EXPORT_EMPTY, FILM_EXPORT_DISABLED, FILM_EXPORT_IO,
    FILM_EXPORT_BAD_JPEG, FILM_EXPORT_NOMEM
};

/* OGSettings, capture notification and GUI never enumerate or process images. */
void film_export_tick(uint32_t drive, uint32_t grain, uint32_t glow,
                      uint32_t skin, uint32_t automatic);
void film_export_capture(void);
int film_export_latest(void);
uint32_t film_export_status(void);
#endif
