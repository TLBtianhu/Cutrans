// Isolate native allocation and timings from host startup and CTI compilation.
#include <mlx/memory.h>
#include <mlx/stream.h>
#include <libproc.h>
#include <sys/resource.h>
#include <unistd.h>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <vector>
namespace mx = mlx::core;
using Clock = std::chrono::steady_clock;
extern "C" void *ct_qwen_open(const char *, bool, size_t *);
extern "C" void ct_qwen_close(void *);
extern "C" int ct_qwen_asr(void *, const float *, int, uint32_t, uint32_t *, int);
extern "C" int ct_qwen_align(void *, const float *, int, const uint32_t *, int, uint32_t *, int);
extern "C" int ct_mlx_native_retain();
extern "C" void ct_mlx_native_release();
extern "C" void ct_mlx_native_shrink();
extern "C" int ct_mlx_native_memory(size_t*, size_t*);
size_t limit() {
    // MLX lacks a getter. Probe only in this single-threaded child.
    const auto saved = mx::set_cache_limit(0);
    mx::set_cache_limit(saved);
    return saved;
}

void snapshot(const char *phase) {
    // Device completion can move a pending array from active to cached
    // between two API calls. Fence before comparing the allocator views.
    mx::synchronize();
    rusage_info_v4 info{};
    int rc = proc_pid_rusage(getpid(), RUSAGE_INFO_V4, reinterpret_cast<rusage_info_t*>(&info));
    assert(rc == 0);
    size_t used = mx::get_active_memory(), cached = mx::get_cache_memory();
    size_t providerUsed, providerCache;
    assert(ct_mlx_native_memory(&providerUsed, &providerCache));
    assert(used == providerUsed && cached == providerCache);
    printf("\"%s\":{\"active\":%zu,\"cache\":%zu,\"peakActive\":%zu,\"footprint\":%llu},",
           phase, used, cached, mx::get_peak_memory(), static_cast<unsigned long long>(info.ri_phys_footprint));
}

int main(int argc, char **argv) {
    assert(argc == 6);
    std::ifstream pcm(argv[3], std::ios::binary | std::ios::ate);
    assert(pcm);
    std::vector<float> input(pcm.tellg() / sizeof(float));
    pcm.seekg(0);
    pcm.read(reinterpret_cast<char *>(input.data()), input.size() * sizeof(float));
    assert(pcm);
    const bool align = atoi(argv[4]) != 0;
    const int count = atoi(argv[5]);
    // Only this disposable process probes the pre-existing MLX setting.
    constexpr size_t goal = 128u << 20;
    const auto original = mx::set_cache_limit(32u << 20);
    assert(ct_mlx_native_retain());
    assert(mx::set_cache_limit(32u << 20) == (32u << 20));
    ct_mlx_native_release();
    assert(mx::set_cache_limit(original) == (32u << 20));
    assert(ct_mlx_native_retain());
    assert(mx::set_cache_limit(goal) == goal);
    assert(ct_mlx_native_retain());
    ct_mlx_native_release();
    assert(mx::set_cache_limit(goal) == goal);
    printf("{");
    snapshot("before");
    size_t liveBytes, otherBytes;
    void *survivor = ct_qwen_open(argv[1 + align], align, &liveBytes);
    assert(survivor);
    auto evaluate = [&]() {
        std::vector<uint32_t> words(512);
        if (align) {
            const uint32_t ids[] = {151705, 8453, 151705, 151705, 6364, 151705};
            words.resize(4);
            assert(!ct_qwen_align(survivor, input.data(), input.size(), ids, 6, words.data(), words.size()));
        } else {
            int n = ct_qwen_asr(survivor, input.data(), input.size(), 8453, words.data(), words.size());
            assert(n > 0);
            words.resize(n);
        }
        return words;
    };
    auto reference = evaluate();
    printf("\"liveBytes\":%zu,\"rounds\":[", liveBytes);
    auto measure = [&]() {
        auto start = Clock::now();
        auto actual = evaluate();
        auto ms = std::chrono::duration<double, std::milli>(Clock::now() - start).count();
        assert(actual == reference);
        return ms;
    };
    for (int r = 0; r < count; ++r) {
        if (r) printf(",");
        printf("{");
        void *other = ct_qwen_open(argv[2 - align], !align, &otherBytes);
        assert(other);
        printf("\"otherBytes\":%zu,", otherBytes);
        snapshot("both");
        double warm = measure();
        snapshot("beforeClose");
        auto start = Clock::now();
        ct_qwen_close(other);
        auto close = std::chrono::duration<double, std::milli>(Clock::now() - start).count();
        snapshot("afterClose");
        double reuse = measure();
        snapshot("survivor");
        printf("\"limit\":%zu,\"warmMs\":%.4f,\"closeMs\":%.4f,\"reuseMs\":%.4f}", limit(), warm, close, reuse);
    }
    printf("],");
    ct_mlx_native_shrink();
    assert(limit() == goal);
    snapshot("warning");
    assert(reference == evaluate());
    snapshot("reused");
    ct_qwen_close(survivor);
    snapshot("modelsClosed");
    ct_mlx_native_release();
    const auto restored = mx::set_cache_limit(original);
    assert(original == restored);
    // Another client lowers the setting while real buffers are live.
    // Exercise the adaptive growth path and a shrink under that constraint.
    assert(ct_mlx_native_retain());
    survivor = ct_qwen_open(argv[1 + align], align, &liveBytes);
    assert(survivor && reference == evaluate());
    mx::set_cache_limit(64u << 20);
    assert(reference == evaluate() && limit() == (64u << 20));
    ct_mlx_native_shrink();
    assert(limit() == (64u << 20));
    ct_qwen_close(survivor);
    ct_mlx_native_release();
    assert(mx::set_cache_limit(original) == (64u << 20));
    printf("\"originalLimit\":%zu,\"finalLimit\":%zu,\"cacheGoal\":%zu,\"liveLowerCeilingMiB\":64,", original, restored, goal);
    snapshot("closed");
    printf("\"tokens\":[");
    for (int i = 0; i < reference.size(); ++i) printf("%s%u", i ? "," : "", reference[i]);
    printf("]}\n");
}
