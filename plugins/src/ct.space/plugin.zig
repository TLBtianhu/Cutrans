const ct = @import("cutrans");
const scene = raster.scene;
const raster = @import("raster");
const V = ct.Value;

export fn ct_validate(raw: *ct.CT, v: V) V {
    return scene.validate(.{ .raw = raw }, v);
}
export fn ct_render(raw: *ct.CT, v: V) V {
    return raster.frame(.{ .raw = raw }, v, null, null);
}
export fn ct_action(raw: *ct.CT, name: ct.String, v: V, args: V) V {
    const c: ct.Call = .{ .raw = raw };
    if (!ct.equal(name, "exportGLB")) return c.fail("未知三维动作");
    var s = scene.Scene.build(c, v, c.number(args, "t")) catch |err| {
        if (err == error.Cancelled) return null;
        return c.fail("无法创建三角网格");
    };
    defer s.deinit();
    return @import("glb.zig").write(c, v, &s);
}
