#pragma once
// Callers hold one independent reference for each retained native model.
// Scope the device lock around native work only, never a host callback.
extern "C" {
int ct_mlx_native_retain() noexcept;
void ct_mlx_native_release() noexcept;
void ct_mlx_native_lock() noexcept;
void ct_mlx_native_unlock() noexcept;
}
struct MlxGuard {
    MlxGuard() { ct_mlx_native_lock(); }
    ~MlxGuard() { ct_mlx_native_unlock(); }
    MlxGuard(const MlxGuard &) = delete;
    MlxGuard &operator=(const MlxGuard &) = delete;
};
