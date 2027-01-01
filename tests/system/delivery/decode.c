// CT fixture for measuring two unmodified plug-ins in isolation.
// No scheduler, frame cache, UI or transport. Both outputs use fresh pages.
#include "Cutrans.h"
#include <CommonCrypto/CommonDigest.h>
#include <assert.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

extern CTV ct_decode_video(CT *, CTV);
extern CTV ct_grade(CT *, CTV);

typedef struct { void *p; size_t n; } Bytes;
static Bytes file;
static _Thread_local Bytes decoded, filtered;
static int request, state, values, grade, area;
static double one = 1, zero;
static _Thread_local double asset_id, t, w, h, x, y, tw, th;
static _Thread_local void *source;
static _Thread_local void (*dispose)(void *);

static int kind(CTV v) { return !v ? CT_NONE : v == &area ? CT_OBJECT : CT_NUMBER; }
static double number(CTV v) { assert(v); return *(const double *)v; }
static CTV get(CTV v, const char *k) {
    if (!v) return NULL;
    if (v == &request) {
        if (!strcmp(k, "t")) return &t;
        if (!strcmp(k, "width")) return &w;
        if (!strcmp(k, "height")) return &h;
        if (!strcmp(k, "region")) return tw ? &area : NULL;
    } else if (v == &area) {
        if (!strcmp(k, "x")) return &x;
        if (!strcmp(k, "y")) return &y;
        if (!strcmp(k, "width")) return &tw;
        if (!strcmp(k, "height")) return &th;
    } else if (v == &state) {
        if (!strcmp(k, "source")) return source;
        if (!strcmp(k, "id")) return &asset_id;
    } else if (v == &values) {
        if (!strcmp(k, "asset")) return &one;
        if (!strcmp(k, "offset")) return &zero;
    } else if (v == &grade && (!strcmp(k, "source") || !strcmp(k, "amount"))) return &one;
    fprintf(stderr, "Unexpected key %s\n", k);
    abort();
}
static CTV num(CT *c, double d) { asset_id = d; return &asset_id; }
static void put(CT *c, CTV dest, const char *key, CTV item) {
    assert(dest == &state && get(dest, key) == item);
}
static CTV resource(CT *c, const char *type, void *p, size_t cost,
                    void (*release)(void *), void (*wait)(void *)) {
    assert(!wait && !source && release);
    dispose = release;
    return source = p;
}
static void *handle(CT *c, CTV v, const char *type) { assert(v == source); return source; }
static CTV asset(CT *c, uint64_t id) { assert(id == 1); return &file; }
static CTV read_frame(CT *c, uint64_t id, CTV r) {
    assert(id == 1 && !r && decoded.p);
    return &decoded;
}
static const void *data(CTV v, size_t *n) {
    const Bytes *b = v;
    if (n) *n = b->n;
    return b->p;
}
static CTV buffer(CT *c, size_t n, void **out) {
    Bytes *b = decoded.p ? &filtered : &decoded;
    assert(!b->p);
    *out = b->p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(*out != MAP_FAILED);
    b->n = n;
    return b;
}
static CTV fail(CT *c, const char *msg) { fprintf(stderr, "%s\n", msg); abort(); }
static uint64_t cpu_us(void) {
    struct rusage r;
    int err = getrusage(RUSAGE_SELF, &r);
    assert(!err);
    return (r.ru_utime.tv_sec + r.ru_stime.tv_sec)*1000000ull + r.ru_utime.tv_usec + r.ru_stime.tv_usec;
}
static void digest(Bytes *b) {
    if (!b->p) { printf(" -"); return; }
    unsigned char sha[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(b->p, (CC_LONG)b->n, sha);
    printf(" ");
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) printf("%02x", sha[i]);
    munmap(b->p, b->n);
    b->p = NULL;
}

// Track original and retained references separately. A buffer may outlive
// either a call or the shared index, including on an AVFoundation thread.
typedef struct {
    CTStorage storage;
    void *owner;
    size_t size;
    _Atomic unsigned refs;
} Block;
static _Atomic size_t live, unknown, allocated, disposed;
static int pool, local, deny;
static void release_storage(const void *ctx) {
    Block *block=(Block *)ctx;
    assert(block->refs);
    if (--block->refs) return;
    if (block->size) live-=block->size;
    else --unknown;
    free(block);
    ++disposed;
}
static void *new_block(void *ctx, size_t bytes, size_t payload) {
    Block *b=calloc(1,sizeof(Block)+payload);
    assert(b);
    b->owner=ctx;
    b->refs=1;
    b->size=bytes;
    b->storage=(CTStorage){b,release_storage};
    if (bytes) live+=bytes;
    else ++unknown;
    ++allocated;
    return b+1;
}
static void *allocate(void *ctx, size_t bytes, size_t alignment) {
    assert(bytes && alignment && alignment<=_Alignof(Block));
    if (ctx==&pool && deny==5) return NULL;
    return new_block(ctx,bytes,bytes);
}
static void *external(void *ctx, size_t bytes, uint32_t kind) {
    assert((kind==CT_EXTERNAL_UNKNOWN && !bytes) || (kind==CT_EXTERNAL_KNOWN && bytes==file.n));
    if (ctx==&pool && ((deny==1 && bytes) || (deny==2 && !bytes))) return NULL;
    // A ticket accounts for the native buffer without allocating its payload again.
    return new_block(ctx,bytes,0);
}
static void deallocate(void *ctx, void *token) {
    Block *b=(Block *)token-1;
    assert(b->owner==ctx);
    release_storage(b);
}
static CTStorage *hold(void *ctx, void *token) {
    Block *b=(Block *)token-1;
    assert(b->owner==ctx && b->refs==1);
    if (ctx==&pool && ((deny==3 && b->size) || (deny==4 && !b->size))) return NULL;
    ++b->refs;
    return &b->storage;
}
static CTMemory pooled={&pool,allocate,deallocate,external,hold,NULL};
static CTMemory scratch={&local,allocate,deallocate,external,hold,NULL};
static void check_released(void) {
    for (int i=0; disposed!=allocated && i<300; ++i) usleep(10000);
    assert(!live && !unknown && allocated==disposed);
}

// One immutable input file per process. Time the private fallback in a
// single lane. In the two-lane check, destroy the shared index as soon as
// both private readers have taken ownership, before the second lane draws.
static char file_digest[2 * CC_SHA256_DIGEST_LENGTH + 1];
static void hash_input(void) {
    unsigned char sha[CC_SHA256_DIGEST_LENGTH];
    assert(file.n <= UINT32_MAX);
    CC_SHA256(file.p, (CC_LONG)file.n, sha);
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; ++i) sprintf(file_digest + 2*i, "%02x", sha[i]);
}
static const char *asset_digest(CT *c, uint64_t id) {
    assert(id == 1);
    return file_digest;
}
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static void *shared_index;
static CTDropInstance drop_index;
static int dual, leases[2], acquired, released;
static int cancel_test, cancelled;
static int is_cancelled(CT *c) { return cancelled; }

static void *borrow_index(CT *c, const char *provider, const char *kind, const void *key,
                     size_t n, uint32_t mode, size_t hint, void *arg,
                     CTCreateInstance create, CTDropInstance destroy, CTShrinkInstance shrink, void **object, uint32_t *status) {
    assert(!shrink);
    assert(!provider && !strcmp(kind, "media-index/1"));
    assert(n == 64 && !memcmp(key, file_digest, n) && mode == CT_SHARED);
    assert(!hint && arg && create && destroy && object);
    assert(!cancelled);
    if (cancel_test) cancelled = 1;
    if (status) *status = cancelled ? CT_INSTANCE_CANCELLED : CT_INSTANCE_BUDGET;
    if (deny) {
        assert(!create(arg,&pooled));
        assert(!live && !unknown && allocated==disposed);
        return NULL;
    }
    if (!dual) return NULL;
    pthread_mutex_lock(&lock);
    assert(acquired < 2);
    if (!acquired) {
        shared_index = create(arg,&pooled);
        assert(live==file.n+40 && unknown==1);
        fprintf(stderr,"beforeTrim %zu %zu\n",(size_t)live,(size_t)unknown);
        drop_index = destroy;
    }
    assert(shared_index && drop_index == destroy);
    if (status) *status = CT_INSTANCE_OK;
    *object = shared_index;
    int *token = &leases[acquired++];
    *token = 1;
    pthread_mutex_unlock(&lock);
    return token;
}
static void return_index(CT *c, void *token) {
    pthread_mutex_lock(&lock);
    assert((token == &leases[0] || token == &leases[1]) && *(int *)token);
    *(int *)token = 0;
    void *retire = ++released == (cancel_test ? 1 : 2) ? shared_index : NULL;
    if (retire) shared_index = NULL;
    pthread_mutex_unlock(&lock);
    if (retire) {
        drop_index(retire,&pooled);
        if (!cancel_test) {
            assert(live==file.n && unknown==1);
            fprintf(stderr,"afterTrim %zu %zu\n",(size_t)live,(size_t)unknown);
        }
    }
}

static CT fixture(void) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    if (pthread_once(&once, hash_input) != 0) abort();
    return (CT){.abi = CT_ABI_VERSION, .state = &state, .request = &request,
                .kind = kind, .get = get, .number = number, .num = num, .put = put,
                .resource = resource, .handle = handle, .asset = asset, .data = data,
                .assetDigest = asset_digest, .acquireInstance = borrow_index, .releaseInstance = return_index,
                .cancelled = is_cancelled, .memory = &scratch,
                .buffer = buffer, .read = read_frame, .fail = fail};
}

// Two independent decode states. Lock stdout after drawing, never around it.
static void *lane(void *id) {
    CT c = fixture();
    w = 3840;
    h = 2160;
    for (int i=0; i<12; ++i) {
        t = i/30.0;
        CTV frame = ct_decode_video(&c, &values);
        assert(frame == &decoded && decoded.n == 4*3840*2160);
        flockfile(stdout);
        printf("%s %d", (char *)id, i);
        digest(&decoded);
        printf("\n");
        funlockfile(stdout);
    }
    if (source) dispose(source);
    return NULL;
}

int main(int argc, char **argv) {
    assert(argc == 2 || argc == 3);
    FILE *f = fopen(argv[1], "rb");
    assert(f);
    fseek(f, 0, SEEK_END);
    file.n = ftell(f);
    rewind(f);
    file.p = malloc(file.n);
    size_t got = fread(file.p, 1, file.n, f);
    assert(got == file.n);
    fclose(f);
    if (argc == 3) {
        if (!strcmp(argv[2], "cancel")) {
            CT c = fixture();
            w = 64;
            h = 32;
            cancel_test = cancelled = 1;
            assert(!ct_decode_video(&c, &values)); // already cancelled
            for (dual = 0; dual <= 1; ++dual) {
                cancelled = 0; // cancelled during a denied or successful borrow
                assert(!ct_decode_video(&c, &values));
                assert(cancelled && !source && !decoded.p && !shared_index);
                assert(acquired == dual && released == dual);
            }
            check_released();
            free(file.p);
            return 0;
        }
        if (!strcmp(argv[2], "deny")) {
            CT c = fixture();
            w = 3840;
            h = 2160;
            // Refuse each ticket, each hold and the index allocation in turn.
            for (deny=1; deny<=5; ++deny) {
                assert(ct_decode_video(&c,&values)==&decoded && source && live==file.n && unknown==1);
                digest(&decoded);
                dispose(source);
                source=NULL;
                check_released();
            }
            free(file.p);
            return 0;
        }
        dual = 1;
        pthread_t worker;
        if (pthread_create(&worker, NULL, lane, "A") != 0) abort();
        lane("B");
        if (pthread_join(worker, NULL) != 0) abort();
        assert(acquired == 2 && released == 2 && !shared_index);
        check_released();
        fprintf(stderr,"afterClose %zu %zu\n",(size_t)live,(size_t)unknown);
        free(file.p);
        return 0;
    }
    CT c = fixture();
    while (scanf("%lf%lf%lf%lf%lf%lf%lf", &t, &w, &h, &x, &y, &tw, &th) == 7) {
        uint64_t before = cpu_us();
        uint64_t a = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        CTV frame = ct_decode_video(&c, &values);
        uint64_t b = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        CTV result = tw ? NULL : ct_grade(&c, &grade);
        uint64_t d = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        uint64_t after = cpu_us();
        assert(frame == &decoded && (tw || result == &filtered));
        assert(decoded.n == (size_t)(4 * (tw ? tw * th : w * h)));
        printf("%llu %llu", b - a, d - b);
        digest(&decoded);
        digest(&filtered);
        // Post-release memory between frames. Peak figures are external.
        task_vm_info_data_t vm;
        mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
        kern_return_t status = task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &count);
        assert(status == KERN_SUCCESS);
        printf(" %llu %llu %llu\n", after-before, vm.resident_size, vm.phys_footprint);
    }
    if (source) dispose(source);
    check_released();
    free(file.p);
    return 0;
}
