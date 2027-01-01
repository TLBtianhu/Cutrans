// Standalone native exercise of the same implementation, without Cutrans.
// A small CT adapter records resource transfers. Run via metal_chain.py.
#include <assert.h>
#include <stdatomic.h>
#include <stdio.h>
#include <mach/mach.h>
#include <time.h>
#import "Metal.h"
#include "../../../examples/metal/sunset/platform/apple.m"
#include "../../../examples/metal/duotone/platform/apple.m"
#include "../../../examples/metal/monitor/platform/apple.m"

// The adapter has one submission thread. Each cached object and the
// temporary fallback use separate owners. Reject duplicate frees or tickets
// returned to another owner. Poison new storage to test initialization.
// The completion handler may run on a Metal thread long after the owner
// returns its ticket. Count backing objects independently of aliases.
typedef struct {
    CTStorage hold;
    atomic_int refs;
} Ticket;
static atomic_int liveTickets, liveHolds;
static int rejectHold;
static BOOL rejectPublish;

static void dropRef(Ticket *ticket) {
    int count = atomic_fetch_sub(&ticket->refs, 1);
    assert(count > 0);
    if (count == 1) {
        --liveTickets;
        free(ticket);
    }
}

static void dropHold(const void *ref) {
    --liveHolds;
    dropRef((Ticket *)ref);
}

typedef struct {
    void *block;
    Ticket *tickets[2];
    int attempts, refuseAt, allocations, returns;
} Meter;

static BOOL empty(Meter *m) {
    return !m->block && !m->tickets[0] && !m->tickets[1] && m->allocations == m->returns;
}

static void *allocate(void *ctx, size_t bytes, size_t alignment) {
    Meter *m = ctx;
    assert(empty(m) && bytes == sizeof(AtelierState) && alignment == _Alignof(AtelierState));
    if (++m->attempts == m->refuseAt) return NULL;
    ++m->allocations;
    m->block = malloc(bytes);
    return memset(m->block, 0xcd, bytes);
}

static void *account(void *ctx, size_t bytes, uint32_t kind) {
    Meter *m = ctx;
    assert(m->block && kind == CT_EXTERNAL_UNKNOWN && !bytes);
    if (++m->attempts == m->refuseAt) return NULL;
    int i = m->tickets[0] ? 1 : 0;
    assert(!m->tickets[i]);
    Ticket *ticket = m->tickets[i] = malloc(sizeof(Ticket));
    ticket->hold = (CTStorage){ticket, dropHold};
    atomic_init(&ticket->refs, 1);
    ++liveTickets;
    return ticket;
}

static CTStorage *hold(void *ctx, void *token) {
    Meter *m = ctx;
    Ticket *ticket = token;
    assert(ticket && (ticket == m->tickets[0] || ticket == m->tickets[1]));
    if (rejectHold && --rejectHold == 0) return NULL;
    ++ticket->refs;
    ++liveHolds;
    return &ticket->hold;
}

static void giveBack(void *ctx, void *token) {
    Meter *m = ctx;
    assert(token && m->block);
    if (token == m->block) {
        assert(!m->tickets[0] && !m->tickets[1]);
        free(m->block);
        m->block = NULL;
        ++m->returns;
    } else {
        int i = token == m->tickets[0] ? 0 : 1;
        assert(token == m->tickets[i]);
        m->tickets[i] = NULL;
        dropRef(token);
    }
}

static CTMemory allocator(Meter *m) {
    return (CTMemory){.context=m, .alloc=allocate, .external=account, .free=giveBack, .retain=hold};
}

typedef struct {
    NSData *key;
    Meter meter;
    CTMemory memory;
    void *object;
    CTDropInstance drop;
    BOOL borrowed;
} Slot;
static Slot slots[3];
static int made, reused, destroyed, denied;
static BOOL decline, cancelRequested;
static int cancellations;

static int cancelled(CT *c) {
    if (cancelRequested) ++cancellations;
    return cancelRequested;
}

static void *acquire(CT *c, const char *provider, const char *kind, const void *key,
                     size_t length, uint32_t mode, size_t hint, void *arg,
                     CTCreateInstance create, CTDropInstance drop, CTShrinkInstance shrink, void **object, uint32_t *status) {
    assert(!shrink);
    assert(!provider && !strcmp(kind, "atelier.metal/1") && mode == CT_SHARED);
    assert(length >= sizeof(uint64_t) && length <= 4096 && hint == 0);
    if (status) *status = decline ? CT_INSTANCE_BUDGET : CT_INSTANCE_OK;
    if (decline) { ++denied; return NULL; }
    NSData *data = [NSData dataWithBytes:key length:length];
    for (int i = 0; i < 3; ++i) {
        Slot *slot = &slots[i];
        if (!slot->object) {
            slot->key = data;
            slot->drop = drop;
            slot->memory = allocator(&slot->meter);
            slot->object = create(arg, &slot->memory);
            assert(slot->object && slot->object == slot->meter.block);
            assert(slot->meter.tickets[0] && !!slot->meter.tickets[1] == (length > sizeof(uint64_t)));
            ++made;
        } else if ([slot->key isEqualToData:data]) {
            ++reused;
        } else {
            continue;
        }
        assert(!slot->borrowed);
        slot->borrowed = YES;
        *object = slot->object;
        return slot;
    }
    abort();
}

static void release(CT *c, void *token) {
    Slot *slot = token;
    assert(slot->borrowed);
    slot->borrowed = NO;
}

static void trim(void) {
    for (int i = 0; i < 3; ++i) {
        Slot *slot = &slots[i];
        if (!slot->object) continue;
        assert(!slot->borrowed);
        slot->drop(slot->object, &slot->memory);
        slot->object = NULL;
        slot->key = nil;
        ++destroyed;
        assert(empty(&slot->meter));
    }
}

// Sample outside timing loops. None of these process-wide counters is the
// exact allocation size of an individual queue or pipeline.
static NSDictionary *usage(id<MTLDevice> device) {
    task_vm_info_data_t vm;
    mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
    assert(task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&vm, &count) == KERN_SUCCESS);
    return @{@"rssBytes":@(vm.resident_size), @"footprintBytes":@(vm.phys_footprint),
             @"metalAllocatedBytes":@(device.currentAllocatedSize)};
}

typedef struct {
    void *token;
    void (*drop)(void *), (*ready)(void *);
    size_t bytes;
    int signals;
} Item;
static Item items[16];
static int used, acquired, waited, dropped, refusals;
static uint8_t *pixels;
static const int width = 337, height = 193, sun = 63, strength = 75;
static CTV origin;
static const void *get(CTV node, const char *key) {
    if (!strcmp(key,"width")) return &width;
    if (!strcmp(key,"height")) return &height;
    abort();
}
static double number(CTV value) { return *(const int *)value; }
static CTV fail(CT *c, const char *message) {
    fprintf(stderr, "Metal (intentional rejection): %s\n", message);
    refusals++;
    return NULL;
}
static CTV resource(CT *c,const char *type,void *p,size_t bytes,void(*drop)(void *),void(*ready)(void *)) {
    assert(used<16 && !strcmp(type,CT_METAL_TEXTURE) && p && ready && drop && bytes>0);
    id<MTLTexture> texture = ((__bridge NSArray *)p)[0];
    assert(bytes == texture.allocatedSize);
    if (rejectPublish) return NULL;
    Item *r=&items[used++];
    *r=(Item){p,drop,ready,bytes,0};
    return r;
}
static void *device_handle(CT *c, CTV v, const char *type) {
    assert(!strcmp(type,CT_METAL_TEXTURE));
    ++acquired;
    return ((Item *)v)->token;
}
static void *handle(CT *c, CTV v, const char *type) {
    assert(!strcmp(type,CT_METAL_TEXTURE));
    Item *item=(Item *)v;
    if (!item->signals++) {
        item->ready(item->token);
        ++waited;
    }
    return item->token;
}
static CTV buffer(CT *c,size_t n,void **dest) {
    assert(!pixels && n==width*height*4);
    *dest=pixels=calloc(1,n);
    return pixels;
}
static void dispose(int index) {
    Item *r=&items[index];
    assert(r->token);
    r->drop(r->token);
    r->token=NULL;
    ++dropped;
}
// Exercise two partial-retain failures, publication rejection before and
// after commit, and a real GPU queue held back until the owner is gone.
static NSDictionary *lifetime(CT *c, id<MTLDevice> device) {
    Meter meter = {0};
    CTMemory owner = allocator(&meter);
    AtelierBuild build = {device, sky, nil};
    AtelierState *state = createDevice(&build, &owner);
    assert(state && liveTickets==2 && !liveHolds);
    AtelierDevice kit = {.state=state, .queue=(__bridge id<MTLCommandQueue>)state->queue};
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Uint
                                                       width:8 height:8 mipmapped:NO];
    desc.usage = MTLTextureUsageShaderWrite;
    id<MTLTexture> output = [device newTextureWithDescriptor:desc];
    for (int n=1; n<=4; ++n) @autoreleasepool {
        rejectHold = n <= 2 ? n : 0;
        rejectPublish = n == 4;
        CTMetalPass pass=CTMetalBegin(kit.queue);
        assert(!publishPass(c,&kit,&pass,n == 3 ? nil : output));
        assert(pass.commands.status == (n == 4 ? MTLCommandBufferStatusCompleted : MTLCommandBufferStatusNotEnqueued));
        assert(liveTickets==2 && !liveHolds && !used);
    }
    assert(refusals==3);
    rejectPublish=NO;
    CTMetalPass cancelledPass = CTMetalBegin(kit.queue);
    cancelRequested=YES;
    assert(!publishPass(c,&kit,&cancelledPass,output));
    cancelRequested=NO;
    assert(!liveHolds && !used && cancelledPass.commands.status==MTLCommandBufferStatusNotEnqueued);
    refusals=0;
    id<MTLSharedEvent> gate = [device newSharedEvent];
    CTMetalPass pass = CTMetalBegin(kit.queue);
    [pass.commands encodeWaitForEvent:gate value:1];
    id<MTLComputeCommandEncoder> encoder = [pass.commands computeCommandEncoder];
    [encoder setComputePipelineState:(__bridge id<MTLComputePipelineState>)state->pipeline];
    [encoder setTexture:output atIndex:0];
    [encoder setBytes:&sun length:sizeof(sun) atIndex:0];
    [encoder dispatchThreads:MTLSizeMake(8,8,1) threadsPerThreadgroup:MTLSizeMake(8,8,1)];
    [encoder endEncoding];
    assert(publishPass(c,&kit,&pass,output));
    kit.queue = nil;
    dropDevice(state, &owner);
    assert(empty(&meter) && used==1 && liveTickets==2 && liveHolds==2);
    int during=liveTickets;
    gate.signaledValue=1;
    dispose(0);
    assert(!liveTickets && !liveHolds && dropped==1 && pass.commands.status==MTLCommandBufferStatusCompleted);
    used=dropped=0;
    return @{@"heldAfterOwnerDrop":@(during), @"afterCompletion":@(liveTickets),
             @"holdFailures":@2, @"beforeCommitFailure":@1, @"afterCommitFailure":@1};
}

int main(int argc, char **argv) {
    @autoreleasepool {
        Meter scratch = {0};
        CTMemory memory = allocator(&scratch);
        CT c={.memory=&memory,.abi=CT_ABI_VERSION,.get=get,.number=number,.acquireInstance=acquire,.releaseInstance=release,
              .fail=fail,.resource=resource,.cancelled=cancelled,
              .deviceHandle=device_handle,.handle=handle,.buffer=buffer};
        id<MTLDevice> device=MTLCreateSystemDefaultDevice();
        // Reject the backing allocation, then each external ticket. Even a
        // half-constructed instance must leave the caller's ledger balanced.
        for (int n = 1; n <= 3; ++n) {
            Meter meter = {.refuseAt=n};
            CTMemory owner = allocator(&meter);
            AtelierBuild build = {device, sky, nil};
            assert(!createDevice(&build, &owner) && !build.failure && empty(&meter));
        }
        NSDictionary *start=usage(device);
        NSDictionary *inFlight=lifetime(&c,device);
        origin=atelierSky(&c,sun);
        assert(origin && used==1);
        // The producer has a different queue. The consumers share a pipeline
        // and a queue, but require separate commands, events and textures.
        CTV first=atelierTone(&c,origin,strength), second=atelierTone(&c,origin,strength);
        assert(first && second && used==3 && acquired==2 && waited==0);
        NSArray *a = (__bridge NSArray *)items[1].token;
        NSArray *b = (__bridge NSArray *)items[2].token;
        assert(a[0] != b[0] && a[1] != b[1]);
        id<MTLCommandBuffer> left = [a[2] lastObject], right = [b[2] lastObject];
        assert(left != right && left.commandQueue == right.commandQueue);
        // Cancellation during a refusal must skip private fallback. After
        // a successful borrow, cancellation must return the lease on exit.
        cancelRequested = YES;
        decline = YES;
        assert(!atelierTone(&c,origin,strength) && denied==1);
        decline = NO;
        assert(!atelierTone(&c,origin,strength) && cancellations==3);
        cancelRequested = NO;
        assert(used == 3 && acquired == 2 && !refusals && !scratch.attempts);
        // A result must remain readable after the runtime drops both setup
        // objects. The command buffers own their inputs and outputs.
        trim();
        assert(made == 2 && reused == 2 && destroyed == 2);
        CTMetalPass wrong=CTMetalBegin([device newCommandQueue]);
        assert(!CTMetalInput(&c,origin,&wrong,MTLPixelFormatRGBA16Float) && refusals==1);
        // Release the producer and one unused consumer before reading the other.
        // The remaining pass holds its command ancestry and GPU resources.
        dispose(0);
        dispose(1);
        assert(atelierMonitor(&c,second) && pixels && waited==1 && used==4);
        assert(CTMetalFinish(&c,&items[3],MTLPixelFormatRGBA8Uint) && waited==1);
        NSArray *payload=(__bridge NSArray *)items[3].token;
        NSArray *chain=payload[2];
        assert(chain.count==3);
        NSMutableArray *times=[NSMutableArray array];
        NSMutableSet *queues=[NSMutableSet set];
        for (id<MTLCommandBuffer> cmd in chain) {
            assert(cmd.status==MTLCommandBufferStatusCompleted);
            [queues addObject:cmd.commandQueue];
            [times addObject:@((cmd.GPUEndTime-cmd.GPUStartTime)*1e6)];
        }
        assert(queues.count==chain.count);
        dispose(2);
        dispose(3);
        assert(used==dropped && argc==3);
        assert([[NSData dataWithBytes:pixels length:width*height*4] writeToFile:@(argv[1]) atomically:NO]);
        size_t textureBytes=0;
        for (int i=0; i<used; ++i) textureBytes += items[i].bytes;
        uint8_t *baseline=pixels;
        int repetitions=atoi(argv[2]), verified=dropped;
        NSMutableArray *durations=[NSMutableArray array], *fallback=[NSMutableArray array];
        for (int i=0; i<2*(repetitions+1); ++i) @autoreleasepool {
            decline = i % 2;
            used=waited=dropped=acquired=0;
            pixels=NULL;
            uint64_t begin=clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
            origin=atelierSky(&c,sun);
            CTV filtered=atelierTone(&c,origin,strength);
            assert(origin && filtered && atelierMonitor(&c,filtered) && pixels);
            uint64_t end=clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
            dispose(2);
            dispose(1);
            dispose(0);
            assert(used==3 && used==dropped && waited==1 && acquired==2);
            assert(empty(&scratch));
            assert(!memcmp(pixels,baseline,width*height*4));
            if (i >= 2) [(decline ? fallback : durations) addObject:@((end-begin)/1e6)];
            free(pixels);
        }
        int unknown=0;
        for (int i=0; i<3; ++i) {
            Meter *meter=&slots[i].meter;
            assert(meter->block);
            unknown += !!meter->tickets[0] + !!meter->tickets[1];
        }
        assert(unknown==5 && scratch.allocations==3*(repetitions+1));
        NSDictionary *idle=usage(device);
        trim();
        assert(!liveTickets && !liveHolds);
        NSDictionary *after=usage(device);
        assert(made == 5 && destroyed == made && denied == 1 + 3*(repetitions+1));
        assert(reused == 3 + 3*repetitions);
        free(baseline);
        NSDictionary *result=@{@"nativeElapsedMs":durations,@"privateElapsedMs":fallback,
            @"memory":@{@"start":start,@"idle":idle,@"trimmed":after},
            @"instances":@{@"creates":@(made),@"hits":@(reused),@"drops":@(destroyed),@"refused":@(denied),
                           @"privateFallbacks":@(scratch.allocations),@"cancelledBeforeSubmit":@(cancellations),
                           @"idleManagedBytes":@(3*sizeof(AtelierState)), @"idleUnknownCount":@(unknown),
                           @"refusalPoints":@3},
            @"submissionLifetime":inFlight, @"publishedTextureBytes":@(textureBytes),
            @"device":device.name,@"queueCount":@(queues.count),@"gpuElapsedUs":times,
            @"presentWaitCount":@(waited),@"released":@(verified),@"wrongFormatRejected":@(refusals),
            @"sharedSourceConsumers":@2,@"producerWaitCount":@(items[0].signals)};
        puts([[[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:result options:0 error:nil]
                          encoding:NSUTF8StringEncoding] UTF8String]);
    }
}
