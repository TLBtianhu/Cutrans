#include "Cutrans.h"
#include "media/Location.h"
#include "media/Region.h"
#include <math.h>

typedef struct {
    int n;
    double step, gate;
} Scan;

typedef struct {
    int left, width, start;
} Band;

static Scan settings(CT *c, CTV values) {
    return (Scan){
        (int)c->number(c->get(values, "bands")),
        c->number(c->get(values, "step")) / 1000,
        c->number(c->get(values, "gate")) / 100
    };
}

// Round boundaries down independently. Even very narrow images keep all columns.
static Band window(Scan scan, int i, int width) {
    int left = (int)((int64_t)i * width / scan.n);
    int right = (int)((int64_t)(i + 1) * width / scan.n);
    int size = right - left;
    int start = (int)(scan.gate * (width - 1)) - size / 2;
    if (start < 0) start = 0;
    if (start > width - size) start = width - size;
    return (Band){left, size, start};
}

static double sample_time(Scan scan, int i, double t, int reverse) {
    double offset = scan.step * i;
    return reverse ? t - offset : t + offset;
}

CTV ct_render(CT *c, CTV values) {
    Scan scan = settings(c, values);
    uint64_t source = (uint64_t)c->number(c->get(values, "source"));
    int width = (int)c->number(c->get(c->request, "width"));
    CTRegion tile;
    if (!ct_region(c,c->request,&tile)) return c->fail(c,"画面区域无效");
    double t = c->number(c->get(c->request, "t"));
    size_t stride = (size_t)tile.width * 4;
    void *out;
    CTV image = c->buffer(c, stride * tile.height, &out);
    if (!image) return NULL;
    for (int i = 0; i < scan.n; i++) {
        Band b = window(scan, i, width);
        int left = b.left > tile.x ? b.left : tile.x;
        int right = b.left + b.width < tile.x + tile.width ? b.left + b.width : tile.x + tile.width;
        if (left >= right) continue;
        CTRegion area = {b.start + (left - b.left), tile.y, right - left, tile.height};
        CTV request = c->clone(c, c->request), rect = ct_region_rect(c,area);
        CTV time = c->num(c, sample_time(scan, i, t, 0));
        if (!request || !time || !rect) return NULL;
        c->put(c, request, "t", time);
        c->put(c, request, "region", rect);
        CTV frame = c->read(c, source, request);
        if (!frame) return NULL;
        CTImageView view;
        if (!ct_region_view(c,request,frame,&view)) return c->fail(c,"固定机位图像尺寸不符");
        for (int y = 0; y < tile.height; y++)
            memcpy((unsigned char *)out + stride*y + (size_t)(left-tile.x)*4,
                   view.pixels + y*view.stride, (size_t)area.width*4);
    }
    return image;
}

CTV ct_locate(CT *c, CTV values) {
    CTV input=ct_media_position(c);
    if (!input) return c->fail(c,"媒体位置无效");
    Scan scan = settings(c, values);
    CTV q = c->request;
    int reverse = c->number(c->get(q, "reverse")) != 0;
    int width = (int)c->number(c->get(input, "width"));
    double x = c->number(c->get(input, "x"));
    double t = c->number(c->get(input, "t"));
    const char *branch = c->text(c->get(q, "branch"));
    const char *signal = c->text(c->get(input, "signal"));
    CTV list = c->array(c);
    if (!list || (signal && strcmp(signal, "image"))) return list;
    for (int i = 0; i < scan.n; i++) {
        char name[] = {'s', (char)('0' + i/10), (char)('0' + i%10), 0};
        if (branch && strcmp(branch, name)) continue;
        double mapped = 0;
        if (width) {
            Band b = window(scan, i, width);
            int from = reverse ? b.start : b.left;
            int to = reverse ? b.left : b.start;
            if (x < from || x >= from + b.width) continue;
            // Preserve the source pixel even if the fractional part rounds up.
            int col = (int)x;
            int target = to + (col - from);
            mapped = target + (x - col);
            if (mapped >= target + 1) mapped = nextafter(target + 1, target);
        }
        CTV pos = ct_media_time(c, sample_time(scan, i, t, reverse));
        CTV key = c->str(c, name);
        if (!pos || !key) return NULL;
        c->put(c, pos, "branch", key);
        if (width && !ct_media_point(c, pos, mapped, c->number(c->get(input, "y")))) return NULL;
        c->append(c, list, pos);
    }
    return list;
}
