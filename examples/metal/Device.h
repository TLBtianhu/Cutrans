#pragma once
#import "Metal.h"

// Each command buffer owns its encoded resources until the GPU finishes.
// Only the queue and immutable pipeline are shared between render calls.
typedef struct {
    id<MTLDevice> device;
    NSString *shader;
    NSString *failure;
} AtelierBuild;

typedef struct {
    CTMemory *memory;
    void *queue, *pipeline; // retained Metal objects
    void *queueTicket, *pipelineTicket;
} AtelierState;

static void dropDevice(void *object, CTMemory *memory) {
    AtelierState *state = object;
    @autoreleasepool {
        (void)(__bridge_transfer id<MTLComputePipelineState>)state->pipeline;
        (void)(__bridge_transfer id<MTLCommandQueue>)state->queue;
    }
    if (state->pipelineTicket) memory->free(memory->context, state->pipelineTicket);
    if (state->queueTicket) memory->free(memory->context, state->queueTicket);
    memory->free(memory->context, state);
}

static void *createDevice(void *arg, CTMemory *memory) {
    AtelierBuild *build = arg;
    AtelierState *state = memory->alloc(memory->context, sizeof(*state), _Alignof(AtelierState));
    if (!state) return NULL;
    *state = (AtelierState){.memory = memory};

    // Metal exposes no attributable storage size for a queue or a pipeline.
    // Reserve their individual tickets before creating either object.
    state->queueTicket = memory->external(memory->context, 0, CT_EXTERNAL_UNKNOWN);
    if (build->shader && state->queueTicket)
        state->pipelineTicket = memory->external(memory->context, 0, CT_EXTERNAL_UNKNOWN);
    if (!state->queueTicket || (build->shader && !state->pipelineTicket)) {
        dropDevice(state, memory);
        return NULL;
    }

    id<MTLDevice> device = build->device;
    id<MTLCommandQueue> queue = [device newCommandQueueWithMaxCommandBufferCount:16];
    if (!queue) {
        build->failure = @"No Metal queue";
        dropDevice(state, memory);
        return NULL;
    }
    state->queue = (__bridge_retained void *)queue;
    if (!build->shader) return state;

    NSError *error = nil;
    id<MTLLibrary> library = [device newLibraryWithSource:build->shader options:nil error:&error];
    id<MTLFunction> kernel = [library newFunctionWithName:@"paint"];
    id<MTLComputePipelineState> pipeline = kernel
        ? [device newComputePipelineStateWithFunction:kernel error:&error] : nil;
    if (!pipeline) {
        build->failure = error.localizedDescription ?: @"Metal pipeline creation failed";
        queue = nil;
        dropDevice(state, memory);
        return NULL;
    }
    state->pipeline = (__bridge_retained void *)pipeline;
    return state;
}

// Scoped to one synchronous entry, including all early returns.
typedef struct {
    CT *owner;
    void *lease;
    AtelierState *state;
    id<MTLCommandQueue> queue;
    id<MTLComputePipelineState> pipeline;
} AtelierDevice;

static void releaseDevice(AtelierDevice *kit) {
    kit->pipeline = nil;
    kit->queue = nil;
    if (kit->lease) kit->owner->releaseInstance(kit->owner, kit->lease);
    else if (kit->state) dropDevice(kit->state, kit->owner->memory);
}

static BOOL setup(CT *c, NSString *shader, AtelierDevice *kit) {
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    if (!device) {
        c->fail(c, "No Metal device");
        return NO;
    }

    // The provider digest separates code versions. Within one version, key
    // on the actual device and shader, never the frame dimensions or values.
    uint64_t registry = device.registryID;
    NSMutableData *key = [NSMutableData dataWithBytes:&registry length:sizeof(registry)];
    if (shader) [key appendData:[shader dataUsingEncoding:NSUTF8StringEncoding]];
    AtelierBuild build = {device, shader, nil};
    void *object = NULL;
    kit->owner = c;
    const BOOL cacheable = key.length <= 4096;
    uint32_t status = CT_INSTANCE_UNAVAILABLE;
    if (cacheable) {
        kit->lease = c->acquireInstance(c, NULL, "atelier.metal/1", key.bytes, key.length,
                                        CT_SHARED, 0, &build, createDevice, dropDevice, NULL, &object, &status);
    }
    // Never build a private replacement for a cancelled waiter. A refusal
    // for budget reasons may still use the allocator of this call.
    if (status == CT_INSTANCE_CANCELLED || c->cancelled(c)) return NO;
    if (!kit->lease && !build.failure && (!cacheable || status == CT_INSTANCE_BUDGET))
        object = createDevice(&build, c->memory);
    AtelierState *state = kit->state = object;
    if (!state) {
        c->fail(c, build.failure.UTF8String ?: "Metal setup failed");
        return NO;
    }
    if (!kit->lease && c->cancelled(c)) return NO;
    kit->queue = (__bridge id<MTLCommandQueue>)state->queue;
    kit->pipeline = (__bridge id<MTLComputePipelineState>)state->pipeline;
    if (kit->queue.device != device || (shader && kit->pipeline.device != device)) {
        c->fail(c, "Metal device changed");
        return NO;
    }
    return YES;
}

static void releaseSubmission(CTStorage *queue, CTStorage *pipeline) {
    if (pipeline) pipeline->release(pipeline->context);
    queue->release(queue->context);
}

// A shared instance (or a private fallback) can be dropped before the
// encoded work completes. Metal retains the objects. Keep their existing
// tickets live for that same work without extending an instance lease.
static CTV publishPass(CT *c, AtelierDevice *kit, CTMetalPass *pass, id<MTLTexture> output) {
    if (c->cancelled(c)) return NULL;
    AtelierState *state = kit->state;
    CTMemory *memory = state->memory;
    CTStorage *queue = memory->retain(memory->context, state->queueTicket);
    if (!queue) return c->fail(c, "Unable to retain Metal queue ticket");
    CTStorage *pipeline = NULL;
    if (state->pipelineTicket) {
        pipeline = memory->retain(memory->context, state->pipelineTicket);
        if (!pipeline) {
            releaseSubmission(queue, NULL);
            return c->fail(c, "Unable to retain Metal pipeline ticket");
        }
    }
    // Some drivers also invoke completion handlers when disposing of
    // an unsubmitted buffer. On that path we perform the release below.
    __block BOOL submitted = YES;
    [pass->commands addCompletedHandler:^(id<MTLCommandBuffer> completed) {
        if (submitted) releaseSubmission(queue, pipeline);
    }];
    CTV result = CTMetalPublish(c, pass, output);
    // If validation or event creation failed, the buffer was never sent.
    // Rejection of an already committed resource drains its handlers instead.
    if (!result && pass->commands.status == MTLCommandBufferStatusNotEnqueued) {
        submitted = NO;
        releaseSubmission(queue, pipeline);
    }
    return result;
}
