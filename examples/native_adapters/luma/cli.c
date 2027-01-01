#define _POSIX_C_SOURCE 200809L
#include "luma.h"
#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int parse_int(const char *s, int *value) {
    char *end;
    errno = 0;
    long v = strtol(s, &end, 10);
    if (errno || end == s || *end || v < INT_MIN || v > INT_MAX) return 0;
    *value = (int)v;
    return 1;
}

static int token(FILE *f, char s[64]) {
    int c;
    do {
        c = fgetc(f);
        if (c == '#') {
            while (c != EOF && c != '\n') c = fgetc(f);
        }
    } while (isspace(c));
    int i = 0;
    while (c != EOF && !isspace(c)) {
        if (i == 63 || c == 0) return 0;
        s[i++] = (char)c;
        c = fgetc(f);
    }
    if (c == '\r') {
        int next = fgetc(f);
        if (next != '\n' && next != EOF) ungetc(next, f);
    }
    s[i] = 0;
    return c != EOF && i != 0;
}

static uint8_t *read_pixels(FILE *f, int *w, int *h, int *depth) {
    char key[64], value[64];
    int maxval = 0;
    if (!token(f, key)) return NULL;
    if (!strcmp(key, "P6")) {
        *depth = 3;
        if (!token(f, value) || !parse_int(value, w) ||
            !token(f, value) || !parse_int(value, h) ||
            !token(f, value) || !parse_int(value, &maxval)) return NULL;
    } else if (!strcmp(key, "P7")) {
        for (;;) {
            if (!token(f, key)) return NULL;
            if (!strcmp(key, "ENDHDR")) break;
            if (!token(f, value)) return NULL;
            if (!strcmp(key, "TUPLTYPE")) {
                if (strcmp(value, "RGB_ALPHA")) return NULL;
                continue;
            }
            int *field = !strcmp(key, "WIDTH") ? w : !strcmp(key, "HEIGHT") ? h :
                         !strcmp(key, "MAXVAL") ? &maxval : !strcmp(key, "DEPTH") ? depth : NULL;
            if (!field || !parse_int(value, field)) return NULL;
        }
        if (*depth != 4) return NULL;
    } else return NULL;
    if (*w <= 0 || *h <= 0 || maxval != 255 ||
        (uint64_t)*w * *h > (UINT32_MAX - 54) / 4) return NULL;
    size_t stride = 4u * *w;
    uint8_t *buf = malloc(stride * *h);
    if (!buf) return NULL;
    for (int y = 0; y < *h; y++) {
        uint8_t *p = buf + y * stride;
        if (fread(p, (size_t)*depth, (size_t)*w, f) != (size_t)*w) {
            free(buf);
            return NULL;
        }
        if (*depth == 3) {
            for (int x = *w - 1; x >= 0; x--) {
                p[4u*x+3] = 255;
                p[4u*x+2] = p[3u*x+2];
                p[4u*x+1] = p[3u*x+1];
                p[4u*x]   = p[3u*x];
            }
        }
    }
    return buf;
}

static void set32(uint8_t *p, uint32_t n) {
    for (int b = 0; b < 4; b++) p[b] = (uint8_t)(n >> (8*b));
}

/* Reuse the no-longer-needed output buffer when packing rows. */
static int write_pixels(FILE *f, uint8_t *img, int w, int h, int depth, int bmp) {
    if (depth == 4) {
        if (fprintf(f, "P7\nWIDTH %d\nHEIGHT %d\nDEPTH 4\nMAXVAL 255\n"
                       "TUPLTYPE RGB_ALPHA\nENDHDR\n", w, h) < 0) return 0;
        return fwrite(img, 4u*w, h, f) == (size_t)h;
    }
    size_t line = (size_t)w * 3;
    size_t pitch = bmp ? (line + 3) & ~(size_t)3 : line;
    if (bmp) {
        uint8_t header[54] = {'B','M'};
        set32(header + 2, (uint32_t)(54 + pitch * h));
        set32(header + 10, 54);
        set32(header + 14, 40);
        set32(header + 18, (uint32_t)w);
        set32(header + 22, (uint32_t)-h);
        header[26] = 1;
        header[28] = 24;
        if (fwrite(header, 1, 54, f) != 54) return 0;
    } else if (fprintf(f, "P6\n%d %d\n255\n", w, h) < 0) return 0;
    for (int y = 0; y < h; y++) {
        uint8_t *p = img + (size_t)y * w * 4;
        for (int x = 0; x < w; x++) {
            uint8_t r = p[4u*x], g = p[4u*x+1], b = p[4u*x+2];
            p[3u*x] = bmp ? b : r;
            p[3u*x+1] = g;
            p[3u*x+2] = bmp ? r : b;
        }
        memset(p + line, 0, pitch - line);
        if (fwrite(p, 1, pitch, f) != pitch) return 0;
    }
    return 1;
}

static int usage(void) {
    fputs("Luma | local detail and noise control\n"
          "luma INPUT OUTPUT [--radius 1..127] [--strength -100..300]\n"
          "                  [--noise 0..64] [--edge 1..255]\n"
          "8-bit P6 RGB to .ppm or .bmp, P7 RGBA to .pam, straight alpha.\n"
          "Defaults: radius 9px, strength +120%, noise 4, edge 32.\n"
          "Use negative strength for denoising or 0 for a lossless copy.\n", stderr);
    return 2;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--help")) { usage(); return 0; }
    if (argc < 3 || argc % 2 == 0) return usage();
    LumaSettings p = LUMA_DEFAULTS;
    for (int i = 3; i < argc; i += 2) {
        int *param = !strcmp(argv[i], "--radius") ? &p.radius :
                     !strcmp(argv[i], "--strength") ? &p.strength :
                     !strcmp(argv[i], "--noise") ? &p.noise :
                     !strcmp(argv[i], "--edge") ? &p.edge : NULL;
        if (!param || !parse_int(argv[i+1], param)) return usage();
    }
    if (!luma_valid(p)) return usage();
    FILE *in = fopen(argv[1], "rb");
    if (!in) { perror(argv[1]); return 1; }
    int w = 0, h = 0, depth = 0;
    uint8_t *src = read_pixels(in, &w, &h, &depth);
    fclose(in);
    if (!src) {
        fprintf(stderr, "Cannot load %s. Check header, data size and memory.\n", argv[1]);
        return 1;
    }
    const char *ext = strrchr(argv[2], '.');
    int bmp = ext && !strcmp(ext, ".bmp");
    if (!ext || (depth == 4 ? !!strcmp(ext, ".pam") : !bmp && strcmp(ext, ".ppm"))) {
        free(src);
        return usage();
    }
    size_t stride = (size_t)w * 4;
    uint8_t *dst = malloc(stride * h);
    LumaColumn *tmp = calloc((size_t)w, sizeof(*tmp));
    int ok = 0;
    if (!dst || !tmp || luma_apply(src, stride, dst, stride, w, h, p, tmp, w)) {
        fputs("Cannot allocate or process image.\n", stderr);
    } else {
        FILE *out = fopen(argv[2], "wb");
        if (out) {
            ok = write_pixels(out, dst, w, h, depth, bmp);
            if (fclose(out)) ok = 0;
        }
        if (!ok) perror(argv[2]);
    }
    free(tmp);
    free(dst);
    free(src);
    return ok ? 0 : 1;
}
