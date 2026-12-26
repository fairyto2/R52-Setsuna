#ifndef R52_FILM_CACHE_H
#define R52_FILM_CACHE_H

#include <stdint.h>

int film_worker_prepare(void);
void film_cache_tick(uint32_t now);
uint64_t film_consumer_token(void);
uint64_t film_published_selection(void);
int film_need_source(void);

/* The producer must call film_remember after transforming a captured grid.
 * A zero return leaves the descriptor native and releases the producer. */
int film_capture(unsigned route, const void *descriptor, uint32_t *shadow, uint32_t packed);
void film_remember(unsigned route, uint32_t *words, uint32_t *shadow);

#endif
