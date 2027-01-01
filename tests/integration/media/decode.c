// The same isolated media reader is linked twice, each time with its own public
// SDK. The ABI selector exists only in this benchmark, never in a plugin.
#define main old_video_fixture
#include "fixture.c"
#undef main
#include <unistd.h>

extern CTV ct_decode_audio(CT *, CTV);
static _Thread_local double rate, frames, offset, channels, latency;
static _Thread_local int audio;
static _Thread_local size_t resource_bytes;
static _Thread_local int releases;
static int object_value;

static CTV lookup(CTV v, const char *key) {
    if (v == &values && !strcmp(key,"offset")) return &offset;
    if (v == &request && !strcmp(key,"rate")) return &rate;
    if (v == &request && !strcmp(key,"frames")) return &frames;
    return get(v, key);
}
static CTV object(CT *c) { return &object_value; }
static CTV numeric(CT *c, double d) {
    // Resource initialization writes the asset id first.
    if (!source) return num(c, d);
    if (d) { channels = d; return &channels; }
    latency = d;
    return &latency;
}
static int type(CTV item) {
    if (item == &decoded) return CT_BYTES;
    if (item == &object_value) return CT_OBJECT;
    return kind(item);
}
static void update(CT *c, CTV v, const char *key, CTV item) {
    if (v == &object_value) {
        if (!strcmp(key,"channels")) assert(item == &channels);
        else if (!strcmp(key,"latency")) assert(item == &latency);
        else assert(!strcmp(key,"pcm") && item == &decoded);
    } else put(c,v,key,item);
}
static CTV save_resource(CT *c, const char *type, void *p, size_t cost,
                         void (*release)(void *), void (*wait)(void *)) {
    resource_bytes=cost;
    return resource(c,type,p,cost,release,wait);
}
static void clear_resource(void) {
    if (!source) return;
    dispose(source);
    source=NULL;
    releases++;
    resource_bytes=0;
}
static int progress(CT *c, double amount, const char *message) { return 1; }
static void report_memory(void) {
    task_vm_info_data_t vm;
    mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
    kern_return_t result = task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &count);
    assert(result == KERN_SUCCESS);
    printf(" %llu %llu %zu %d\n", vm.resident_size, vm.phys_footprint, resource_bytes, releases);
}
int main(int argc, char **argv) {
    if (argc==3 && !strcmp(argv[2],"dual")) return old_video_fixture(argc,argv);
    assert(argc==3);
    audio=!strcmp(argv[2],"audio");
    int grade_frame=!strcmp(argv[2],"grade");
    FILE *f=fopen(argv[1],"rb");
    assert(f);
    fseek(f,0,SEEK_END);
    file.n=ftell(f);
    rewind(f);
    file.p=malloc(file.n);
    size_t got=fread(file.p,1,file.n,f);
    assert(got==file.n);
    fclose(f);
    CT c=fixture();
    c.get=lookup;
    c.kind=type;
    c.object=object;
    c.num=numeric;
    c.put=update;
    c.resource=save_resource;
    c.progress=progress;
    int hint,reset;
    unsigned pause_us;
    printf("asset");
    report_memory();
    while (scanf("%d%d%u%lf%lf%lf%lf%lf%lf%lf%lf",&hint,&reset,&pause_us,
                 &t,&w,&h,&x,&y,&tw,&th,&offset)==11) {
        if (reset) clear_resource();
#ifdef TEST_HINTS
        c.accessHint=hint==0 ? CT_ACCESS_SINGLE : hint==1 ? CT_ACCESS_SEQUENCE : CT_ACCESS_PREDICTED;
#endif
        rate=w;
        frames=h;
        uint64_t before=cpu_us();
        uint64_t a=clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        CTV frame=audio ? ct_decode_audio(&c,&values) : ct_decode_video(&c,&values);
        uint64_t b=clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        CTV result=grade_frame && !tw ? ct_grade(&c,&grade) : NULL;
        uint64_t d=clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        uint64_t after=cpu_us();
        if (audio) {
            assert(frame==&object_value && channels>0 && latency==0);
            assert(decoded.n==(size_t)(4*channels*frames));
        } else {
            assert(frame==&decoded && (!grade_frame || tw || result==&filtered));
            assert(decoded.n==(size_t)(4*(tw ? tw*th : w*h)));
        }
        printf("%llu %llu",b-a,d-b);
        digest(&decoded);
        digest(&filtered);
        printf(" %llu",after-before);
        if (pause_us) usleep(pause_us);
        report_memory();
    }
    assert(feof(stdin));
    clear_resource();
    usleep(150000);
    printf("dispose");
    report_memory();
    free(file.p);
    return 0;
}
