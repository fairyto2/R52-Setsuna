/* FW 1.3.2. The FilmJPEG task owns all its directory handles, files and RAM.
 * The shooting callback merely advances an epoch. Never keep an OEM image
 * buffer or call the JPEG codec from the camera's shooting or GUI threads. */
#include "export.h"
#include "jpeg.h"

#include "card.h"
#define ALLOC ((void *(*)(u64))0xe144ba00ul)
#define FREE  ((void (*)(void *))0xe144ba20ul)
#define SLEEP ((void (*)(u32))0xe144ea38ul)
#define TASK  ((uintptr_t (*)(const char *, u32, u32, void (*)(void *), uintptr_t))0xe144eca0ul)
#define GET(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define SET(x,v) __atomic_store_n(&(x), (v), __ATOMIC_RELEASE)
#define ROOT "?:/DCIM/"
#define DEST "?:/CFG/FILM/"
enum { AUTO = 1u << 29, MAX_BYTES = 128u*1024*1024, POLL_MS = 200 };

/* The high word changes on any config edit, even an Off/On round-trip. */
static u64 config, manual;
static u32 event, status, task_started;
static int busy(void) {
    return *(volatile u32 *)0x22a73cul || *(volatile u32 *)0x22a74cul ||
           *(volatile u64 *)0x22a938ul;
}
void film_export_capture(void) {
    if (GET(config) & AUTO) __atomic_add_fetch(&event, 1, __ATOMIC_RELEASE);
}
int film_export_latest(void) {
    u64 cfg = GET(config);
    if (!(u32)cfg) { SET(status, FILM_EXPORT_DISABLED); return 0; }
    if (GET(manual) || GET(status) == FILM_EXPORT_BUSY) return 0;
    SET(manual, cfg);
    return 1;
}
u32 film_export_status(void) {
    u32 s = GET(status);
    if (!(u32)GET(config)) return FILM_EXPORT_DISABLED;
    return GET(manual) && s != FILM_EXPORT_BUSY ? FILM_EXPORT_WAIT : s;
}
static void worker(void *);
void film_export_tick(u32 drive, u32 grain, u32 glow, u32 skin, u32 automatic) {
    u32 bits = 0;
    if ((drive == 'A' || drive == 'B') && (grain || glow || skin) &&
        grain <= 100 && glow <= 100 && skin <= 100 && automatic <= 1)
        bits = drive | (grain<<8) | (glow<<15) | (skin<<22) | (automatic<<29);
    u64 old = GET(config);
    if ((u32)old != bits) {
        if (task_started == 2) task_started=0;  /* retry after user intervention */
        SET(config, (((old>>32)+1)<<32) | bits);
        SET(status, !bits ? FILM_EXPORT_DISABLED :
                    (bits&AUTO) ? FILM_EXPORT_WAIT : FILM_EXPORT_IDLE);
    }
    if ((bits & AUTO) && busy()) film_export_capture();
    if (bits && (!task_started || (task_started==2 && GET(manual))) &&
        ((bits & AUTO) || GET(manual))) {
        uintptr_t t = TASK("FilmJPEG", 31, 16384, worker, 0);
        if (t && !(t&1)) task_started = 1;
        else { SET(status, FILM_EXPORT_NOMEM); SET(manual, 0); task_started = 2; }
    }
}

static void copy(char *d, const char *s) { while ((*d++ = *s++)) {} }
static int digit(char c) { return c >= '0' && c <= '9'; }
static int token(char c) {
    return c == '_' || digit(c) || ((c|32) >= 'a' && (c|32) <= 'z');
}
static unsigned decimal(const char *s, unsigned n) {
    unsigned r = 0;
    for (unsigned i=0; i<n; i++) {
        if (!digit(s[i])) return 0;
        r = 10*r + (unsigned)(s[i]-'0');
    }
    return r;
}
static int jpg(const char *s) {
    return s[0]=='.' && (s[1]|32)=='j' && (s[2]|32)=='p' &&
           (s[3]|32)=='g' && !s[4];
}

typedef struct {
    u64 time, bytes;
    u32 number;
    char path[32];
} Photo;
/* A card's DCF directory number and image number form one increasing key.
 * A manual request uses the file time, breaking ties by that key. */
typedef struct {
    u64 cfg;
    u32 watermark, highest, latest, visits;
    Photo *best;
} Scan;

static int advance(Scan *scan, uintptr_t h, Entry *entry) {
    if (++scan->visits > 2000000) return -1;
    if (!(scan->visits & 127)) {
        if (busy() || GET(config) != scan->cfg) return -1;
        SLEEP(10);
    }
    return NEXT(h,entry);
}
static int folder(Scan *scan, char *path, unsigned dir) {
    Entry e;
    e.name[0] = 0;
    uintptr_t h = FIRST(path,&e);
    if (!h || (h&1)) return 0;
    int rc = 1;
    while (e.name[0]) {
        const char *n = e.name;
        u32 serial = token(n[0]) && token(n[1]) && token(n[2]) && token(n[3]) ?
                     decimal(n+4,4) : 0;
        if (!(e.attr&0x16) && serial && jpg(n+8)) {
            u32 number = dir*10000 + serial;
            if (number > scan->highest) scan->highest = number;
            Photo *b = scan->best;
            u64 time = e.time2 ? e.time2 : e.time1;
            if (b && number > scan->watermark &&
                (!b->number || (scan->latest ?
                 (time > b->time || (time==b->time && number > b->number)) :
                 number < b->number))) {
                b->number=number; b->time=time; b->bytes=e.size;
                copy(b->path,path);
                copy(b->path+sizeof(ROOT)-1+9,n);
            }
        }
        rc = advance(scan,h,&e);
        if (rc) break;
    }
    return END(h)==0 && (rc==1 || (!rc && !e.name[0]));
}
/* A freshly formatted, mounted card may not have a DCIM folder yet.
 * Only a complete root listing that proves its absence means "empty".
 * A missing card or a transient failure opening DCIM has no safe cursor. */
static int empty_card(Scan *scan, char drive) {
    char path[4];
    copy(path,"?:/"); path[0]=drive;
    Entry e;
    e.name[0]=0;
    uintptr_t h=FIRST(path,&e);
    if (!h || (h&1)) return 0;
    int rc=1;
    while (e.name[0]) {
        const char *n=e.name;
        if ((n[0]|32)=='d' && (n[1]|32)=='c' && (n[2]|32)=='i' &&
            (n[3]|32)=='m' && !n[4]) { rc=-1; break; }
        rc=advance(scan,h,&e);
        if (rc) break;
    }
    return END(h)==0 && (rc==1 || (!rc && !e.name[0]));
}
/* -1 absent, 0 incomplete scan, 1 complete. Never advance a cursor after
 * a partial directory read. Folder and filename lengths bound both copies. */
static int scan_card(Scan *s, char drive) {
    char path[24];
    copy(path,ROOT); path[0]=drive;
    Entry e;
    e.name[0]=0;
    uintptr_t h=FIRST(path,&e);
    if (!h || (h&1)) return empty_card(s,drive) ? 1 : -1;
    int rc=1;
    while (e.name[0]) {
        const char *n=e.name;
        u32 dir=decimal(n,3);
        if ((e.attr&0x16)==0x10 && dir>=100 && dir>=s->watermark/10000 &&
            token(n[3]) && token(n[4]) && token(n[5]) && token(n[6]) && token(n[7]) && !n[8]) {
            copy(path+sizeof(ROOT)-1,n);
            copy(path+sizeof(ROOT)-1+8,"/");
            if (!folder(s,path,dir)) { rc=-1; break; }
        }
        rc=advance(s,h,&e);
        if (rc) break;
    }
    return END(h)==0 && (rc==1 || (!rc && !e.name[0]));
}

/* Reserve names in a dedicated output directory only. A failed open is
 * insufficient evidence that a path is unused. Require a complete listing
 * first, then check again before create. FilmJPEG is the sole writer. */
static int create_copy(char *path, const Photo *p, u64 cfg) {
    copy(path,DEST); path[0]=(char)cfg;
    Entry e;
    e.name[0]=0;
    uintptr_t h=FIRST(path,&e);
    if (!h || (h&1)) return -1;
    char *name=path+sizeof(DEST)-1;
    name[0]=p->path[0];
    u32 number=p->number;
    for (unsigned i=7; i; i--) { name[i]=(char)('0'+number%10); number/=10; }
    copy(name+8,"-00.JPG");
    u32 used[4]={0,0,0,0};
    int rc=1;
    Scan scan;
    scan.cfg=cfg; scan.visits=0;
    while (e.name[0]) {
        unsigned i=0;
        while (i<9 && (name[i]|32)==(e.name[i]|32)) i++;
        if (i==9 && digit(e.name[9]) && digit(e.name[10]) && jpg(e.name+11)) {
            unsigned suffix=decimal(e.name+9,2);
            used[suffix>>5] |= 1u << (suffix&31);
        }
        rc=advance(&scan,h,&e);
        if (rc) break;
        if (scan.visits>200000) { rc=-1; break; }
    }
    if (END(h) || (rc!=1 && (rc || e.name[0])) || busy() || cfg!=GET(config)) return -1;
    for (unsigned j=0; j<100; j++) {
        if (used[j>>5] & (1u<<(j&31))) continue;
        name[9]=(char)('0'+j/10); name[10]=(char)('0'+j%10);
        int old=OPEN(path,0);
        if (old<0) return CREATE(path);
        if (CLOSE(old)) return -1;
    }
    return -1;
}

typedef struct { u64 cfg; int in, out, failed; u32 traffic; } Streams;
static int allowed(Streams *s, u32 n) {
    s->traffic+=n;
    if (s->traffic>=512*1024) { SLEEP(10); s->traffic=0; }
    for (unsigned i=0; i<50 && busy() && GET(config)==s->cfg; i++) SLEEP(100);
    if (GET(config)==s->cfg && !busy()) return 1;
    s->failed=1;
    return 0;
}
static int source(void *ctx, void *buf, u32 n) {
    Streams *s=ctx;
    if (!allowed(s,n)) return -1;
    int64_t k=READ(s->in,buf,n);
    if (k>=0 && (u64)k<=n) return (int)k;
    s->failed=1; return -1;
}
static int target(void *ctx, const void *buf, u32 n) {
    Streams *s=ctx;
    if (!allowed(s,n)) return -1;
    int64_t k=WRITE(s->out,buf,n);
    if (k>0 && (u64)k<=n) return (int)k;
    s->failed=1; return -1;
}
static int complete(int fd, u64 n) {
    uint8_t tag[2];
    return n>=4 && n<=MAX_BYTES && SEEK(fd,0,2)==(int64_t)n &&
           SEEK(fd,(int64_t)n-2,0)==(int64_t)n-2 && READ(fd,tag,2)==2 &&
           tag[0]==255 && tag[1]==217 && SEEK(fd,0,0)==0;
}
static u32 process(const Photo *p, u64 cfg) {
    Streams s;
    s.cfg=cfg; s.traffic=0; s.failed=0;
    s.in=OPEN(p->path,0);
    if (s.in<0) return FILM_EXPORT_IO;
    if (!complete(s.in,p->bytes)) { CLOSE(s.in); return FILM_EXPORT_WAIT; }
    void *mem=ALLOC(FILM_JPEG_WORK_BYTES);
    if (!mem) { CLOSE(s.in); return FILM_EXPORT_NOMEM; }
    char dest[32];
    s.out=create_copy(dest,p,cfg);
    u32 result=FILM_EXPORT_IO;
    if (s.out>=0) {
        FilmTexture texture;
        texture.seed=(u32)p->time ^ (u32)p->bytes ^ p->number*0x9e3779b9u;
        texture.grain=(cfg>>8)&127;
        texture.glow=(cfg>>15)&127;
        texture.skin=(cfg>>22)&127;
        int ok=film_jpeg_process(source,&s,target,&s,mem,FILM_JPEG_WORK_BYTES,&texture);
        int closed=CLOSE(s.out);
        if (!s.failed && !closed && complete(s.in,p->bytes))
            result=ok==1 ? FILM_EXPORT_OK : FILM_EXPORT_BAD_JPEG;
    }
    if (CLOSE(s.in) || cfg!=GET(config)) result=FILM_EXPORT_IO;
    if (s.out>=0 && result!=FILM_EXPORT_OK && REMOVE(dest)) result=FILM_EXPORT_IO;
    FREE(mem);
    return result;
}

typedef struct {
    u64 epoch;
    u32 known, cursor[2], last_event, pending, delay, attempts, baseline;
    Photo pending_photo;
} Worker;
static Worker job;

static void finish(u32 result, int manual_request) {
    SET(status,result);
    if (manual_request) SET(manual,0);
    job.pending_photo.number=0;
    job.attempts=0;
}
static int unchanged(const Photo *a, const Photo *b) {
    if (a->number!=b->number || a->time!=b->time || a->bytes!=b->bytes) return 0;
    for (unsigned i=0; i<sizeof(a->path); i++) {
        if (a->path[i]!=b->path[i]) return 0;
        if (!a->path[i]) return 1;
    }
    return 0;
}

/* Called only by worker. One observation or one bounded-memory conversion
 * per iteration. The GUI cannot call this function. */
__attribute__((noinline)) void film_export_step(void) {
    u64 cfg=GET(config), request=GET(manual);
    if (request && request!=cfg) { SET(manual,0); request=0; }
    if (job.epoch!=cfg) {
        job.epoch=cfg; job.known=job.pending=job.delay=job.attempts=0;
        job.pending_photo.number=0;
        job.last_event=GET(event);
        job.baseline=(cfg&AUTO)!=0;
    }
    if (!(u32)cfg || (!(cfg&AUTO) && !request)) return;
    u32 now=GET(event);
    if (now!=job.last_event) {
        job.last_event=now; job.pending=1; job.delay=4; job.attempts=0;
        job.pending_photo.number=0;
    }
    if (!request && !job.baseline && !job.pending) return;
    if (busy()) { job.delay=4; return; }
    if (job.delay) { job.delay--; return; }
    Photo best;
    best.number=0;
    int failed=0;
    for (unsigned i=0; i<2; i++) {
        u32 known=job.known & (1u<<i);
        Scan scan;
        scan.cfg=cfg; scan.latest=request!=0; scan.visits=0; scan.highest=0;
        scan.watermark=known && !request ? job.cursor[i] : 0;
        scan.best=(!request && !known) ? 0 : &best;
        int rc=scan_card(&scan,(char)('A'+i));
        if (rc<0) { job.known &= ~(1u<<i); continue; }
        if (!rc) { failed=1; break; }
        if (!known) { job.known|=1u<<i; job.cursor[i]=scan.highest; }
    }
    if (cfg!=GET(config) || busy()) return;
    if (failed) {
        if (++job.attempts<5) { job.delay=3; return; }
        job.baseline=job.pending=0;
        finish(FILM_EXPORT_IO,request!=0); return;
    }
    if (job.baseline && !request && !job.pending) SET(status,FILM_EXPORT_IDLE);
    job.baseline=0;
    if (!best.number) {
        if (!request && job.pending==1 && ++job.attempts<5) { job.delay=3; return; }
        if (!request) job.pending=0;
        if (request) finish(FILM_EXPORT_EMPTY,1);
        else if (GET(status)==FILM_EXPORT_WAIT) finish(FILM_EXPORT_EMPTY,0);
        return;
    }
    if (!unchanged(&job.pending_photo,&best)) {
        Photo *q=&job.pending_photo;
        q->number=best.number; q->time=best.time; q->bytes=best.bytes; copy(q->path,best.path);
        job.delay=3;
        SET(status,FILM_EXPORT_WAIT);
        return;
    }
    SET(status,FILM_EXPORT_BUSY);
    u32 result=process(&best,cfg);
    if (GET(config)!=cfg) { finish(FILM_EXPORT_DISABLED,request!=0); return; }
    if (result==FILM_EXPORT_WAIT) {
        if (++job.attempts<8) { job.delay=3; SET(status,FILM_EXPORT_WAIT); return; }
        result=FILM_EXPORT_BAD_JPEG;
    }
    if (!request) {
        job.cursor[(unsigned)(best.path[0]-'A')]=best.number;
        /* Drain a burst in number order. One empty scan ends the work. */
        job.pending=2;
    }
    finish(result,request!=0);
}
static void worker(void *unused) {
    (void)unused;
    for (;;) { film_export_step(); SLEEP(POLL_MS); }
}
