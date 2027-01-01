/* A test producer for the canonical P7 files emitted by bench.c.
   Native requests borrow the exact same asset bytes as scaled previews. */
#include "Cutrans.h"
#include <stdio.h>

CTV ct_render(CT *c, CTV values) {
    uint64_t file = (uint64_t)c->number(c->get(values, "file"));
    if (!file) return c->fail(c, "请导入测试卡");
    CTV asset = c->asset(c, file);
    size_t size = 0;
    const uint8_t *bytes = c->data(asset, &size);
    if (!bytes) return NULL;
    char hdr[128] = {0};
    memcpy(hdr, bytes, size < 127 ? size : 127);
    int sw = 0, sh = 0, header = 0;
    if (sscanf(hdr, "P7\nWIDTH %5d\nHEIGHT %5d\nDEPTH 4\nMAXVAL 255\n"
               "TUPLTYPE RGB_ALPHA\nENDHDR%n", &sw, &sh, &header) != 2 ||
        header <= 0 || hdr[header] != '\n' || sw < 1 || sh < 1 ||
        size != header + 1 + (size_t)sw * sh * 4) return c->fail(c, "需要标准测试卡");
    const uint8_t *src = bytes + header + 1;
    int w = (int)c->number(c->get(c->request,"width"));
    int h = (int)c->number(c->get(c->request,"height"));
    if (w < 1 || h < 1) return c->fail(c, "画幅错误");
    void *data = NULL;
    CTV result = c->buffer(c, (size_t)w*h*4, &data);
    if (!result) return NULL;
    if (w == sw && h == sh) memcpy(data, src, (size_t)w*h*4);
    else for (int y = 0; y < h; y++) {
        size_t row = (size_t)y * sh / h * sw;
        for (int x = 0; x < w; x++) {
            size_t pixel = row + (size_t)x * sw / w;
            memcpy((uint8_t *)data + ((size_t)y*w+x)*4, src + pixel*4, 4);
        }
    }
    return result;
}
