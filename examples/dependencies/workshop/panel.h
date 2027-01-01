// Both editor packages use this drawing code at build time. No shared runtime state.
#pragma once
#include "Cutrans.h"
#include <CoreGraphics/CoreGraphics.h>
#include <CoreText/CoreText.h>
#include <stdio.h>

typedef struct {
    CGContextRef cg;
    CTFontRef font;
    CTV bytes;
    double w, h;
} Panel;

static CFStringRef utf8(const char *s) {
    return CFStringCreateWithCString(NULL, s, kCFStringEncodingUTF8);
}

static int begin_panel(CT *c, Panel *p) {
    size_t w = (size_t)c->number(c->get(c->request, "width"));
    size_t h = (size_t)c->number(c->get(c->request, "height"));
    if (!w || !h || w > SIZE_MAX/4/h) return 0;
    void *data = NULL;
    p->bytes = c->buffer(c, w*h*4, &data);
    if (!p->bytes || !data) return 0;
    CGColorSpaceRef color = CGColorSpaceCreateDeviceRGB();
    if (!color) return 0;
    p->cg = CGBitmapContextCreate(data, w, h, 8, w*4, color,
                                   kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
    CGColorSpaceRelease(color);
    if (!p->cg) return 0;
    double scale = ct_scale(c);
    p->w = w / scale;
    p->h = h / scale;
    CGContextScaleCTM(p->cg, scale, scale);
    CFStringRef name = utf8("PingFangSC-Medium");
    p->font = name ? CTFontCreateWithName(name, 14, NULL) : NULL;
    if (name) CFRelease(name);
    if (!p->font) CGContextRelease(p->cg);
    return p->font != NULL;
}

static CTV end_panel(Panel p) {
    CFRelease(p.font);
    CGContextRelease(p.cg);
    return p.bytes;
}

static void box(Panel p, double x, double y, double w, double h,
                double radius, unsigned rgb) {
    if (w <= 0 || h <= 0) return;
    CGRect rect = CGRectMake(x, p.h-y-h, w, h);
    CGContextSetRGBFillColor(p.cg, (rgb >> 16) / 255., ((rgb >> 8) & 255) / 255.,
                             (rgb & 255) / 255., 1);
    if (radius <= 0) {
        CGContextFillRect(p.cg, rect);
        return;
    }
    if (radius > w/2) radius = w/2;
    if (radius > h/2) radius = h/2;
    CGPathRef path = CGPathCreateWithRoundedRect(rect, radius, radius, NULL);
    if (!path) return;
    CGContextAddPath(p.cg, path);
    CGContextFillPath(p.cg);
    CGPathRelease(path);
}

static void label(Panel p, double x, double y, double maxWidth, unsigned rgb, const char *title) {
    CFStringRef s = utf8(title);
    CGColorRef ink = CGColorCreateGenericRGB((rgb >> 16) / 255., ((rgb >> 8) & 255) / 255.,
                                             (rgb & 255) / 255., 1);
    const void *keys[] = {kCTFontAttributeName, kCTForegroundColorAttributeName};
    const void *values[] = {p.font, ink};
    CFDictionaryRef attrs = ink ? CFDictionaryCreate(NULL, keys, values, 2,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) : NULL;
    CFAttributedStringRef str = s && attrs ? CFAttributedStringCreate(NULL, s, attrs) : NULL;
    CTLineRef line = str ? CTLineCreateWithAttributedString(str) : NULL;
    if (line) {
        double ascent, descent;
        double width = CTLineGetTypographicBounds(line, &ascent, &descent, NULL);
        double scale = width > maxWidth ? maxWidth / width : 1;
        if (scale > p.h/65) scale = p.h/65;
        CGContextSaveGState(p.cg);
        CGContextTranslateCTM(p.cg, x, p.h-y);
        CGContextScaleCTM(p.cg, scale, scale);
        CGContextSetTextPosition(p.cg, -width/2, (descent-ascent)/2);
        CTLineDraw(line, p.cg);
        CGContextRestoreGState(p.cg);
        CFRelease(line);
    }
    if (str) CFRelease(str);
    if (attrs) CFRelease(attrs);
    if (ink) CGColorRelease(ink);
    if (s) CFRelease(s);
}

static int quota(CT *c, CTV values, int pm) {
    return (int)c->number(c->get(values, pm ? "pm" : "am"));
}

static CTV edit(CT *c, CTV reply, CTV values, int pm, int n) {
    CTV next = c->clone(c, values);
    if (!next) return NULL;
    c->put(c, next, pm ? "pm" : "am", c->num(c, n));
    c->put(c, reply, "values", next);
    return reply;
}
