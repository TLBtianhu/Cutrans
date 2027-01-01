#include "quietspan.h"
#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned char Byte;
typedef struct {
    uint32_t frames, rate;
    unsigned channels, bytes;
    int is_float;
} Wave;

static uint32_t read_le(const Byte *p, unsigned n) {
    uint32_t v = 0;
    for (unsigned i = 0; i < n; ++i) v |= (uint32_t)p[i] << (8*i);
    return v;
}

static void write_le(Byte *p, uint32_t v, unsigned n) {
    for (unsigned i = 0; i < n; ++i) p[i] = (Byte)(v >> (8*i));
}

static int read_header(FILE *in, Wave *w) {
    Byte b[16];
    if (fread(b, 1, 12, in) != 12 || memcmp(b, "RIFF", 4) || memcmp(b+8, "WAVE", 4))
        return 0;
    uint32_t left = read_le(b+4, 4);
    if (left < 4) return 0;
    left -= 4;
    int have_fmt = 0;
    while (left >= 8 && fread(b, 1, 8, in) == 8) {
        left -= 8;
        uint32_t n = read_le(b+4, 4);
        if (n > left || ((n & 1) && n == left)) return 0;
        /* RIFF sizes exclude the alignment byte. */
        left -= n + (n & 1);
        if (!memcmp(b, "fmt ", 4)) {
            if (have_fmt || n < 16 || fread(b, 1, 16, in) != 16) return 0;
            unsigned format = read_le(b, 2), bits = read_le(b+14, 2);
            if (!((format == 1 && (bits == 16 || bits == 24 || bits == 32)) ||
                  (format == 3 && bits == 32))) return 0;
            w->rate = read_le(b+4, 4);
            w->channels = read_le(b+2, 2);
            w->bytes = bits / 8;
            w->is_float = format == 3;
            if ((w->channels != 1 && w->channels != 2) ||
                read_le(b+12, 2) != w->channels * w->bytes) return 0;
            have_fmt = 1;
            n -= 16;
        } else if (!memcmp(b, "data", 4)) {
            if (!have_fmt || n % (w->channels * w->bytes)) return 0;
            w->frames = n / (w->channels * w->bytes);
            return w->frames <= (UINT32_MAX - 50) / (4*w->channels);
        }
        if (fseek(in, (long)n + (n & 1), SEEK_CUR)) return 0;
    }
    return 0;
}

static int write_header(FILE *out, Wave w) {
    Byte b[58] = {0};
    uint32_t size = w.frames * 4 * w.channels;
    memcpy(b, "RIFF", 4);
    write_le(b+4, size+50, 4);
    memcpy(b+8, "WAVEfmt ", 8);
    write_le(b+16, 18, 4);
    write_le(b+20, 3, 2);
    write_le(b+22, w.channels, 2);
    write_le(b+24, w.rate, 4);
    write_le(b+28, w.rate * 4 * w.channels, 4);
    write_le(b+32, 4 * w.channels, 2);
    write_le(b+34, 32, 2);
    memcpy(b+38, "fact", 4);
    write_le(b+42, 4, 4);
    write_le(b+46, w.frames, 4);
    memcpy(b+50, "data", 4);
    write_le(b+54, size, 4);
    return fwrite(b, 1, sizeof b, out) == sizeof b;
}

static int process_file(FILE *in, FILE *out, Wave w, QuietSpan *s, unsigned block) {
    Byte *packed = malloc(block * w.channels * 4);
    float *samples = malloc(block * w.channels * sizeof(float));
    int ok = packed && samples && write_header(out, w);
    uint32_t left = w.frames;
    while (ok && left) {
        unsigned frames = left < block ? left : block;
        unsigned n = frames * w.channels;
        if (fread(packed, w.bytes, n, in) != n) {
            ok = 0;
            break;
        }
        for (unsigned i = 0; i < n; ++i) {
            uint32_t bits = read_le(packed+i*w.bytes, w.bytes);
            if (w.is_float) {
                memcpy(&samples[i], &bits, 4);
            } else {
                uint32_t sign = 1u << (8*w.bytes - 1);
                samples[i] = (float)(((int64_t)(bits ^ sign) - sign) / (double)sign);
            }
        }
        qs_process(s, samples, samples, frames);
        for (unsigned i = 0; i < n; ++i) {
            uint32_t bits;
            memcpy(&bits, &samples[i], 4);
            write_le(packed+4*i, bits, 4);
        }
        ok = fwrite(packed, 4, n, out) == n;
        left -= frames;
    }
    free(samples);
    free(packed);
    return ok;
}

static void usage(void) {
    fputs("QuietSpan INPUT.wav OUTPUT.wav [option value] ...\n"
          "PCM16/24/32 or float32 WAV, 1-2 channels, 8-192 kHz. Output is a new float32 WAV.\n"
          "--threshold -34 dBFS   --ratio 3         --range 24 dB\n"
          "--attack 3 ms          --release 125 ms  --hold 80 ms\n"
          "--highpass 85 Hz       --block 1024 frames\n"
          "Enter numbers without units. Set --range 0 for unity gain.\n", stderr);
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "--help")) { usage(); return 0; }
    if (argc < 3 || !(argc & 1)) { usage(); return 2; }
    QsSettings p = qs_defaults();
    double block = 1024;
    struct Option { const char *name; double *dest; } options[] = {
        {"--threshold", &p.threshold_db}, {"--ratio", &p.ratio}, {"--range", &p.range_db},
        {"--attack", &p.attack_ms}, {"--release", &p.release_ms}, {"--hold", &p.hold_ms},
        {"--highpass", &p.highpass_hz}, {"--block", &block}, {NULL, NULL}
    };
    for (int i = 3; i < argc; i += 2) {
        struct Option *o = options;
        while (o->name && strcmp(o->name, argv[i])) ++o;
        char *end;
        errno = 0;
        double value = strtod(argv[i+1], &end);
        if (!o->name || end == argv[i+1] || *end || errno || !isfinite(value)) {
            fprintf(stderr, "Invalid option or value: %s %s\n", argv[i], argv[i+1]);
            return 2;
        }
        *o->dest = value;
    }
    if (block < 1 || block > 1048576 || floor(block) != block) {
        fputs("Block must be a whole number of frames in 1..1048576.\n", stderr);
        return 2;
    }
    FILE *in = fopen(argv[1], "rb");
    if (!in) { perror(argv[1]); return 1; }
    Wave w = {0};
    if (!read_header(in, &w)) {
        fputs("Invalid, unsupported or oversized WAV file.\n", stderr);
        fclose(in);
        return 1;
    }
    QuietSpan *s = qs_create(w.rate, w.channels, p);
    if (!s) {
        fputs("Unsupported rate, out-of-range setting or insufficient memory.\n", stderr);
        fclose(in);
        return 1;
    }
    FILE *out = fopen(argv[2], "wbx");
    if (!out) {
        perror(argv[2]);
        qs_destroy(s);
        fclose(in);
        return 1;
    }
    int ok = process_file(in, out, w, s, (unsigned)block);
    if (fclose(out)) ok = 0;
    fclose(in);
    QsMeter m = qs_meter(s);
    qs_destroy(s);
    if (!ok) {
        fputs("Processing failed (truncated audio, write or allocation error).\n", stderr);
        remove(argv[2]);
        return 1;
    }
    printf("%" PRIu64 " frames, %u Hz, %u ch, peak %.6f -> %.6f, final reduction %.2f dB\n",
           m.frames, w.rate, w.channels, m.input_peak, m.output_peak, m.reduction_db);
    return 0;
}
