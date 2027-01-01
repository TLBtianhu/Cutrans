// Link one native object in process. The build links only the platform driver.
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "Backend.h"
#include <lld/Common/Driver.h>
#include <llvm/Support/raw_ostream.h>
#include <cstdio>
#include <mutex>
#include <string>
#if defined(__APPLE__)
LLD_HAS_DRIVER(macho)
#elif defined(__linux__)
#include <dlfcn.h>
#include <link.h>
LLD_HAS_DRIVER(elf)

// LLVM may lower scalar intrinsics to libcalls such as sincos. Resolve the
// installed GNU math library through the process loader, without a sysroot,
// a guessed multiarch path, or reliance on another plugin's global symbols.
static std::string systemMathLibrary() {
    void *handle = dlopen("libm.so.6", RTLD_LOCAL | RTLD_NOW);
    if (!handle) return {};
    struct link_map *map = nullptr;
    std::string path;
    if (dlinfo(handle, RTLD_DI_LINKMAP, &map) == 0 && map && map->l_name) path = map->l_name;
    dlclose(handle);
    return path;
}
#elif defined(_WIN32)
LLD_HAS_DRIVER(coff)
#else
#error Unsupported native linker
#endif

int ct30_dylib(const char *objectPath, const char *outputPath, char *error, size_t n) {
    static std::mutex gate;
    static bool usable = true;
    std::lock_guard<std::mutex> hold(gate);
    if (error && n) error[0] = 0;
    if (!objectPath || !*objectPath || !outputPath || !*outputPath || !usable) {
        if (error && n) snprintf(error, n, "%s", usable ? "Missing linker input or output path" :
            "Linker has to be restarted after an internal failure");
        return 0;
    }
#if defined(__APPLE__)
    const lld::DriverDef driver{lld::Darwin, &lld::macho::link};
    const char *args[] = {
        "ld64.lld", "-dylib", "-arch", "arm64", "-platform_version", "macos", "14.0", "14.0",
        "-undefined", "dynamic_lookup", "-adhoc_codesign", "-no_warn_duplicate_libraries",
        "-install_name", "@rpath/ct30-module.dylib", "-o", outputPath, objectPath,
    };
#elif defined(__linux__)
    const lld::DriverDef driver{lld::Gnu, &lld::elf::link};
    static const std::string math = systemMathLibrary();
    if (math.empty()) {
        if (error && n) snprintf(error, n, "Cannot locate GNU libm.so.6");
        return 0;
    }
    const char *args[] = {"ld.lld", "-shared", "--threads=1", "-z", "noexecstack",
                          "-z", "now", "-o", outputPath, objectPath, "--as-needed", math.c_str()};
#elif defined(_WIN32)
    // Exports are marked on the final IR. Without bundled import libraries,
    // unresolved system calls fail at link time. No DLL startup code runs.
    const lld::DriverDef driver{lld::WinLink, &lld::coff::link};
    const std::string out = std::string("/out:") + outputPath;
    const char *args[] = {"lld-link", "/dll", "/noentry", "/nodefaultlib", "/noimplib",
                          "/machine:x64", "/brepro", out.c_str(), objectPath};
#endif
    std::string output;
    llvm::raw_string_ostream sink(output);
    lld::Result result = lld::lldMain(args, sink, sink, {driver});
    usable = result.canRunAgain;
    if (result.retCode || !usable) {
        if (error && n) snprintf(error, n, "%s", output.empty() ? "Native link failed" : output.c_str());
        return 0;
    }
    return 1;
}
