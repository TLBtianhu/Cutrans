#pragma once
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
#ifdef _WIN32
#define CT_BACKEND_API __declspec(dllexport)
#else
#define CT_BACKEND_API __attribute__((visibility("default")))
#endif
// Compiled native component, never part of the host. Caller supplies error buffer.
// imports = LLVM modules of explicitly linked pure libraries, transitive, deps first.
typedef struct { const void *data; size_t size; } CTIR;
CT_BACKEND_API const char *ct30_version(void); // fingerprint includes flags, compiler, host CPU/target
// Newline-separated defined public C symbols. A leading @ marks platform
// exports with the capability entry ABI (three pointers, pointer result).
CT_BACKEND_API int ct30_inspect(CTIR module,char *names,size_t cap,char *error,size_t n); // 1 success
CT_BACKEND_API int ct30_compile(CTIR module,const CTIR *imports,size_t count,const char *objectPath,char *error,size_t n); // emit native object, 1 success
CT_BACKEND_API int ct30_dylib(const char *objectPath,const char *outputPath,char *error,size_t n); // link native dynamic library, 1 success
#ifdef __cplusplus
}
#endif
