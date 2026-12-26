/* Included by native_ui.c. Resource 606 has three touch-sensitive sliders.
 * Reuse the same controls across four pages, including front/rear dials. */
static unsigned detail_page;
static const char *const captions[FIELD_COUNT][3]={
    {"Exposure","曝光","曝光"}, {"Saturation","饱和度","飽和度"},
    {"Contrast","对比度","對比度"}, {"Strength","胶片强度","底片強度"},
    {"Skin protect","肤色保护","膚色保護"}, {"Highlights","高光","高光"},
    {"Shadows","阴影","陰影"}, {"Grain (copy)","颗粒（副本）","顆粒（副本）"},
    {"Glow (copy)","辉光（副本）","輝光（副本）"},
    {"Portrait (copy)","局部柔肤（副本）","局部柔膚（副本）"},
    {"Auto copy","自动生成副本","自動產生副本"},
    {"SET Latest JPG","SET 处理最新照片","SET 處理最新相片"}
};
static void detail_update(void){
    unsigned lang=film_locale();
    static const char *const pages[]={"1/4  INFO","2/4  INFO","3/4  INFO","4/4  INFO"};
    text(ui.shell,3,film_unsaved()?LABEL("Unsaved","未保存","未儲存"):pages[detail_page]);
    for(unsigned i=0;i<3;i++){
        unsigned field=i+detail_page*3;
        int32_t v=film_param(ui.detail_slot,field);
        char *p=append(ui.detail_text[i],captions[field][lang]);
        p=append(p," ");
        if(field==EXPOSURE){
            int e=v;
            *p++=e<0?'-':'+';
            if(e<0)e=-e;
            *p++='0'+e/3;
            if(e%3){*p++=' ';*p++='0'+e%3;*p++='/';*p++='3';}
            append(p," EV");
        }else if(field==AUTOMATIC){
            append(p,v?LABEL("On","开","開"):LABEL("Off","关","關"));
        }else if(field==EXPORT){
            append(p,film_status());
        }else if(film_min(field)<0){
            signed_value(p,v);
        }else{
            if(v==10)*p++='1';
            *p++='0'+v%10;
            append(p,v?"0%":"%");
        }
        word(ui.list,6+i,0xc1d00,film_min(field));
        word(ui.list,6+i,0xc1e00,film_max(field));
        word(ui.list,6+i,0xc2800,v);
        text(ui.list,6+i,ui.detail_text[i]);
    }
    N1(0xe0b85e60)(ui.list);
}
