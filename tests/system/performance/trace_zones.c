// Isolate interactions between ordinary allocations and macOS purgeable blocks.
// No host, media decoder, graphics framework, GPU command or Zig runtime here.
// Run as separate processes. The malloc implementation is platform-specific.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <mach/mach.h>
#include <sys/mman.h>
#include <malloc/malloc.h>

static double footprint(void) {
    task_vm_info_data_t info;
    mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
    if(task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&info, &count) != KERN_SUCCESS)
        abort();
    return info.phys_footprint / 1048576.;
}

static double resident(void) {
    mach_task_basic_info_data_t info;
    mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
    if(task_info(mach_task_self(), MACH_TASK_BASIC_INFO, (task_info_t)&info, &count) != KERN_SUCCESS)
        abort();
    return info.resident_size / 1048576.;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    size_t frame = 3840 * 2160 * 4;
    // The extra bytes in the real requests come from the full stack logs
    // (ALLOC lines, not VM_ALLOC or the amount of pixels actually written).
    const size_t image = 33208376;
    const size_t large = 49772836;
    int mode = atoi(argv[1]);
    const int use_large = mode == 1 || mode == 3;
    const int use_arena = mode != 0;
    const int mapped = mode == 4;
    // 0: only image storage. 1: image plus 1.5x malloc. 2: plus exact malloc.
    // 3: only 1.5x malloc. 4: image plus exact mmap.
    if (mode < 0 || mode > 4) return 2;
    const int use_purge = mode != 3;
    size_t capacity = use_large ? large : frame;
    int slots = capacity > frame ? 2 : 3;
    void *live[3]={0};
    void *images[32]={0};
    malloc_zone_t *zone = malloc_default_purgeable_zone();
    double initial = resident(), initial_fp = footprint();
    uintptr_t released = 0;
    fprintf(stdout, "iteration,extra_rss_mib,requested,actual,prior_freed_address,selected_address,same_address,extra_rss_post_mib,extra_footprint_mib\n");
    for(int i=0;i<40;++i) {
        void *q = NULL;
        size_t actual = 0;
        int reused = 0;
        if (use_purge) {
            q = malloc_zone_calloc(zone, 1, image);
            if (!q) return 3;
            actual = malloc_size(q);
            memset(q, 0x7f, frame);
            uintptr_t pos = (uintptr_t)q;
            reused = released && pos == released;
            malloc_make_purgeable(q);
            if(images[i%32]) malloc_zone_free(zone, images[i%32]);
            images[i%32] = q;
        }
        double pre = resident()-initial;
        uintptr_t prev = released;
        if (use_arena) {
            void *next = mapped ? mmap(NULL,capacity,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANON,-1,0) : malloc(capacity);
            if (!next || next == MAP_FAILED) return 4;
            memset(next, i, frame);
            released = (uintptr_t)live[i%slots];
            if (mapped) {if (released) munmap(live[i%slots],capacity);}
            else free(live[i%slots]);
            live[i%slots] = next;
        }
        fprintf(stdout, "%d,%.3f,%zu,%zu,%p,%p,%d,%.3f,%.3f\n",
                i+1, pre, use_purge ? image : 0, actual, (void*)prev, q, reused,
                resident()-initial, footprint()-initial_fp);
    }
    for(int i=0;i<32;i++) if(images[i]) malloc_zone_free(zone,images[i]);
    for(int i=0;i<slots;i++) {
        if(mapped) munmap(live[i],capacity);
        else free(live[i]);
    }
    return 0;
}
