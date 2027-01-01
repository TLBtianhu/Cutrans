#include "pool.h"
#include <mlx/mlx.h>
#include <algorithm>
#include <climits>
#include <mutex>

namespace {
namespace mx = mlx::core;
// The MLX allocator belongs to the dylib. Unlike the bitcode linked into
// each consumer, this state occurs only once, including private calls.
std::mutex device;
std::mutex reports;
size_t references = 0;
// MLX checks the soft ceiling on allocation. A full cache alongside a
// large live working set justifies keeping more buffers on the next use.
// A single dot product and a one-off cold request stay on the small tier.
constexpr size_t cold = 128u << 20, maximum = size_t{2} << 30;
size_t original = 0, applied = 0;

void setLimit(size_t goal) {
    goal = std::min({goal, original, maximum, mx::get_memory_limit() / 8});
    if (applied == goal) return;
    const size_t observed = mx::set_cache_limit(goal);
    if (observed != applied) {
        // Another client changed its limit while we held the pool. Respect
        // the new ceiling and restore that value on final release.
        original = observed;
        if (observed < goal) mx::set_cache_limit(goal = observed);
    }
    applied = goal;
}

void prepare() noexcept {
    try {
        if (references && applied && mx::get_cache_memory() >= applied - applied / 4) {
            setLimit(std::max(applied, mx::get_active_memory()));
        }
    } catch (...) {} // Cache sizing is advisory.
}

void shrink() noexcept {
    try { mx::synchronize(); mx::clear_cache(); } catch (...) {}
}
}

extern "C" void ct_mlx_native_lock() noexcept {
    device.lock();
    prepare();
}
extern "C" void ct_mlx_native_unlock() noexcept { device.unlock(); }
extern "C" int ct_mlx_native_retain() noexcept {
    std::lock_guard lock(device);
    try {
        if (references == 0) {
            applied = std::min(cold, mx::get_memory_limit() / 8);
            original = mx::set_cache_limit(applied);
            if (original < applied) mx::set_cache_limit(applied = original);
        }
        ++references;
        return 1;
    } catch (...) { return 0; }
}
extern "C" void ct_mlx_native_release() noexcept {
    std::lock_guard lock(device);
    // During a full trim the pool may disappear before its consumers.
    // Release their cached buffers only after the last native owner closes.
    if (--references != 0) return;
    shrink();
    // Restore only a setting we actually changed. If another client has
    // since set a different ceiling, keep its latest choice.
    if (original != applied) {
        try {
            const size_t last = mx::set_cache_limit(original);
            if (last != applied) mx::set_cache_limit(last);
        } catch (...) {}
    }
}
extern "C" void ct_mlx_native_shrink() noexcept {
    std::lock_guard lock(device);
    shrink();
    try { setLimit(cold); } catch (...) {}
}
extern "C" int ct_mlx_native_memory(size_t* active, size_t* cache) noexcept {
    try {
        std::lock_guard lock(device);
        *active = mx::get_active_memory();
        *cache = mx::get_cache_memory();
        return 1;
    } catch (...) { return 0; }
}
// Serialize samples through submission. Release the device lock before
// invoking the host, so the callback cannot block another computation.
extern "C" void ct_mlx_native_report(void* ctx, void (*submit)(void*, size_t, size_t)) noexcept {
    std::lock_guard lock(reports);
    size_t active, idle;
    if (ct_mlx_native_memory(&active, &idle)) submit(ctx, active, idle);
}
extern "C" int ct_mlx_native_dot(const float* a, const float* b, size_t n, float* out) noexcept {
    if (!n || n > INT_MAX) return 0;
    try {
        std::lock_guard lock(device);
        prepare();
        auto x = mx::array(a, {static_cast<int>(n)}, mx::float32);
        auto y = mx::array(b, {static_cast<int>(n)}, mx::float32);
        *out = mx::sum(x * y).item<float>();
        return 1;
    } catch (...) { return 0; }
}
