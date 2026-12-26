/* Streaming, single-scan 8-bit YCbCr baseline JPEG. The caller supplies
 * independent streams. Never update the input file in place. */
#include "jpeg.h"
#include <stddef.h>

enum { MAX_W = 8192, MAX_H = 5464, ROWS = 34, BUFSIZE = 16384 };
typedef struct {
    uint16_t quick[256];
    uint32_t end[17], offset[17];
    uint8_t symbol[256];
    int valid;
} Decoder;
typedef struct { uint16_t code; uint8_t length; } Code;
typedef struct {
    FilmJpegRead read;
    FilmJpegWrite write;
    void *src, *dst;
    int pos, end, used, error;
    int width, height, hs, vs, interval;
    int quant[4][64], qid[3];
    Decoder dc[4], ac[4];
    Decoder *din[3], *ain[3];
    Code dout[2][12], aout[2][256];
    int pred[2][3], count[2], restart[2];
    uint32_t bits, outbits;
    int nbits, outlen, pending;
    uint8_t input[BUFSIZE], output[BUFSIZE];
    /* Current & next MCU rows plus two lines above, and a separate
     * output band. No frame-sized allocation, no global mutable state. */
    uint8_t rows[3][ROWS][MAX_W], band[3][16][MAX_W];
} Jpeg;
_Static_assert(sizeof(Jpeg) <= FILM_JPEG_WORK_BYTES, "JPEG work area");

static const uint8_t zig[64] = {
     0, 1, 8,16, 9, 2, 3,10,17,24,32,25,18,11, 4, 5,
    12,19,26,33,40,48,41,34,27,20,13, 6, 7,14,21,28,
    35,42,49,56,57,50,43,36,29,22,15,23,30,37,44,51,
    58,59,52,45,38,31,39,46,53,60,61,54,47,55,62,63
};

static int byte_in(Jpeg *j) {
    if (j->pos == j->end) {
        if (j->error) return -1;
        int n = j->read(j->src, j->input, BUFSIZE);
        if (n <= 0 || n > BUFSIZE) { j->error=1; return -1; }
        j->end=n; j->pos=0;
    }
    return j->input[j->pos++];
}
static int flush(Jpeg *j) {
    int p=0;
    while (p < j->used) {
        int n=j->write(j->dst, j->output+p, (uint32_t)(j->used-p));
        if (n<=0 || n>j->used-p) { j->error=1; return 0; }
        p+=n;
    }
    j->used=0;
    return 1;
}
static void put(Jpeg *j, int x) {
    if (j->error || (j->used == BUFSIZE && !flush(j))) return;
    j->output[j->used++]=(uint8_t)x;
}
static void put16(Jpeg *j, int x) { put(j,x>>8); put(j,x); }
static int read16(Jpeg *j) {
    int a=byte_in(j), b=byte_in(j);
    return b<0 ? -1 : a*256+b;
}
static int marker(Jpeg *j) {
    if (j->pending) { int m=j->pending; j->pending=0; return m; }
    if (byte_in(j)!=255) return -1;
    int m;
    do { m=byte_in(j); } while (m==255);
    return m;
}

/* Build the canonical decode ranges. Reject oversubscribed trees and
 * the all-ones code, which must remain available for scan padding. */
static int dht(Jpeg *j, int left) {
    while (left >= 17) {
        int id=byte_in(j);
        if (id<0 || (id&~0x13)) return 0;
        Decoder *d=(id&16 ? j->ac : j->dc)+(id&3);
        unsigned code=0, total=0;
        for (unsigned i=0;i<256;i++) d->quick[i]=0;
        for (int n=1;n<=16;n++) {
            int len=byte_in(j);
            if (len<0) return 0;
            d->offset[n]=code-total;
            code+=(unsigned)len; total+=(unsigned)len;
            if (code >= (1u<<n) || total>256) return 0;
            d->end[n]=code;
            code*=2;
        }
        left-=17+(int)total;
        if (!total || left<0) return 0;
        for (unsigned i=0;i<total;i++) {
            int x=byte_in(j);
            if (x<0 || (!(id&16) && x>11) || ((id&16) && (x&15)>10)) return 0;
            d->symbol[i]=(uint8_t)x;
        }
        code=0;
        for (int n=1;n<=8;n++) {
            for (;code<d->end[n];code++) {
                unsigned bits=(unsigned)(8-n);
                unsigned entry=(unsigned)n*256+d->symbol[code-d->offset[n]];
                for (unsigned x=code<<bits;x<((code+1)<<bits);x++) d->quick[x]=(uint16_t)entry;
            }
            code*=2;
        }
        d->valid=1;
    }
    return left==0;
}

/* Encode with complete baseline tables. Optimized input tables can omit
 * symbols needed by the filtered image. Code lengths and common symbols
 * follow the JPEG Annex K example, remaining run/size pairs sort by value. */
static const uint8_t lengths[4][16]={
    {0,1,5,1,1,1,1,1,1,0,0,0,0,0,0,0},
    {0,3,1,1,1,1,1,1,1,1,1,0,0,0,0,0},
    {0,2,1,3,3,2,4,3,5,5,4,4,0,0,1,125},
    {0,2,1,2,4,4,3,4,7,5,4,4,0,1,2,119}
};
static const uint8_t common[2][43]={
    {1,2,3,0,4,0x11,5,0x12,0x21,0x31,0x41,6,0x13,0x51,0x61,
     7,0x22,0x71,0x14,0x32,0x81,0x91,0xa1,8,0x23,0x42,0xb1,0xc1,
     0x15,0x52,0xd1,0xf0,0x24,0x33,0x62,0x72,0x82},
    {0,1,2,3,0x11,4,5,0x21,0x31,6,0x12,0x41,0x51,7,0x61,0x71,
     0x13,0x22,0x32,0x81,8,0x14,0x42,0x91,0xa1,0xb1,0xc1,9,0x23,
     0x33,0x52,0xf0,0x15,0x62,0x72,0xd1,0x0a,0x16,0x24,0x34,0xe1,0x25,0xf1}
};
static int output_header(Jpeg *j) {
    put16(j,0xffc4); put16(j,418);
    for (int t=0;t<4;t++) {
        int chroma=t&1, code=0, index=0, next=1;
        Code *table=t<2 ? j->dout[chroma] : j->aout[chroma];
        put(j,(t<2 ? 0 : 16)+chroma);
        for (int i=0;i<16;i++) put(j,lengths[t][i]);
        for (int n=1;n<=16;n++) {
            for (int i=0;i<lengths[t][n-1];i++) {
                int sym=index;
                if (t>=2 && n<16) sym=common[chroma][index];
                else if (t>=2) {
                    while (next<256 && (!(next&15) || (next&15)>10 || table[next].length)) next++;
                    if (next>=256) return 0;
                    sym=next++;
                }
                put(j,sym);
                table[sym].code=(uint16_t)code++;
                table[sym].length=(uint8_t)n;
                index++;
            }
            code*=2;
        }
    }
    put16(j,0xffda); put16(j,12); put(j,3);
    for (int k=0;k<3;k++) { put(j,k+1); put(j,k ? 17 : 0); }
    put(j,0); put(j,63); put(j,0);
    return !j->error;
}

static int headers(Jpeg *j) {
    if (read16(j)!=0xffd8) return 0;
    put16(j,0xffd8);
    for (;;) {
        int m=marker(j);
        if (m!=0xc0 && m!=0xc4 && m!=0xdb && m!=0xdd && m!=0xda &&
            m!=0xfe && (m<0xe0 || m>0xef)) return 0;
        int size=read16(j), left=size-2;
        if (left<0) return 0;
        if (m==0xc4) {
            if (!dht(j,left)) return 0;
            continue;
        }
        if (m==0xda) {
            if (!j->width || left!=10 || byte_in(j)!=3) return 0;
            for (int k=0;k<3;k++) {
                if (byte_in(j)!=k+1) return 0;
                int t=byte_in(j);
                if (t<0 || (t&~0x33)) return 0;
                j->din[k]=&j->dc[t>>4]; j->ain[k]=&j->ac[t&3];
                if (!j->din[k]->valid || !j->ain[k]->valid || !j->quant[j->qid[k]][0]) return 0;
            }
            return read16(j)==63 && byte_in(j)==0 && output_header(j);
        }
        put16(j,0xff00|m); put16(j,size);
        if (m==0xdb) {
            if (!left || left%65) return 0;
            for (;left;left-=65) {
                int id=byte_in(j);
                if (id<0 || id>3) return 0;
                put(j,id);
                for (int i=0;i<64;i++) {
                    int q=byte_in(j);
                    if (q<=0) return 0;
                    put(j,q); j->quant[id][i]=q;
                }
            }
        } else if (m==0xdd) {
            if (left!=2 || (j->interval=read16(j))<0) return 0;
            put16(j,j->interval);
        } else if (m==0xc0) {
            if (j->width || left!=15 || byte_in(j)!=8) return 0;
            int h=read16(j), w=read16(j);
            if (h<1 || h>MAX_H || w<1 || w>MAX_W || byte_in(j)!=3) return 0;
            j->height=h; j->width=w;
            put(j,8); put16(j,h); put16(j,w); put(j,3);
            for (int k=0;k<3;k++) {
                int id=byte_in(j), hv=byte_in(j), q=byte_in(j);
                if (id!=k+1 || q<0 || q>3) return 0;
                if (k==0) {
                    if (hv!=0x11 && hv!=0x21 && hv!=0x22) return 0;
                    j->hs=hv>>4; j->vs=hv&15;
                } else if (hv!=0x11) return 0;
                j->qid[k]=q;
                put(j,id); put(j,hv); put(j,q);
            }
        } else {
            /* Preserve APPn and COM including Exif orientation, ICC and XMP.
             * MPF offsets into a second image would become invalid. */
            uint32_t tag=0;
            for (int i=0;i<left;i++) {
                int v=byte_in(j);
                if (v<0) return 0;
                if (i<4) tag=(tag<<8)|(uint32_t)v;
                if (m==0xe2 && i==3 && tag==0x4d504600u) return 0;
                if (m==0xee && i==11 && tag==0x41646f62u && v!=1) return 0;
                put(j,v);
            }
        }
        if (j->error) return 0;
    }
}

static int refill(Jpeg *j) {
    if (j->pending) return 0;
    int x=byte_in(j);
    if (x==255) {
        int m;
        do { m=byte_in(j); } while (m==255);
        if (m) { j->pending=m; return 0; }
    }
    if (x<0) return 0;
    j->bits=(j->bits<<8)|(unsigned)x;
    j->nbits+=8;
    return 1;
}
static int symbol(Jpeg *j, const Decoder *d) {
    if (j->nbits<8) refill(j);
    if (j->nbits>=8) {
        int s=d->quick[(j->bits>>(j->nbits-8))&255];
        if (s) { j->nbits-=s>>8; return s&255; }
    }
    for (int n=j->nbits>=8 ? 9 : 1;n<=16;n++) {
        if (j->nbits<n && !refill(j)) return -1;
        unsigned code=(j->bits>>(j->nbits-n))&((1u<<n)-1);
        if (code<d->end[n]) {
            j->nbits-=n;
            return d->symbol[code-d->offset[n]];
        }
    }
    return -1;
}
static int receive(Jpeg *j, int n) {
    if (!n) return 0;
    while (j->nbits<n) if (!refill(j)) { j->error=1; return 0; }
    j->nbits-=n;
    int x=(int)(j->bits>>j->nbits)&((1<<n)-1);
    return x<(1<<(n-1)) ? x-((1<<n)-1) : x;
}
static void send(Jpeg *j, unsigned value, int n) {
    j->outbits=(j->outbits<<n)|value;
    j->outlen+=n;
    while (j->outlen>=8) {
        j->outlen-=8;
        int b=(int)((j->outbits>>j->outlen)&255);
        put(j,b);
        if (b==255) put(j,0);
    }
}
static int send_value(Jpeg *j, const Code *table, int run, int v, int limit) {
    unsigned mag=(unsigned)(v<0 ? -v : v);
    int n=mag ? 32-__builtin_clz(mag) : 0;
    if (n>limit) return 0;
    Code c=table[run*16+n];
    if (!c.length) return 0;
    send(j,c.code,c.length);
    if (n) send(j,(v<0 ? (1u<<n)-1-mag : mag),n);
    return !j->error;
}
static int end_scan(Jpeg *j, int side, int m) {
    if (side) {
        int n=(8-j->outlen)&7;
        if (n) send(j,(1u<<n)-1,n);
        put16(j,0xff00|m);
    } else {
        if (j->nbits>7 || marker(j)!=m) return 0;
        j->nbits=0;
    }
    return !j->error;
}
static int begin_mcu(Jpeg *j, int side) {
    if (!j->interval) return 1;
    if (j->count[side]==j->interval) {
        if (!end_scan(j,side,0xd0+(j->restart[side]&7))) return 0;
        j->restart[side]++;
        j->count[side]=0;
        for (int k=0;k<3;k++) j->pred[side][k]=0;
    }
    j->count[side]++;
    return 1;
}

/* Orthogonal 8-point transform. Q14 basis matrix, factorized into even
 * and odd frequencies. The two passes transpose into the temporary block.
 * A dequantized coefficient is bounded by 2048 before either IDCT pass. */
enum { A=5793, B=8035, C=7568, D=6811, E=4551, F=3135, G=1598 };
static void inverse(const int *s, int *d, int shift) {
    int half=1<<(shift-1);
    if (!(s[1]|s[2]|s[3]|s[4]|s[5]|s[6]|s[7])) {
        int value=(A*s[0]+half)>>shift;
        for (int i=0;i<8;i++) d[i*8]=value;
        return;
    }
    int p=A*(s[0]+s[4])+half, q=A*(s[0]-s[4])+half;
    int r=C*s[2]+F*s[6], t=F*s[2]-C*s[6];
    int u=B*s[1]+D*s[3]+E*s[5]+G*s[7];
    int v=D*s[1]-G*s[3]-B*s[5]-E*s[7];
    int w=E*s[1]-B*s[3]+G*s[5]+D*s[7];
    int z=G*s[1]-E*s[3]+D*s[5]-B*s[7];
    d[0]=(p+r+u)>>shift; d[56]=(p+r-u)>>shift;
    d[8]=(q+t+v)>>shift; d[48]=(q+t-v)>>shift;
    d[16]=(q-t+w)>>shift; d[40]=(q-t-w)>>shift;
    d[24]=(p-r+z)>>shift; d[32]=(p-r-z)>>shift;
}
static void forward(const int *s, int *d) {
    int a=s[0]+s[7], b=s[1]+s[6], c=s[2]+s[5], e=s[3]+s[4];
    int u=s[0]-s[7], v=s[1]-s[6], w=s[2]-s[5], z=s[3]-s[4];
    d[0]=(A*(a+b+c+e)+8192)>>14;
    d[32]=(A*(a-b-c+e)+8192)>>14;
    d[16]=(C*(a-e)+F*(b-c)+8192)>>14;
    d[48]=(F*(a-e)-C*(b-c)+8192)>>14;
    d[8]=(B*u+D*v+E*w+G*z+8192)>>14;
    d[24]=(D*u-G*v-B*w-E*z+8192)>>14;
    d[40]=(E*u-B*v+G*w+D*z+8192)>>14;
    d[56]=(G*u-E*v+D*w-B*z+8192)>>14;
}
static int decode_block(Jpeg *j, int k, int x, int y) {
    int a[64], tmp[64];
    const int *qt=j->quant[j->qid[k]];
    int n=symbol(j,j->din[k]);
    if (n<0) return 0;
    int dc=(j->pred[0][k]+=receive(j,n));
    a[0]=dc*qt[0];
    if (a[0]<-2048 || a[0]>2048 || j->error) return 0;
    for (int i=1;i<64;i++) a[i]=0;
    for (int i=1;i<64;) {
        int s=symbol(j,j->ain[k]);
        if (s<0) return 0;
        if (!s) break;
        if (s==240) { i+=16; if (i>64) return 0; continue; }
        i+=s>>4;
        if (i>=64 || !(s&15)) return 0;
        int v=receive(j,s&15)*qt[i];
        if (v < -2048 || v>2048 || j->error) return 0;
        a[zig[i++]]=v;
    }
    for (int i=0;i<8;i++) inverse(a+8*i,tmp+i,12);
    for (int i=0;i<8;i++) inverse(tmp+8*i,a+i,16);
    int h=k ? j->hs : 1, v=k ? j->vs : 1;
    for (int i=0;i<8;i++) {
        uint8_t *row=&j->rows[k][(y+i*v)%ROWS][x];
        for (int z=0;z<8;z++) {
            int u=a[8*i+z]+128;
            row[h*z]=(uint8_t)(u<0 ? 0 : u>255 ? 255 : u);
            if (h==2) row[h*z+1]=row[h*z];
        }
        if (v==2) {
            uint8_t *next=&j->rows[k][(y+i*v+1)%ROWS][x];
            for (int z=0;z<16;z++) next[z]=row[z];
        }
    }
    return 1;
}
static int encode_block(Jpeg *j, int k, int x, int y) {
    int a[64], tmp[64];
    int h=k ? j->hs : 1, v=k ? j->vs : 1;
    for (int i=0;i<8;i++) {
        const uint8_t *row=&j->band[k][y+v*i][x];
        for (int z=0;z<8;z++) {
            int lum=row[h*z];
            if (h==2) lum+=row[h*z+1];
            if (v==2) lum+=j->band[k][y+v*i+1][x+h*z]+j->band[k][y+v*i+1][x+h*z+1];
            a[8*i+z]=lum*(16/(h*v))-128*16;
        }
        forward(a+8*i,tmp+i);
    }
    for (int i=0;i<8;i++) forward(tmp+8*i,a+i);
    int run=0;
    const int *qt=j->quant[j->qid[k]];
    Code *ac=j->aout[k!=0];
    for (int i=0;i<64;i++) {
        int coeff=a[zig[i]], q=qt[i]*16;
        int mag=(coeff<0 ? -coeff : coeff)+q/2;
        if (i && mag<q) { run++; continue; }
        int value=mag/q;
        if (coeff<0) value=-value;
        if (!i) {
            int delta=value-j->pred[1][k];
            j->pred[1][k]=value;
            if (!send_value(j,j->dout[k!=0],0,delta,11)) return 0;
        } else {
            while (run>=16) { send(j,ac[240].code,ac[240].length); run-=16; }
            if (!send_value(j,ac,run,value,10)) return 0;
            run=0;
        }
    }
    if (run) send(j,ac[0].code,ac[0].length);
    return !j->error;
}

static int group(Jpeg *j, int first, int encode) {
    for (int x=0;x<j->width;x+=j->hs*8) {
        if (!begin_mcu(j,encode)) return 0;
        for (int k=0;k<3;k++) {
            int v=k ? 1 : j->vs, h=k ? 1 : j->hs;
            for (int row=0;row<v;row++) for (int col=0;col<h;col++) {
                int bx=x+col*8, by=row*8;
                if (encode) {
                    if (!encode_block(j,k,bx,by)) return 0;
                } else if (!decode_block(j,k,bx,first+by)) return 0;
            }
        }
    }
    return 1;
}
static int texture(Jpeg *j, int first, const FilmTexture *p) {
    int span=j->hs*8;
    int padded=(j->width+span-1)&-span;
    for (int i=0;i<j->vs*8;i++) {
        int y=first+i;
        if (y>=j->height) {
            for (int k=0;k<3;k++) for (int x=0;x<padded;x++)
                j->band[k][i][x]=j->band[k][i-1][x];
            continue;
        }
        const uint8_t *rows[3][5];
        for (int t=0;t<5;t++) {
            int r=y+t-2;
            if (r<0) r=0;
            if (r>=j->height) r=j->height-1;
            for (int k=0;k<3;k++) rows[k][t]=j->rows[k][r%ROWS];
        }
        if (!film_texture_row(p,rows[0],rows[1],rows[2],j->band[0][i],j->band[1][i],
                              j->band[2][i],(uint32_t)j->width,0,(uint32_t)y)) return 0;
        for (int k=0;k<3;k++) for (int x=j->width;x<padded;x++)
            j->band[k][i][x]=j->band[k][i][j->width-1];
    }
    return 1;
}

int film_jpeg_process(FilmJpegRead read, void *src, FilmJpegWrite write, void *dst,
                      void *workspace, uint32_t size, const FilmTexture *p) {
    if (!read || !write || !workspace || ((uintptr_t)workspace&7) ||
        size<sizeof(Jpeg) || !p || p->grain>100 || p->glow>100 || p->skin>100) return 0;
    Jpeg *j=workspace;
    for (unsigned i=0;i<offsetof(Jpeg,input);i++) ((uint8_t *)j)[i]=0;
    j->read=read; j->src=src; j->write=write; j->dst=dst;
    if (!headers(j)) return -1;
    int step=j->vs*8;
    if (!group(j,0,0)) return -2;
    for (int first=0;first<j->height;first+=step) {
        if (first+step<j->height && !group(j,first+step,0)) return -2;
        if (!texture(j,first,p)) return -3;
        if (!group(j,first,1)) return -4;
    }
    if (!end_scan(j,0,0xd9) || !end_scan(j,1,0xd9) || !flush(j)) return -5;
    return 1;
}
