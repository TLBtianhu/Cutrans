// Cutrans ABI 49, C11, 64-bit pointers and size_t, little endian. No language runtime types.
#pragma once
#include <stdint.h>
#include <string.h>
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef const void *CTV; // opaque value. NULL = absent. Borrowed through the current call.
enum { CT_ABI_VERSION = 49 };
typedef struct CT CT;
enum { CT_ACCESS_SINGLE = 0, CT_ACCESS_SEQUENCE = 1, CT_ACCESS_PREDICTED = 2 };
// Pending workers can copy the ticket, dedicated output and call memory pointer. Exactly
// one finish, including on cancellation. join runs on the evaluation lane.
typedef struct CTCompletion {
    void *token;
    int (*cancelled)(void *);
    void (*finish)(void *,const char *error); // NULL = success
} CTCompletion;
enum { CT_NONE, CT_BOOL, CT_NUMBER, CT_STRING, CT_OBJECT, CT_ARRAY, CT_BYTES, CT_RESOURCE };
enum { CT_INSTANCE_OK = 0, CT_INSTANCE_BUDGET = 1, CT_INSTANCE_CANCELLED = 2,
       CT_INSTANCE_FAILED = 3, CT_INSTANCE_INVALID = 4, CT_INSTANCE_UNAVAILABLE = 5 };
enum { CT_SHARED = 0, CT_EXCLUSIVE = 1 };
// An owner-scoped, thread-safe allocator. Alignment is a power of two in bytes.
// A suballocator forwards only backing allocations. Release each pointer or ticket once.
enum { CT_EXTERNAL_KNOWN = 0, CT_EXTERNAL_ESTIMATE = 1, CT_EXTERNAL_UNKNOWN = 2 };
typedef struct CTStorage {
    void *context;
    void (*release)(const void *context);
} CTStorage;
typedef struct CTMemory {
    void *context;
    void *(*alloc)(void *context,size_t bytes,size_t alignment);
    void (*free)(void *context,void *token);
    void *(*external)(void *context,size_t bytes,uint32_t kind);
    CTStorage *(*retain)(void *context, void *token); // Hold a backing after its owner is gone.
    // A snapshot of an instance-owned external pool. Does not allocate a ticket.
    void (*reportPool)(struct CTMemory*,uint64_t active,uint64_t idle,uint64_t reclaimable,uint32_t idleDelayMs);
} CTMemory;
typedef void *(*CTCreateInstance)(void *arg, CTMemory *memory);
typedef void (*CTDropInstance)(void *object, CTMemory *memory);
// Called at most once per pressure pass while idle and exclusively held.
// Release expendable storage only. Keep the object usable and the result identical.
typedef void (*CTShrinkInstance)(void *object, CTMemory *memory);
struct CT {
    uint32_t abi; // CT_ABI_VERSION
    void *user; // host private
    CTV request; // normalized object; NULL in validation
    CTV state; // mutable, per-instance, disposable; never persistent
    int (*kind)(CTV);
    CTV (*get)(CTV,const char *key);
    CTV (*at)(CTV,size_t);
    size_t (*count)(CTV); // array or object
    double (*number)(CTV);
    const char *(*text)(CTV); // UTF-8, NUL terminated
    const void *(*data)(CTV,size_t *length); // immutable bytes, length optional
    CTV (*num)(CT*,double);
    CTV (*boolean)(CT*,int);
    CTV (*str)(CT*,const char *);
    CTV (*object)(CT*);
    CTV (*array)(CT*);
    CTV (*clone)(CT*,CTV); // shallow mutable copy of object or array
    void (*put)(CT*,CTV,const char *,CTV); // NULL deletes key
    void (*append)(CT*,CTV,CTV);
    void (*set)(CT*,CTV,size_t,CTV);
    CTV (*buffer)(CT*,size_t,void **writable); // zero-filled. Write only before publication
    CTV (*read)(CT*,uint64_t id,CTV request); // NULL request forwards current request
    CTV (*asset)(CT*,uint64_t id);
    uint64_t (*store)(CT*,const char *title,CTV bytes);
    // A dynamic call must pass the returned *bound to the entry point.
    void *(*symbol)(CT*,const char *package,const char *entry,CT **bound);
    CTV (*fail)(CT*,const char *message); // return this immediately
    int (*progress)(CT*,double fraction,const char *message); // 0 if cancelled
    CTV (*resource)(CT*,const char *type,void *handle,size_t cost,void (*release)(void*),void (*wait)(void*));
    void *(*handle)(CT*,CTV,const char *type); // waits once before first use
    const char *(*key)(CTV,size_t); // object keys in UTF-8 lexicographic order
    CTV (*preview)(CT*); // ct_draw only. Current composition projection at this request, lazily evaluated.
    const char *(*format)(CT*,uint64_t id); // declared upstream projection, UTF-8
    CTV (*catalog)(CT*,uint64_t id,const char *collection); // published descriptors, no sampling
    const char *editor; // fully qualified package/key in draw/interact only
    CTV (*selectKeys)(CT*, const char *path, CTV query); // identity array -> matching keys in source order, tracks selection
    CTV (*catalogQuery)(CT*,uint64_t id,const char *collection,CTV query); // selected public descriptors
    // Absolute path of an attached file or folder, valid during this call. package is NULL for this
    // package itself, or one named in "data" or "requires". NULL if it is not installed.
    // Pass a resource selection "package/key" and an empty path to open that resource.
    const char *(*file)(CT*,const char *package,const char *path);
    // Public getters trace actual dependencies automatically. byKey looks up
    // a stable $id, including a miss. at instead follows an occupied position.
    CTV (*byKey)(CTV rows,const char *key);
    // Replace an existing row on a shallow clone. value must retain the same $id.
    void (*setByKey)(CT*,CTV rows,const char *key,CTV value);
    // ct_render only. Return c->pending(...) directly. start is invoked once
    // after return, join once after finish. See Delivery.md for ownership.
    CTV (*pending)(CT*,CTV result,void *job,void (*start)(void *,CTCompletion),void (*join)(void *));
    // Device-side synchronization. Consumer must encode the producer fence.
    void *(*deviceHandle)(CT*,CTV,const char *type);
    // Prevent cross-request caching of this evaluation and its dependents.
    void (*ephemeral)(CT*);
    // Remaining process-wide managed cache bytes, advisory, not a reservation.
    size_t (*cacheAvailable)(CT*);
    // ct_render only. Borrow the most recent checkpoint at or before at.
    // On a miss return NULL. Only consume *found when the return is non-NULL.
    CTV (*restore)(CT*,const char *key,uint64_t at,uint64_t *found);
    // Offer a non-empty, self-contained byte snapshot. May decline (0).
    int (*checkpoint)(CT*,const char *key,uint64_t at,CTV bytes);
    // ct_draw receives a CTV string ("light" or "dark"). Elsewhere NULL.
    CTV (*appearance)(CT*);
    // Retention hint only, never changes sampling, semantic dependencies, or output.
    uint32_t accessHint;
    // Optional, call-scoped lease. NULL provider = this package. See docs/Instances.md.
    // Returns a lease token and sets *object, or NULL if unavailable.
    void *(*acquireInstance)(CT*,const char *provider,const char *kind,const void *key,
        size_t keyLen,uint32_t mode,size_t hintBytes,
        void *arg,CTCreateInstance create,CTDropInstance destroy,CTShrinkInstance shrink,void **object,uint32_t *status);
    void (*releaseInstance)(CT*,void *token);
    // Same access and dependency tracking as asset/file. Borrowed lowercase SHA-256.
    const char *(*assetDigest)(CT*,uint64_t id);
    const char *(*fileDigest)(CT*,const char *package,const char *path); // package digest
    int (*cancelled)(CT*); // check without changing progress, only on the calling thread
    CTMemory *memory; // scratch through synchronous return or pending join; never store in an instance
    // Only non-NULL during a file export. Return the original values from
    // ct_action. Do not store assets. See docs/Output.md for lifetimes.
    int (*outputWrite)(CT*,const char *name,uint64_t offset,const void *data,size_t length);
    int (*outputReset)(CT*); // End one chunk. Invalidates temporary values and leases.
    CT *(*linked)(CT*,const char *package); // Context for a direct link edge.
};
// Returns the actual index (-1 if absent). Use byKey to ignore unrelated reordering.
static inline ptrdiff_t ct_index(CT *c, CTV rows, CTV local) {
    const char *key=c->text(local);
    if (!key || !*key) return -1;
    for (size_t i=0; i<c->count(rows); ++i) {
        const char *v=c->text(c->get(c->at(rows,i),"$id"));
        if (v && !strcmp(v,key)) return (ptrdiff_t)i;
    }
    return -1;
}
// Match one /field/@key inside parent. Advance only on success, leaving
// the next slash (or the terminating NUL) for another row or a leaf test.
static inline CTV ct_path_row(CT *c, CTV parent, const char **cursor, const char *field) {
    if (!parent || !cursor || !*cursor || !field || !*field || strchr(field,'/')) return NULL;
    const char *p=*cursor;
    size_t n=strlen(field);
    if (*p!='/' || strncmp(p+1,field,n) || p[n+1]!='/' || p[n+2]!='@') return NULL;
    const char *key=p+n+3;
    size_t len=0;
    while (key[len] && key[len]!='/') ++len;
    if (!len || len>64) return NULL;
    CTV rows=c->get(parent,field);
    if (c->kind(rows)!=CT_ARRAY) return NULL;
    char id[65];
    memcpy(id,key,len);
    id[len]=0;
    CTV row=c->byKey(rows,id);
    if (row) *cursor=key+len;
    return row;
}
// Wrap a plugin-defined position. Branch, label, member and confirm are
// metadata on the returned hit, never fields inserted into position.
static inline CTV ct_location_hit(CT *c, CTV position) {
    if (c->kind(position)!=CT_OBJECT) return NULL;
    CTV hit=c->object(c);
    if (hit) c->put(c,hit,"position",position);
    return hit;
}
// Public location identities are scoped by the projection's collection.
// The source composition is identified by the reference and direction.
static inline CTV ct_location_member(CT *c, const char *collection, CTV key) {
    CTV result=c->object(c);
    if (!result) return NULL;
    c->put(c,result,"collection",c->str(c,collection));
    c->put(c,result,"key",key);
    return result;
}
// Return the key value only when this position names the requested collection.
static inline CTV ct_location_key(CT *c, CTV position, const char *collection) {
    CTV member=c->get(position,"member");
    if (!member) return NULL;
    const char *name=c->text(c->get(member,"collection"));
    return name && !strcmp(name,collection) ? c->get(member,"key") : NULL;
}
// Image pixels per interface point, inside ct_draw and ct_interact. Text of
// 11 points is 11*ct_scale(c) pixels tall and stays readable on any screen.
// A caller that says nothing, such as an MCP observation, means 1.
static inline double ct_scale(CT *c) {
    double n=c->number(c->get(c->request,"scale"));
    return n>0 ? n : 1;
}
CTV ct_render(CT*,CTV values);
CTV ct_service(CT *c, CTV input); // c->request contains the selected "service" string.
CTV ct_locate(CT*,CTV values); // optional, ref locate=custom. Map request.position to an array of hits.
CTV ct_action(CT*,const char *name,CTV values,CTV args);
CTV ct_play(CT*,CTV projection);
CTV ct_draw(CT*,CTV values,CTV view); // terminal image or av, never a projection
CTV ct_interact(CT*,CTV values,CTV view,CTV event,CTV gesture); // {values? OR action?:{name,args},view?,gesture?}
CTV ct_validate(CT*,CTV values); // NULL success, UTF-8 string value on failure
#ifdef __cplusplus
}
#endif
