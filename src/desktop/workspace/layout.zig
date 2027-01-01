//! The node builder owns the current revision and a read-only registry.
//! Calls that change a live observer briefly re-enter the coordinator.
const host = @import("session");
const j = host.j;
pub const Layout = struct {
    session: *host.Session,
    pinned: *host.Snapshot,
    modules: host.Modules,

    pub fn begin(session: *host.Session, space: j.S, a: j.A) !Layout {
        const pinned = session.pin(space) orelse return error.MissingSpace;
        errdefer pinned.release();
        const modules = try session.modulesOf(space).fork(a);
        const view = Layout{ .session = session, .pinned = pinned, .modules = modules };
        view.resumeLayout();
        return view;
    }
    pub fn coordinate(self: *const Layout) void {
        if (self.session.gate) |g| g.lockUncancelable(self.session.io);
    }
    pub fn resumeLayout(self: *const Layout) void {
        if (self.session.gate) |g| g.unlock(self.session.io);
    }
    pub fn end(self: *Layout) void {
        self.pinned.release();
        self.modules.deinit();
    }
};
