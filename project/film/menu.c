#include "film.h"
#include "export.h"
#include "names.h"

extern uint32_t shutter_menu(uint64_t,uint32_t,NativeFrame *,const NativeFrame *);
extern uint32_t dgo_dispatch(uint64_t,uint32_t,NativeFrame *);

unsigned film_locale(void) {
    uintptr_t p=0x255650;
    for (int i=0;i<2;i++) {
        p=*(volatile const uintptr_t *)p;
        if (!p || (p&1)) return 0;
    }
    uint8_t code=*(volatile const uint8_t *)(p+0xa58);
    return code==12 ? 1 : code==13 ? 2 : 0;
}
const char *film_label(const char *en,const char *zh,const char *tc) {
    unsigned i=film_locale();
    return i==1 ? zh : i==2 ? tc : en;
}

const char *film_title(void) {
    return LABEL("Film / LUT","胶片模拟 / LUT","底片模擬 / LUT");
}
const char *film_name(uint32_t slot) {
    if (!slot || slot>PLUT_CAPACITY || !(photo.present & (1u<<(slot-1))))
        return LABEL("Off (Canon)","关闭","關閉");
    const char *s=photo.assets[slot-1].name;
    for (unsigned i=0;i<sizeof(film_names)/sizeof(film_names[0]);i++) {
        unsigned j=0;
        while (s[j] && s[j]==film_names[i][0][j]) ++j;
        if (!s[j] && !film_names[i][0][j]) return film_names[i][film_locale()];
    }
    return s;
}

const char *film_status(void) {
    if(film_request_pending())return LABEL("Waiting","等待","等待");
    switch (film_export_status()) {
    case FILM_EXPORT_IDLE: return LABEL("Ready","就绪","就緒");
    case FILM_EXPORT_WAIT: return LABEL("Waiting","等待","等待");
    case FILM_EXPORT_BUSY: return LABEL("Running","处理中","處理中");
    case FILM_EXPORT_OK: return LABEL("Saved","已保存","已儲存");
    case FILM_EXPORT_EMPTY: return LABEL("No JPG","无照片","無相片");
    case FILM_EXPORT_DISABLED: return LABEL("Off","未启用","未啟用");
    case FILM_EXPORT_IO: return LABEL("Card error","读写失败","讀寫失敗");
    case FILM_EXPORT_BAD_JPEG: return LABEL("Bad JPEG","格式不符","格式不符");
    case FILM_EXPORT_NOMEM: return LABEL("No RAM","内存不足","記憶體不足");
    default: return "";
    }
}

uint32_t film_menu(uint64_t site,uint32_t phase,NativeFrame *f,const NativeFrame *entry) {
    if (!phase && f && f->x[2]==0x4c550001u) {
        if (site==0xe0838620) {
            ((void(*)(uint64_t,uint16_t,const char *))0xe064d8d0)(f->x[0],f->x[1],film_title());
            f->result=0;
            return 1;
        }
        if (site==0xe083e240) {
            photo_ui_note_parent(f->x[0],f->x[1]);
            const char *name=photo.ready ? film_name(photo.request&63u)
                : LABEL("Off (not ready)","关闭 (未就绪)","關閉 (未就緒)");
            unsigned n=0;
            while (n<63 && name[n]) ++n;
            f->result=((uint64_t(*)(uint64_t,uint32_t,const char *,uint32_t,uint16_t))0xe0b85a80)
                (f->x[0],0x10c5100,name,n+1,f->x[1]);
            return 1;
        }
    }
    return shutter_menu(site,phase,f,entry);
}

/* Forward the original arguments unchanged. No card access on the codec task. */
uint32_t film_dispatch(uint64_t site,uint32_t phase,NativeFrame *frame) {
    if (site==0xe0e63550 && phase==0) film_export_capture();
    return dgo_dispatch(site,phase,frame);
}
