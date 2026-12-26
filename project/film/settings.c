/* Keep the existing PLPF and Q formats untouched. The card worker is the
 * only filesystem owner. The GUI changes one packed word per edit. */
#include "film.h"
#include "export.h"
#include "cache.h"
#include "card.h"
#define LOAD(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define STORE(x,v) __atomic_store_n(&(x), (v), __ATOMIC_RELEASE)

extern volatile uint32_t volume_receipt[];
typedef struct { char key[64]; uint32_t value; } Row;
typedef struct {
    uint32_t magic, version, generation;
    Row rows[PLUT_CAPACITY];
    uint32_t crc;
} Settings;
_Static_assert(sizeof(Settings) == 1104, "Film config ABI");
static Row active[PLUT_CAPACITY];
static uint32_t ready, generation, current_file, edits, last_saved, last_seen, dirty_at, failed;
static uint32_t pending_export, last_status;
static char file[2][32] = {"?:/CFG/PHOTO_LUT/FILM0.CFG","?:/CFG/PHOTO_LUT/FILM1.CFG"};

static int same(const char *s,const char *t) {
    for (int i=0; i<64; ++i) {
        if (s[i]!=t[i]) return 0;
        if (!s[i]) return 1;
    }
    return 0;
}
static void key(char *d,const char *s) {
    unsigned i=0;
    while (i<63 && s[i]) { d[i]=s[i]; ++i; }
    while (i<64) d[i++]=0;
}

int film_min(unsigned f) {
    return f==EXPOSURE ? -9 : f==SATURATION || f==CONTRAST || f==HIGHLIGHT || f==SHADOW ? -4 : 0;
}
int film_max(unsigned f) {
    int low=film_min(f);
    return low ? -low : f==AUTOMATIC || f==EXPORT ? 1 : 10;
}

static int valid(const Settings *s) {
    if (s->magic!=0x314d4c46 || s->version!=1 ||
        photo_card_crc(s,sizeof(*s)-4)!=s->crc) return 0;
    for (unsigned i=0;i<PLUT_CAPACITY;i++) {
        const Row *r=s->rows+i;
        if (r->key[63] || r->value>>29) return 0;
        for (unsigned f=STRENGTH; f<EXPORT; ++f) {
            unsigned v=(r->value>>(4*(f-STRENGTH)))&15;
            if ((int)v>film_max(f)-film_min(f)) return 0;
        }
    }
    return 1;
}

static void load(void) {
    Settings a,b;
    int ok0=photo_card_load(file[0],&a,sizeof a) && valid(&a);
    int ok1=photo_card_load(file[1],&b,sizeof b) && valid(&b);
    const Settings *s=0;
    if (ok0 && (!ok1 || (int32_t)(a.generation-b.generation)>0)) s=&a;
    else if (ok1) { current_file=1; s=&b; }
    if (s) generation=s->generation;
    for (unsigned i=0;i<PLUT_CAPACITY;i++) {
        if (!(photo.present & (1u<<i))) continue;
        Row *r=&active[i];
        key(r->key,photo.assets[i].filename);
        uint32_t value=FILM_DEFAULT;
        if (s) for (unsigned j=0;j<PLUT_CAPACITY;j++)
            if (same(r->key,s->rows[j].key)) { value=s->rows[j].value; break; }
        STORE(r->value,value);
    }
    STORE(ready,1);
}

void film_sync_slots(void) {
    if (!LOAD(ready)) return;
    for (unsigned i=0;i<PLUT_CAPACITY;i++) {
        Row *r=&active[i];
        const char *name=(photo.present & (1u<<i)) ? photo.assets[i].filename : "";
        if (same(name,r->key)) continue;
        STORE(r->value,FILM_DEFAULT);
        key(r->key,name);
        __atomic_add_fetch(&edits,1,__ATOMIC_RELEASE);
    }
}

uint32_t film_settings(uint32_t slot) {
    if (!slot || slot>PLUT_CAPACITY || !LOAD(ready)) return FILM_DEFAULT;
    return LOAD(active[slot-1].value);
}
int film_param(uint32_t slot,unsigned f) {
    if (!slot || slot>PLUT_CAPACITY || f>=EXPORT) return 0;
    if (f<STRENGTH) {
        LutSelection s=photo_unpack(photo.profiles[slot-1]);
        return f==EXPOSURE ? s.ev : f==SATURATION ? s.saturation : s.contrast;
    }
    return (int)((film_settings(slot)>>(4*(f-STRENGTH)))&15)+film_min(f);
}
int film_adjust(uint32_t slot,unsigned f,int value) {
    if (!photo.ready || !slot || slot>PLUT_CAPACITY || !(photo.present&(1u<<(slot-1))) ||
        f>=EXPORT || value<film_min(f) || value>film_max(f)) return 0;
    if (f<STRENGTH) return photo_profile_adjust(slot,f,value);
    if (!LOAD(ready)) return 0;
    unsigned shift=4*(f-STRENGTH);
    Row *r=&active[slot-1];
    uint32_t old=LOAD(r->value);
    uint32_t v=(old&~(15u<<shift))|((uint32_t)(value-film_min(f))<<shift);
    if (old!=v) {
        STORE(r->value,v);
        __atomic_add_fetch(&edits,1,__ATOMIC_RELEASE);
        if (f<=SHADOW && (photo.request&63u)==slot) {
            photo_defer_revision(photo.revision+1);
            photo.revision++;
            photo_image_request_changed();
        }
    }
    return 1;
}
int film_unsaved(void) { return LOAD(failed)!=0; }
int film_request_pending(void) { return LOAD(pending_export)!=0; }
void film_request_export(void) {
    /* A SET press can immediately follow a slider edit. Let OGSettings
     * publish the matching parameters before waking the JPEG task. */
    STORE(pending_export,photo.request&63u);
}
/* photo_card_save removes an existing file. Check the actual destination
 * first, including the case when it exists but cannot be opened for read.
 * Recover a torn v1 payload only if its header is still recognizable. */
static int writable(const char *path) {
    char parent[]="?:/CFG/PHOTO_LUT/";
    parent[0]=path[0];
    const char *name=path+sizeof(parent)-1;
    Entry e;
    e.name[0]=0;
    uintptr_t h=FIRST(parent,&e);
    if (!h || (h&1)) return 0;
    int rc=1, found=0;
    for (unsigned count=0; e.name[0]; count++) {
        if (count>=4096) { rc=-1; break; }
        unsigned i=0;
        while (name[i] && (name[i]|32)==(e.name[i]|32)) ++i;
        if (!name[i] && !e.name[i]) { found=1; break; }
        rc=NEXT(h,&e);
        if (rc) break;
    }
    if (END(h) || (!found && rc!=1 && (rc || e.name[0]))) return 0;
    int fd=OPEN(path,0);
    if (fd<0) return !found;
    uint32_t header[2];
    int ok=READ(fd,header,sizeof header)==sizeof header &&
           header[0]==0x314d4c46 && header[1]==1;
    return !CLOSE(fd) && ok;
}
static int save(void) {
    if (!writable(file[current_file^1])) return 0;
    Settings s;
    s.magic=0x314d4c46;
    s.version=1;
    s.generation=generation+1;
    for (unsigned i=0;i<PLUT_CAPACITY;i++) {
        key(s.rows[i].key,active[i].key);
        s.rows[i].value=LOAD(active[i].value);
    }
    s.crc=photo_card_crc(&s,sizeof(s)-4);
    if (!photo_card_save(file[current_file^1],&s,sizeof s)) return 0;
    generation=s.generation;
    current_file^=1;
    return 1;
}

void film_settings_tick(uint32_t now) {
    uint32_t drive=volume_receipt[5];
    if (!photo.ready || (drive!='A' && drive!='B')) return;
    if (!LOAD(ready)) {
        file[0][0]=file[1][0]=(char)drive;
        load();
    }
    uint32_t changed=LOAD(edits);
    if (changed!=last_seen) { last_seen=changed; dirty_at=now; }
    if (last_saved!=changed && (int32_t)(now-dirty_at)>=300) {
        if (save()) { last_saved=changed; STORE(failed,0); }
        else { STORE(failed,1); dirty_at=now+1700; }
    }
    uint32_t slot=photo.request&63u;
    uint32_t value=film_settings(slot);
    film_export_tick(drive,10*((value>>16)&15),10*((value>>20)&15),
                     10*((value>>24)&15),value>>28);
    uint32_t wanted=__atomic_exchange_n(&pending_export,0,__ATOMIC_ACQ_REL);
    if (wanted && slot==wanted) film_export_latest();
    uint32_t status=film_export_status() | (LOAD(failed)<<8);
    if (wanted || last_status!=status) {
        last_status=status;
        film_notify_status();
    }
}

void film_tick(uint32_t now) {
    film_settings_tick(now);
    film_cache_tick(now);
}
void film_notify(void) {
    film_sync_slots();
    photo_ui_notify();
}
