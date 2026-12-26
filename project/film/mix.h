/* Included by colour.c inside the film build. All arithmetic is on 10-bit
 * YCbCr grid nodes. Interpolate towards the untouched node, never a clipped
 * RGB reconstruction of it. Bits 31:30 are carried through from the ISP. */
#include "film.h"
static uint32_t film_mix(uint32_t p,uint32_t input,int y,int cb,int cr) {
    int oy=(input>>20)&1023, u=signed10((input>>10)&1023), v=signed10(input&1023);
    int amount=p&15;
    if (!amount) return input;
    if ((p&65535)!=FILM_DEFAULT) {
        int high=(int)((p>>8)&15)-4, low=(int)((p>>12)&15)-4;
        /* Continuous tone bands. Fixed black and white points. */
        int zone=y<512 ? low : high;
        int x=y<512 ? y : 1023-y;
        y=bound(y+rounded(zone*x*(512-x),4096),0,1023);
        int chroma=amount*256;
        int protection=(p>>4)&15;
        if (protection) {
            /* Smooth falloff at the edge of a warm Cb/Cr wedge. Keep
             * neutrals and dark shadows out of the protection mask. */
            int a=bound((v-10)*8,0,256);
            int b=bound((-u-2)*10,0,256);
            int d=2*v+3*u;
            int c=bound(352-(d<0?-d:d)*3,0,256);
            int brightness=bound((oy-64)*2,0,256);
            int sat=bound((420-v+u)*2,0,256);
            int mask=((((a*b>>8)*c>>8)*brightness>>8)*sat)>>8;
            chroma-=amount*protection*mask/10;
        }
        y=oy+rounded((y-oy)*amount,10);
        cb=u+rounded((cb-u)*chroma,2560);
        cr=v+rounded((cr-v)*chroma,2560);
    }
    return (input&0xc0000000u)|((uint32_t)y<<20)|(((uint32_t)cb&1023)<<10)|((uint32_t)cr&1023);
}
