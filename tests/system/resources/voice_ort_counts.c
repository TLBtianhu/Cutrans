// Local test adapter. The real runtime owns all models and environments.
// Count successful CreateEnv references and their releases until the test
// library is unloaded, including rollback after a bad model path.
#include <onnxruntime_c_api.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <dlfcn.h>

static void *image;
static const OrtApi *api;
static OrtApi traced;
static _Atomic unsigned creations, releases;

static OrtStatus *create(OrtLoggingLevel level, const char *name, OrtEnv **out) {
    OrtStatus *error = api->CreateEnv(level, name, out);
    if (!error) ++creations;
    return error;
}

static void release(OrtEnv *env) {
    api->ReleaseEnv(env);
    ++releases;
}

__attribute__((constructor)) static void load(void) {
    image = dlopen(getenv("CUTRANS_TEST_REAL_ORT"), RTLD_NOW | RTLD_LOCAL);
    if (!image) abort();
    const OrtApiBase *(*base)(void) = dlsym(image, "OrtGetApiBase");
    if (!base || !(api = base()->GetApi(ORT_API_VERSION))) abort();
    traced = *api;
    traced.CreateEnv = create;
    traced.ReleaseEnv = release;
}

static const OrtApi *get(uint32_t version) {
    return version == ORT_API_VERSION ? &traced : NULL;
}

const OrtApiBase *OrtGetApiBase(void) {
    static const OrtApiBase base = {.GetApi = get};
    return &base;
}

__attribute__((destructor)) static void unload(void) {
    const char *path = getenv("CUTRANS_TEST_ORT_LOG");
    FILE *file = path ? fopen(path, "a") : NULL;
    if (!file) abort();
    fprintf(file, "%u %u\n", atomic_load(&creations), atomic_load(&releases));
    fclose(file);
    dlclose(image);
}
