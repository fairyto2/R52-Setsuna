#ifndef R52_FILM_CARD_H
#define R52_FILM_CARD_H
#include <stdint.h>

/* EOS R5 Mark II FW1.3.2 directory iterator and file I/O. */
typedef uint32_t u32;
typedef uint64_t u64;
typedef struct {
    uint16_t attr, pad[3];
    u64 size, time1, time2;
    char name[104];
} Entry;
_Static_assert(sizeof(Entry) == 0x88, "FW132 directory layout");
#define FIRST ((uintptr_t (*)(const char *, Entry *))0xe115ea50ul)
#define NEXT  ((int (*)(uintptr_t, Entry *))0xe115eb70ul)
#define END   ((int (*)(uintptr_t))0xe115ec40ul)
#define OPEN  ((int (*)(const char *, u32))0xe115dfe0ul)
#define CREATE ((int (*)(const char *))0xe115e0a0ul)
#define CLOSE ((int (*)(int))0xe115e160ul)
#define READ  ((int64_t (*)(int, void *, u64))0xe115e2b0ul)
#define WRITE ((int64_t (*)(int, const void *, u64))0xe115e4b0ul)
#define REMOVE ((int (*)(const char *))0xe115e6a0ul)
#define SEEK  ((int64_t (*)(int, int64_t, u32))0xe115e760ul)
#endif
