const ct = @import("cutrans");
const fx = @import("shared");
const V = ct.Value;

export fn ct_render(raw: *ct.CT, v: V) V {
    return fx.renderSignal(.{ .raw = raw }, v, null);
}

export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c = ct.Call{ .raw = raw };
    const params = if (ct.equal(name, "accept")) v else if (ct.equal(name, "restore")) c.get(v, "accepted") else if (ct.equal(name, "audition")) args else return c.fail("未知监听动作");
    if (c.number(v, "source") == 0) return c.fail("请先连接要处理的音频");
    const next = c.clone(v) orelse return c.fail("无法复制均衡参数");
    const snapshot = c.object() orelse return c.fail("无法复制均衡参数");
    inline for (.{ "lowDb", "midDb", "highDb", "width" }) |key| {
        const p = c.get(params, key);
        c.put(next, key, p);
        c.put(snapshot, key, p);
    }
    c.put(next, "accepted", snapshot);
    if (ct.equal(name, "audition")) {
        // Check on the job's own immutable request before offering the proposal.
        if (!c.progress(0.1, "检查试听片段")) return c.fail("试听已取消");
        _ = fx.renderSignal(c, next, null) orelse return null;
        if (!c.progress(1, "可试听并采纳")) return c.fail("试听已取消");
    }
    return next;
}
