#ifndef R52_FILM_H
#define R52_FILM_H
#include "lut.h"
#include "image_worker.h"
#include "qmenu.h"
#include "native_ui.h"

enum FilmField {
    EXPOSURE, SATURATION, CONTRAST, STRENGTH, PROTECT, HIGHLIGHT,
    SHADOW, GRAIN, GLOW, PORTRAIT, AUTOMATIC, EXPORT, FIELD_COUNT
};
enum { FILM_DEFAULT = 0x440a }; /* 100%, no skin mask, neutral highlights/shadows. */
uint32_t film_settings(uint32_t slot);
int film_param(uint32_t slot, unsigned field);
int film_adjust(uint32_t slot, unsigned field, int value);
int film_min(unsigned field);
int film_max(unsigned field);
void film_settings_tick(uint32_t now);
void film_sync_slots(void);
int film_unsaved(void);
unsigned film_locale(void);
const char *film_label(const char *en, const char *zh, const char *tc);
const char *film_name(uint32_t slot);
const char *film_title(void);
const char *film_status(void);
void film_request_export(void);
int film_request_pending(void);
void film_notify_status(void);

#define LABEL(en, zh, tc) film_label(en, zh, tc)
#endif
