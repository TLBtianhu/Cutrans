//! Host-only unit tests and imports used by external integration probes.
//! Keep the module root here so the probes use the real host dependency graph.
pub const Bridge = @import("execution/bridge.zig");
pub const media = @import("delivery/media.zig");
pub const Modules = @import("registry/modules.zig").Modules;

test {
    _ = @import("session.zig");
    _ = Bridge;
    _ = media;
    _ = Modules;
    _ = @import("delivery/device.zig");
    _ = @import("delivery/frames.zig");
    _ = @import("delivery/value_pages.zig");
    _ = @import("delivery/pixel_block.zig");
    _ = @import("editing/draw_targets.zig");
    _ = @import("editing/gestures.zig");
    _ = @import("editing/link_index.zig");
    _ = @import("editing/merge.zig");
    _ = @import("editing/reads.zig");
    _ = @import("editing/schema.zig");
    _ = @import("editing/shared_test.zig");
    _ = @import("editing/target_query.zig");
    _ = @import("environment/assets.zig");
    _ = @import("environment/files.zig");
    _ = @import("environment/store.zig");
    _ = @import("evaluation/evaluate.zig");
    _ = @import("evaluation/projection_cache.zig");
    _ = @import("execution/bridge_pool.zig");
    _ = @import("frontends/attach.zig");
    _ = @import("navigation/locate.zig");
    _ = @import("navigation/navigation.zig");
    _ = @import("platform/target.zig");
    _ = @import("platform/audio_macos.zig");
    _ = @import("playback/checkpoints.zig");
    _ = @import("playback/demand.zig");
    _ = @import("playback/frame_plan.zig");
    _ = @import("playback/frame_stream.zig");
    _ = @import("playback/play_sessions.zig");
    _ = @import("frontends/transport.zig");
    _ = @import("playback/warm.zig");
    _ = @import("registry/availability.zig");
    _ = @import("registry/catalog.zig");
    _ = @import("registry/services.zig");
    _ = @import("repository/download_wire.zig");
    _ = @import("repository/packages.zig");
    _ = @import("views/bindings.zig");
    _ = @import("views/book.zig");
    _ = @import("views/document.zig");
    _ = @import("views/monitor.zig");
    _ = @import("views/files.zig");
    _ = @import("views/queue.zig");
    _ = @import("views/selection.zig");
    _ = @import("views/views.zig");
}
