#include "Cutrans.h"
#include "media/Location.h"
#include "media/Region.h"

// Each exposure takes the same physical slit at a later instant.
// Tiling both axes uses two instances, each with exactly one source.
typedef struct {
    int vertical, count;
    double center, span;
} Camera;

typedef struct {
    size_t dest, src, length;
    double delay;
} Exposure;

static const char *const labels[2][7] = {
    {"第 1 列", "第 2 列", "第 3 列", "第 4 列", "第 5 列", "第 6 列", "第 7 列"},
    {"第 1 行", "第 2 行", "第 3 行", "第 4 行", "第 5 行", "第 6 行", "第 7 行"}
};
static const char *const branches[2][7] = {
    {"col1", "col2", "col3", "col4", "col5", "col6", "col7"},
    {"row1", "row2", "row3", "row4", "row5", "row6", "row7"}
};

static Camera camera(CT *c, CTV v) {
    const char *axis = c->text(c->get(v, "axis"));
    return (Camera){
        .vertical = axis && axis[0] == 'y',
        .count = (int)c->number(c->get(v, "bands")),
        .center = c->number(c->get(v, "center")),
        .span = c->number(c->get(v, "span"))
    };
}

static Exposure expose(Camera cam, int i, size_t pixels) {
    // Round adjacent endpoints together. A tiny image can have empty strips.
    size_t start = pixels * i / cam.count;
    size_t length = pixels * (i + 1) / cam.count - start;
    double pos = cam.center * pixels - length * .5;
    size_t src = pos > 0 ? (size_t)(pos + .5) : 0;
    if (src + length > pixels) src = pixels - length;
    double f = (double)i / (cam.count - 1);
    return (Exposure){start, src, length, cam.span * f * f};
}

CTV ct_render(CT *c, CTV values) {
    Camera cam = camera(c, values);
    CTV q = c->request;
    size_t width = (size_t)c->number(c->get(q,"width"));
    size_t height = (size_t)c->number(c->get(q,"height"));
    CTRegion tile;
    if (!ct_region(c,q,&tile)) return c->fail(c,"画面区域无效");
    size_t bytes = (size_t)tile.width * tile.height * 4;
    double t = c->number(c->get(q,"t"));
    uint64_t source = (uint64_t)c->number(c->get(values,"source"));
    void *output;
    CTV result = c->buffer(c, bytes, &output);
    if (!result || !output) return NULL;
    for (int i = 0; i < cam.count; ++i) {
        Exposure e = expose(cam, i, cam.vertical ? height : width);
        size_t start = cam.vertical ? tile.y : tile.x, end = start + (cam.vertical ? tile.height : tile.width);
        size_t left = e.dest > start ? e.dest : start;
        size_t right = e.dest + e.length < end ? e.dest + e.length : end;
        if (left >= right) continue;
        int from = (int)(e.src + (left - e.dest)), count = (int)(right - left);
        CTRegion area = cam.vertical ? (CTRegion){tile.x,from,tile.width,count}
                                     : (CTRegion){from,tile.y,count,tile.height};
        CTV req = c->clone(c, q), instant = c->num(c, t + e.delay), rect = ct_region_rect(c,area);
        if (!req || !instant || !rect) return NULL;
        c->put(c, req, "t", instant);
        c->put(c, req, "region", rect);
        CTV frame = c->read(c, source, req);
        if (!frame) return NULL;
        CTImageView view;
        if (!ct_region_view(c,req,frame,&view)) return c->fail(c, "来源图像尺寸错误");
        size_t offset = (left - start) * (cam.vertical ? tile.width : 1);
        for (size_t y = 0; y < area.height; ++y)
            memcpy((uint8_t *)output + (y * tile.width + offset) * 4,
                   view.pixels + y * view.stride, area.width * 4);
    }
    return result;
}

CTV ct_locate(CT *c, CTV values) {
    CTV input=ct_media_position(c);
    if (!input) return c->fail(c,"媒体位置无效");
    Camera cam = camera(c, values);
    CTV q = c->request, positions = c->array(c);
    if (!positions) return NULL;
    const char *signal = c->text(c->get(input, "signal"));
    if (signal && strcmp(signal, "image")) return positions;
    const char *branch = c->text(c->get(q, "branch"));
    int reverse = c->number(c->get(q, "reverse")) != 0;
    double t = c->number(c->get(input, "t"));
    double x = c->number(c->get(input, "x")), y = c->number(c->get(input, "y"));
    size_t extent = (size_t)c->number(c->get(input, cam.vertical ? "height" : "width"));
    for (int i = 0; i < cam.count; ++i) {
        if (branch && strcmp(branches[cam.vertical][i], branch)) continue;
        Exposure e = expose(cam, i, extent);
        CTV hit = ct_media_time(c, reverse ? t - e.delay : t + e.delay);
        if (!hit) return NULL;
        if (extent) {
            double a = cam.vertical ? y : x;
            size_t from = reverse ? e.src : e.dest;
            if (a < from || a >= from + e.length) continue;
            double b = (a - from) + (reverse ? e.dest : e.src);
            if (!ct_media_point(c, hit, cam.vertical ? x : b, cam.vertical ? b : y)) return NULL;
        }
        CTV key = c->str(c, branches[cam.vertical][i]);
        if (!key) return NULL;
        c->put(c, hit, "branch", key);
        c->put(c, hit, "label", c->str(c, labels[cam.vertical][i]));
        c->append(c, positions, hit);
    }
    return positions;
}
