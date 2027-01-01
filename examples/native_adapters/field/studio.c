#define _DARWIN_C_SOURCE 1
#define _POSIX_C_SOURCE 200809L
#include "flow.h"
#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

enum State { IDLE, QUEUED, PAINTING, READY, CANCELLED, ERROR };
static const char *states[] = {"idle","queued","painting","ready","cancelled","error"};

typedef struct {
    pthread_mutex_t lock;
    pthread_cond_t changed;
    pthread_t worker;
    unsigned generation, rows;
    enum State state;
    bool cancel, quit;
    Flow params;
    uint8_t *image;
    double kernel_ms;
} Studio;
typedef struct { Studio *studio; unsigned generation; } Ticket;

static double ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec*1000. + ts.tv_nsec*1e-6;
}

static size_t peak(void) {
    struct rusage r;
    if (getrusage(RUSAGE_SELF,&r)) return 0;
#ifdef __APPLE__
    return (size_t)r.ru_maxrss;
#else
    return (size_t)r.ru_maxrss*1024u;
#endif
}

static bool progress(void *data, unsigned rows) {
    Ticket *ticket = data;
    Studio *s = ticket->studio;
    pthread_mutex_lock(&s->lock);
    bool abort = ticket->generation != s->generation || s->cancel || s->quit;
    if (!abort) s->rows = rows;
    pthread_mutex_unlock(&s->lock);
    return abort;
}

static void *work(void *data) {
    Studio *s = data;
    pthread_mutex_lock(&s->lock);
    for (;;) {
        while (!s->quit && s->state != QUEUED)
            pthread_cond_wait(&s->changed, &s->lock);
        if (s->quit) break;
        s->state = PAINTING;
        Ticket ticket = {s,s->generation};
        Flow p = s->params;
        pthread_mutex_unlock(&s->lock);

        uint8_t *image = malloc((size_t)p.width*p.height*4);
        double start = ms();
        bool ok = image && flow_paint(p,image,p.width*4,progress,&ticket);
        double elapsed = ms()-start;

        pthread_mutex_lock(&s->lock);
        if (s->generation == ticket.generation) {
            s->kernel_ms = elapsed;
            if (s->cancel || s->quit) s->state = CANCELLED;
            else if (!ok) s->state = ERROR;
            else {
                s->state = READY;
                s->rows = p.height;
                s->image = image;
                image = NULL;
            }
            pthread_cond_broadcast(&s->changed);
        }
        free(image);
    }
    pthread_mutex_unlock(&s->lock);
    return NULL;
}

static bool ppm(const char *path, Flow p, const uint8_t *image) {
    FILE *f = fopen(path,"wb");
    if (!f) return false;
    bool ok = fprintf(f,"P6\n%u %u\n255\n",p.width,p.height)>0;
    uint8_t row[8192*3];
    for (unsigned y=0; ok && y<p.height; ++y) {
        for (unsigned x=0; x<p.width; ++x, image+=4) memcpy(row+x*3,image,3);
        ok = fwrite(row,3,p.width,f) == p.width;
    }
    return fclose(f) == 0 && ok;
}

/* One controller thread sends commands. Only wait publishes a finished frame. */
static bool command(Studio *s, const char *op, Flow p, const char *path) {
    bool ok = true;
    pthread_mutex_lock(&s->lock);
    if (!strcmp(op,"render")) {
        ++s->generation;
        s->cancel = false;
        s->state = QUEUED;
        s->params = p;
        s->rows = 0;
        s->kernel_ms = 0;
        free(s->image);
        s->image = NULL;
        pthread_cond_broadcast(&s->changed);
    } else if (!strcmp(op,"cancel")) {
        if (s->state == QUEUED) s->state = CANCELLED;
        if (s->state == PAINTING) s->cancel = true;
    } else if (!strcmp(op,"wait")) {
        while (s->state == QUEUED || s->state == PAINTING)
            pthread_cond_wait(&s->changed, &s->lock);
        if (s->state == READY && !ppm(path,s->params,s->image)) {
            fprintf(stderr,"Cannot write %s\n",path);
            ok = false;
        }
    }
    if (s->state == ERROR) ok = false;
    printf("{\"job\":%u,\"state\":\"%s\",\"rows\":%u,\"kernel_ms\":%.6f,\"peak_bytes\":%zu}\n",
           s->generation,ok?states[s->state]:"error",s->rows,s->kernel_ms,peak());
    fflush(stdout);
    pthread_mutex_unlock(&s->lock);
    return ok;
}

static bool number(const char *v, double *out) {
    char *end;
    errno = 0;
    *out = strtod(v,&end);
    return end!=v && !*end && !errno && isfinite(*out);
}

static int usage(void) {
    fprintf(stderr,"field [--output field.ppm] [--width 960] [--height 540] [--length 16]\n"
                   "      [--phase 0] [--twist 1] [--seed 7028] [--serve]\n"
                   "serve reads: render <phase>, status, cancel, wait, quit\n");
    return 2;
}

int main(int argc, char *argv[]) {
    Flow p = {960,540,16,7028,0,1};
    bool serve = false;
    const char *path = "field.ppm";
    for (int i=1; i<argc; ++i) {
        const char *option = argv[i];
        if (!strcmp(option,"--serve")) { serve = true; continue; }
        if (++i>=argc) return usage();
        if (!strcmp(option,"--output")) { path = argv[i]; continue; }
        double v;
        if (!number(argv[i],&v)) return usage();
        if (!strcmp(option,"--phase") && fabs(v)<=1e6) p.phase = (float)v;
        else if (!strcmp(option,"--twist") && fabs(v)<=4) p.twist = (float)v;
        else if (v<0 || v>UINT32_MAX || floor(v)!=v) return usage();
        else if (!strcmp(option,"--seed")) p.seed = (uint32_t)v;
        else if (!strcmp(option,"--width")) p.width = (unsigned)v;
        else if (!strcmp(option,"--height")) p.height = (unsigned)v;
        else if (!strcmp(option,"--length")) p.length = (unsigned)v;
        else return usage();
    }
    if (!flow_valid(p)) return usage();

    Studio s = {.lock=PTHREAD_MUTEX_INITIALIZER,.changed=PTHREAD_COND_INITIALIZER};
    if (pthread_create(&s.worker,NULL,work,&s)) return 1;
    bool ok = true;
    if (!serve) {
        ok = command(&s,"render",p,path) && command(&s,"wait",p,path);
    } else {
        char line[160], op[20], value[80], extra;
        while (fgets(line,sizeof line,stdin)) {
            int n = sscanf(line,"%19s %79s %c",op,value,&extra);
            if (n==1 && !strcmp(op,"quit")) break;
            double phase;
            if (n==2 && !strcmp(op,"render") && number(value,&phase) && fabs(phase)<=1e6)
                p.phase = (float)phase;
            else if (n!=1 || (strcmp(op,"status") && strcmp(op,"wait") && strcmp(op,"cancel"))) {
                puts("{\"state\":\"invalid command\"}");
                fflush(stdout);
                continue;
            }
            if (!command(&s,op,p,path)) { ok=false; break; }
        }
    }
    pthread_mutex_lock(&s.lock);
    s.quit = true;
    pthread_cond_broadcast(&s.changed);
    pthread_mutex_unlock(&s.lock);
    pthread_join(s.worker,NULL);
    free(s.image);
    pthread_cond_destroy(&s.changed);
    pthread_mutex_destroy(&s.lock);
    return ok?0:1;
}
