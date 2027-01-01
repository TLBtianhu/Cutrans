//! Opt into cost measurements separately from the host unit tests.
test {
    _ = @import("editing/link_bench.zig");
    _ = @import("editing/reads_bench.zig");
}
