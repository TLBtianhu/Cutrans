// White-box lifetime check of the Apple adapter only. The separate 4K
// fixture links the SDK-built archive and exercises the public entry points.
#include "apple.m"
#include <assert.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdio.h>
#include <sys/mman.h>
#include <unistd.h>

typedef struct {
    CTStorage storage;
    atomic_int holds, releases;
} Count;
static void released(const void *ptr) {
    Count *c=(Count *)ptr;
    assert(atomic_fetch_add(&c->releases,1)==0);
}
static CTStorage *hold(void *ctx, void *token) {
    Count *c=token;
    assert(atomic_fetch_add(&c->holds,1)==0);
    c->storage=(CTStorage){c,released};
    return &c->storage;
}

int main(int argc, const char *argv[]) {
    assert(argc==2);
    int fd=open(argv[1],O_RDONLY);
    assert(fd>=0);
    size_t size=lseek(fd,0,SEEK_END);
    assert(size>2u*1024*1024 && size<(size_t)INT_MAX);
    const uint8_t *mapped=mmap(NULL,size,PROT_READ,MAP_PRIVATE,fd,0);
    assert(mapped!=MAP_FAILED);
    const size_t step=1024*1024, n=(size+step-1)/step;
    CFDataRef *ranges=calloc(n,sizeof(*ranges));
    Count encoded={0}, framework={0};
    @autoreleasepool {
        CTMemory table={.retain=hold};
        bool failed=false;
        Issue issue={0};
        void *raw=dec_index(mapped,size,Movie,&table,&encoded,&framework,&failed,&issue);
        assert(raw && !failed);
        CT49DecodeIndex *index=(__bridge CT49DecodeIndex *)raw;
        const uint8_t *base=index.loader.bytes.bytes;
        assert(index.loader.bytes.length==size && base!=mapped);
        for (size_t i=0;i<n;++i) {
            size_t start=i*step;
            NSData *part=spanOf(index.loader.backing,base+start,MIN(size-start,step));
            assert(part.bytes==base+start);
            ranges[i]=(__bridge_retained CFDataRef)part;
        }
        dec_close(raw);
    }
    assert(!munmap((void *)mapped,size));
    // The input mapping and index are gone. Check every retained range
    // against an independent read, and drop the final one on another thread.
    uint8_t *reference=malloc(step);
    for (size_t i=n;i--;) {
        assert(encoded.holds==1 && encoded.releases==0);
        size_t length=MIN(size-i*step,step);
        assert((size_t)CFDataGetLength(ranges[i])==length);
        assert(pread(fd,reference,length,i*step)==(ssize_t)length);
        assert(!memcmp(reference,CFDataGetBytePtr(ranges[i]),length));
        if (i) CFRelease(ranges[i]);
    }
    free(reference);
    close(fd);
    dispatch_group_t group=dispatch_group_create();
    dispatch_group_async(group,dispatch_get_global_queue(QOS_CLASS_DEFAULT,0),^{
        CFRelease(ranges[0]);
    });
    assert(!dispatch_group_wait(group,dispatch_time(DISPATCH_TIME_NOW,5*NSEC_PER_SEC)));
    free(ranges);
    for (int i=0; i<500 && (!encoded.releases || !framework.releases); ++i) usleep(10000);
    assert(encoded.holds==1 && encoded.releases==1);
    assert(framework.holds==1 && framework.releases==1);
    printf("{\"bytes\":%zu,\"ranges\":%zu,\"inputReleases\":%d,\"frameworkReleases\":%d}\n",
           size,n,(int)encoded.releases,(int)framework.releases);
    return 0;
}

