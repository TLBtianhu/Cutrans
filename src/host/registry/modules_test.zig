const std = @import("std");
const t = std.testing;
const module_file = @import("modules.zig");
const Modules = module_file.Modules;
const Installed = module_file.Installed;
const Library = @import("../repository/packages.zig").Library;
const manifest = @import("modules_manifest.zig");
const Str = []const u8;
const Allocator = std.mem.Allocator;

fn env(name: [:0]const u8) !Str {
    return std.mem.span(std.c.getenv(name) orelse return error.SkipZigTest);
}

fn testCache(a: Allocator) !Str {
    const scratch = try env("CUTRANS_SCRATCH_DIR");
    var id: [12]u8 = undefined;
    t.io.random(&id);
    const cache = try a.print("{s}/module-test-{x}", .{ scratch, id });
    try std.Io.Dir.cwd().createDir(t.io, cache, .default_dir);
    return cache;
}

fn installFile(m: *Modules, path: Str, name: Str) !void {
    const a = t.allocator;
    const file = try a.print("{s}/{s}.cti", .{ path, name });
    defer a.free(file);
    const archive = try std.Io.Dir.cwd().readFileAlloc(t.io, file, a, .unlimited);
    defer a.free(archive);
    try t.expectEqualStrings(name, try m.install(archive));
    @memset(archive, 0);
}

fn box(a: Allocator, raw: Str) !Str {
    return std.json.Stringify.valueAlloc(a, .{
        .manifest = raw,
        .bitcode = "",
        .sha256 = &std.fmt.bytesToHex(manifest.bodyDigest(raw, ""), .lower),
    }, .{});
}

test "CTI fields are strings, checksum covers the original manifest" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const parse = manifest.Archive.parse;
    try t.expectError(error.ExpectedString, parse(a,
        \\{"manifest":"{}", "bitcode":[], "sha256":""}
    ));
    try t.expectError(error.DuplicateField, parse(a,
        \\{"manifest":"{}", "manifest":"{}", "bitcode":"", "sha256":""}
    ));
    try t.expectError(error.InvalidBase64, parse(a,
        \\{"manifest":"{}", "bitcode":"AB==", "sha256":""}
    ));
    try t.expectError(error.DigestMismatch, parse(a,
        \\{"manifest":"{}", "bitcode":"", "sha256":""}
    ));
    const raw = try box(a,
        \\{ "name": "lib", "title":"title", "abi":49 }
    );
    try t.expectEqualStrings("lib", (try parse(a, raw)).name);
    const bad = try box(a,
        \\{"name":"lib","title":"title","abi":"49"}
    );
    var location: Str = "";
    try t.expectError(error.WrongAbi, manifest.Package.init(a, try parse(a, bad), &location));
}

test "ABI 49 runtime checks dependencies and links real CTI packages" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var m = try Modules.init(a, runtime, cache);
    defer m.deinit();
    errdefer std.debug.print("module diagnostic: {s}\n", .{m.diagnostic});
    try installFile(&m, dir, "demo.readout");
    try installFile(&m, dir, "demo.dial");
    try t.expectError(error.MissingDependency, m.require("demo.readout"));
    try t.expectEqualStrings("demo.dial: demo.scale", m.diagnostic);
    try installFile(&m, dir, "demo.scale");
    try installFile(&m, dir, "demo.rows");
    try installFile(&m, dir, "demo.rows");
    try m.require("demo.readout");
    try t.expectEqual(@as(usize, 64), m.digest("demo.dial").?.len);
    try t.expectEqualStrings("demo.total", m.manifest("demo.rows").?.object.get("projection").?.string);
    try t.expect(m.format("demo.level").?.object.contains("request"));
    try t.expect(try m.optional("demo.dial", "ct_validate") == null);
    try t.expectError(error.MissingSymbol, m.symbol("demo.dial", "dial_scale"));
    try t.expectError(error.MissingSymbol, m.symbol("demo.rows", "snprintf"));
    const scale: *const fn (f64, f64) callconv(.c) f64 = @ptrCast(@alignCast(try m.symbol("demo.scale", "dial_scale")));
    try t.expectEqual(@as(f64, 25), scale(0.25, 100));
    const render = try m.symbol("demo.dial", "ct_render");
    try t.expectEqual(render, try m.symbol("demo.dial", "ct_render"));
    _ = try m.symbol("demo.readout", "ct_render");
    _ = try m.symbol("demo.rows", "ct_render");
    _ = try m.symbol("demo.rows", "ct_action");
    _ = try m.symbol("demo.dial", "ct_interact");

    _ = try m.install(try box(a,
        \\{"abi":49,"name":"a","title":"A","requires":["b"]}
    ));
    try t.expectError(error.DependencyCycle, m.install(try box(a,
        \\{"abi":49,"name":"b","title":"B","requires":["a"],"formats":{"b.val":{}}}
    )));
    try t.expect(m.manifest("b") == null and m.format("b.val") == null);
    try t.expectError(error.NotLinkLibrary, m.install(try box(a,
        \\{"abi":49,"name":"b","title":"B","requires":["demo.dial"],"link":["demo.dial"]}
    )));
    try t.expectError(error.UndeclaredLink, m.install(try box(a,
        \\{"abi":49,"name":"b","title":"B","link":["demo.scale"]}
    )));
    try t.expectError(error.DuplicateFormat, m.install(try box(a,
        \\{"abi":49,"name":"b","title":"B","formats":{"demo.level":{}}}
    )));
    _ = try m.install(try box(a,
        \\{"abi":49,"name":"b","title":"B","formats":{"b.val":{}}}
    ));
    try m.require("a");
}

test "instance providers follow the declared closure and keep imported code alive after replacement" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var m = try Modules.init(a, runtime, cache);
    defer m.deinit();
    for ([_]Str{ "demo.scale", "demo.dial", "demo.readout" }) |name| try installFile(&m, dir, name);
    _ = try m.symbol("demo.readout", "ct_render");
    const scope = m.callScope("demo.readout");
    const dial = (try scope.imported("demo.dial", "ct_render")).scope;
    try t.expectError(error.UndeclaredDependency, scope.imported("demo.scale", "dial_scale"));
    try t.expectError(error.UndeclaredDependency, scope.linked("demo.dial"));
    try t.expectError(error.UndeclaredDependency, scope.linked("demo.scale"));
    const linked = try dial.linked("demo.scale");
    const standalone = try dial.imported("demo.scale", "dial_scale");
    const scale: *const fn (f64, f64) callconv(.c) f64 = @ptrCast(@alignCast(standalone.address));
    // Static and dynamic calls share the same logical version. Their native
    // callbacks reside in distinct images, never in the unrelated readout.
    const combined = linked.provider(null).?;
    const separate = standalone.scope.provider(null).?;
    try t.expectEqualStrings("demo.scale", combined.name);
    try t.expectEqual(combined.digest, separate.digest);
    try t.expectEqual(combined.pin.context, dial.provider(null).?.pin.context);
    try t.expect(combined.pin.context != separate.pin.context);
    try t.expect(combined.pin.context != scope.provider(null).?.pin.context);
    try t.expect(!m.declaresFile("demo.readout", "demo.scale"));
    try t.expect(m.declaresFile("demo.dial", "demo.scale"));
    try t.expectError(error.UndeclaredDependency, linked.imported("demo.dial", "ct_render"));
    try t.expectError(error.UndeclaredDependency, linked.linked("demo.scale"));
    const caller = scope.provider(null).?;
    const provider = scope.provider("demo.dial").?;
    try t.expectEqual(caller.pin.context, provider.pin.context);
    try t.expectEqual(caller.digest, scope.provider("demo.readout").?.digest);
    try t.expectEqual(provider.digest, dial.provider(null).?.digest);
    try t.expect(scope.provider("demo.scale") == null);
    try t.expect(scope.provider("missing") == null);
    provider.pin.retain(provider.pin.context);
    defer provider.pin.release(provider.pin.context);

    // Change just the leaf CTI. Neither of the two callers' packages changed.
    const raw = try sample(a, dir, "demo.scale");
    const previous = try std.json.parseFromSliceLeaky(std.json.Value, a, raw, .{});
    const changed =
        \\{"abi":49,"name":"demo.scale","title":"Another scale"}
    ;
    const replacement = try std.json.Stringify.valueAlloc(a, .{
        .manifest = changed,
        .bitcode = previous.object.get("bitcode").?.string,
        .sha256 = &std.fmt.bytesToHex(manifest.bodyDigest(changed, m.installed("demo.scale").?.pkg.source.code), .lower),
    }, .{});
    var why: module_file.Why = .{};
    const next = try Installed.read(replacement, &why);
    defer next.release();
    try m.swap(next);
    try t.expect(scope.provider(null) == null);
    _ = try m.symbol("demo.readout", "ct_render");
    const updated = scope.provider("demo.dial").?;
    try t.expect(!std.mem.eql(u8, &provider.digest, &updated.digest));
    try t.expect(!std.mem.eql(u8, &caller.digest, &scope.provider(null).?.digest));
    // The prior registry references are gone. Assert the pins themselves,
    // since some platforms do not unmap a library on the final close.
    const image: *@import("modules_runtime.zig").Image = @ptrCast(@alignCast(provider.pin.context));
    try t.expectEqual(1, image.refs.load(.acquire));
    const imported = image.imports.items[0];
    try t.expectEqual(1, imported.refs.load(.acquire));
    try t.expectEqual(1, imported.imports.items[0].refs.load(.acquire));
    try t.expectEqual(@as(f64, 25), scale(0.25, 100));
}

test "native images are reused only with an intact matching digest" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    const cwd = std.Io.Dir.cwd();
    defer cwd.deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    const root = try cwd.openDir(t.io, cache, .{ .iterate = true });
    defer root.close(t.io);
    var last: ?std.Io.File.Stat = null;
    for (0..3) |pass| {
        var m = try Modules.init(a, runtime, cache);
        defer m.deinit();
        try installFile(&m, dir, "demo.scale");
        _ = try m.symbol("demo.scale", "dial_scale");
        var it = root.iterate();
        var found: ?Str = null;
        while (try it.next(t.io)) |item| {
            if (std.mem.endsWith(u8, item.name, ".sha256")) continue;
            try t.expect(found == null);
            found = try a.dupe(u8, item.name);
        }
        const name = found orelse return error.CacheMissing;
        const current = try root.statFile(t.io, name, .{});
        try t.expect(current.size > 10);
        if (pass == 1) {
            try t.expectEqual(last.?.inode, current.inode);
            try t.expectEqual(last.?.mtime, current.mtime);
            // Unlink the old inode first. It can still be mapped by dlopen.
            try root.deleteFile(t.io, name);
            try root.writeFile(t.io, .{ .sub_path = name, .data = "bad" });
        }
        last = current;
    }
}

test "cold observers can compile distinct images and publish each shared image once" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var root = try Modules.init(a, runtime, cache);
    defer root.deinit();
    try installFile(&root, dir, "demo.scale");
    try installFile(&root, dir, "demo.dial");
    const Worker = struct {
        gate: *std.Io.Event,
        root: *Modules,
        dial_first: bool,
        failure: ?anyerror = null,

        fn run(w: *@This()) void {
            w.check() catch |err| {
                w.failure = err;
            };
        }
        fn check(w: *@This()) !void {
            var memory = std.heap.ArenaAllocator.init(std.heap.c_allocator);
            defer memory.deinit();
            var view = try w.root.fork(memory.allocator());
            defer view.deinit();
            w.gate.waitUncancelable(t.io);
            if (w.dial_first) _ = try view.symbol("demo.dial", "ct_render");
            const scale: *const fn (f64, f64) callconv(.c) f64 = @ptrCast(@alignCast(try view.symbol("demo.scale", "dial_scale")));
            try t.expectEqual(@as(f64, 25), scale(0.25, 100));
            if (!w.dial_first) _ = try view.symbol("demo.dial", "ct_render");
        }
    };
    var gate: std.Io.Event = .unset;
    var workers: [8]Worker = undefined;
    {
        var threads: [workers.len]std.Thread = undefined;
        var started: usize = 0;
        defer {
            gate.set(t.io);
            for (threads[0..started]) |thread| thread.join();
        }
        for (&workers, 0..) |*w, i| {
            w.* = .{ .gate = &gate, .root = &root, .dial_first = i % 2 == 0 };
            threads[i] = try std.Thread.spawn(.{}, Worker.run, .{w});
            started += 1;
        }
    }
    for (workers) |w| if (w.failure) |err| return err;
    const folder = try std.Io.Dir.cwd().openDir(t.io, cache, .{ .iterate = true });
    defer folder.close(t.io);
    var it = folder.iterate();
    var files: usize = 0;
    while (try it.next(t.io)) |_| files += 1;
    try t.expectEqual(4, files); // two native images, two stamps and no partial output
}

test "foreign bitcode with a valid CTI checksum is rejected before registration" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const foreign = try env("CUTRANS_TEST_WRONG_TARGET");
    const scratch = try env("CUTRANS_SCRATCH_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var m = try Modules.init(a, runtime, scratch);
    defer m.deinit();
    const archive = try std.Io.Dir.cwd().readFileAlloc(t.io, foreign, a, .unlimited);
    try t.expectError(error.InvalidBitcode, m.install(archive));
    try t.expect(std.mem.startsWith(u8, m.diagnostic, "demo.scale: "));
    try t.expect(m.manifest("demo.scale") == null);
}

test "install a directory of CTI packages in filesystem order and resolve the complete graph" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const path = try env("CUTRANS_TEST_MODULES_COLLECTION");
    const scratch = try env("CUTRANS_SCRATCH_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var m = try Modules.init(a, runtime, scratch);
    defer m.deinit();
    const root = try std.Io.Dir.cwd().openDir(t.io, path, .{ .iterate = true });
    defer root.close(t.io);
    var it = root.iterate();
    var count: usize = 0;
    errdefer std.debug.print("module diagnostic: {s}\n", .{m.diagnostic});
    while (try it.next(t.io)) |entry| {
        if (entry.kind != .file or !std.mem.endsWith(u8, entry.name, ".cti")) continue;
        try installFile(&m, path, entry.name[0 .. entry.name.len - 4]);
        count += 1;
    }
    try t.expect(count > 0);
    for (m.packages.keys()) |name| try m.require(name);
    try t.expectEqual(count, m.packages.count());
}

test "versions are published side by side, survive a restart, and only complete ones count" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const home = try testCache(a);
    const cwd = std.Io.Dir.cwd();
    defer cwd.deleteTree(t.io, home) catch @panic("test package cleanup failed");
    for ([_]Str{ "Packages", "Downloads", "Cache", "Settings" }) |name| try cwd.createDir(t.io, try a.print("{s}/{s}", .{ home, name }), .default_dir);
    const file = try a.print("{s}/any.cti", .{home});
    const none = std.json.Value{ .object = .empty };
    var detail: ?Str = null;
    var digests: [2]Str = undefined;
    {
        var lib = try Library.init(t.io, home, runtime);
        defer lib.deinit();
        for ([_]Str{ "One", "Two" }, &digests, 1..) |title, *digest, n| {
            try cwd.writeFile(t.io, .{ .sub_path = file, .data = try box(a, try a.print("{{\"abi\":49,\"name\":\"demo\",\"title\":\"{s}\",\"formats\":{{\"demo.format\":{{}}}}}}", .{title})) });
            const item = try lib.open(file);
            defer item.release();
            try t.expectEqual(@as(i64, @intCast(n)), item.release_number);
            digest.* = try a.dupe(u8, item.digest());
            try lib.publish(item, file);
        }
        try cwd.writeFile(t.io, .{ .sub_path = file, .data = try box(a,
            \\{"abi":49,"name":"demo","title":"Title","requires":["demo"]}
        ) });
        try t.expectError(error.SelfDependency, lib.open(file));
        try t.expectEqualStrings("demo: requires", lib.why.text);
        try t.expectError(error.FileNotFound, cwd.access(t.io, try a.print("{s}/Downloads/incoming", .{home}), .{}));
    }
    // Something half copied, and something else entirely.
    try cwd.createDirPath(t.io, try a.print("{s}/Packages/demo/9-abandoned", .{home}));
    try cwd.createDirPath(t.io, try a.print("{s}/Packages/other/1-damaged", .{home}));
    try cwd.writeFile(t.io, .{ .sub_path = try a.print("{s}/Packages/other/1-damaged/package.json", .{home}), .data = "{" });
    var lib = try Library.init(t.io, home, runtime);
    defer lib.deinit();
    try t.expectEqual(2, lib.broken.items.len);
    try t.expectEqual(2, lib.all("demo").len);
    try t.expectEqualStrings(digests[1], lib.newest("demo").?.digest());
    var newest = try lib.compose(a, none, &detail);
    defer newest.deinit();
    try t.expectEqualStrings("Two", newest.manifest("demo").?.object.get("title").?.string);
    var pins = none;
    try pins.object.put(a, "demo", .{ .string = digests[0] });
    var old = try lib.compose(a, pins, &detail);
    defer old.deinit();
    try t.expectEqualStrings("One", old.manifest("demo").?.object.get("title").?.string);
    const first = lib.find("demo", digests[0]).?;
    try lib.remove(first);
    try t.expect(lib.find("demo", digests[0]) == null);
    // Whoever is still working with it keeps it.
    try t.expectEqualStrings("One", old.manifest("demo").?.object.get("title").?.string);
    try t.expectError(error.PackageDigestMismatch, lib.compose(a, pins, &detail));
    try t.expect(std.mem.startsWith(u8, detail.?, "demo@"));
    try pins.object.put(a, "absent", .{ .string = digests[0] });
    try lib.remove(lib.newest("demo").?);
    try t.expectError(error.MissingPackage, lib.compose(a, pins, &detail));
}

test "view type providers can arrive last and be replaced without disabling the target" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var m = try Modules.init(a, runtime, cache);
    defer m.deinit();
    var why = module_file.Why{};
    // Exercise dependency resolution with declaration-only fixtures. The
    // registry does not inspect executable symbols until requested.
    const editor = try Installed.read(try box(a,
        \\{"abi":49,"name":"plot","title":"Plot","requires":["field","grid"],"editors":{
        \\ "main":{"title":"Plot","target":"field","as":"image","schema":{"type":"object","fields":{}},
        \\ "bindings":{"visible":{"type":"grid/range","instance":"viewport"}}}}}
    ), &why);
    defer editor.release();
    const target = try Installed.read(try box(a,
        \\{"abi":49,"name":"field","title":"Field","formats":{"sample":{}},"projection":"sample",
        \\ "schema":{"type":"object","fields":{}}}
    ), &why);
    defer target.release();
    const provider = try Installed.read(try box(a,
        \\{"abi":49,"name":"grid","title":"Grid","viewTypes":{"range":{"type":"object","fields":{}}}}
    ), &why);
    defer provider.release();
    const changed = try Installed.read(try box(a,
        \\{"abi":49,"name":"grid","title":"Changed","viewTypes":{"point":{"type":"object","fields":{}}}}
    ), &why);
    defer changed.release();
    try m.add(editor);
    try m.add(target);
    try t.expectError(error.MissingDependency, m.require("plot"));
    try m.add(provider);
    try m.require("plot");
    try t.expectEqual(1, (try m.editorsFor(a, "field")).array.items.len);
    try m.swap(changed);
    try t.expectError(error.UnknownViewType, m.require("plot"));
    try t.expectEqualStrings("plot: editors.main.bindings.visible.type → grid/range", m.diagnostic);
    try m.require("field");
    try t.expectEqual(0, (try m.editorsFor(a, "field")).array.items.len);
    try m.swap(provider);
    try m.require("plot");
    try t.expectEqual(1, (try m.editorsFor(a, "field")).array.items.len);
}

test "wanted versions work together, and one that does not fit them says so in use" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    const compiler = try module_file.Compiler.create(runtime);
    defer compiler.release();
    var items: [4]*Installed = undefined;
    // good plays what base 1 makes. bad collides with it. base 2 makes something else.
    for ([_]Str{
        \\{"abi":49,"name":"base","title":"Base","formats":{"base.v":{}}}
        ,
        \\{"abi":49,"name":"good","title":"Good","requires":["base"],"player":{"for":"base.v","as":"value"}}
        ,
        \\{"abi":49,"name":"bad","title":"Bad","formats":{"base.v":{}}}
        ,
        \\{"abi":49,"name":"base","title":"Base again","formats":{"base.w":{}}}
        ,
    }, &items) |raw, *item| {
        var why: module_file.Why = .{};
        item.* = try Installed.read(try box(a, raw), &why);
    }
    defer for (items) |item| item.release();
    var diagnostic: Str = "";
    var set = try Modules.compose(a, compiler, cache, items[0..1], items[1..], &diagnostic);
    defer set.deinit();
    try t.expectEqualStrings("Base", set.manifest("base").?.object.get("title").?.string);
    try t.expect(set.manifest("good") != null and set.manifest("bad") == null);
    var other = try Modules.compose(a, compiler, cache, items[3..], items[1..2], &diagnostic);
    defer other.deinit();
    try t.expectEqualStrings("Base again", other.manifest("base").?.object.get("title").?.string);
    try t.expect(other.manifest("good") != null);
    try t.expectError(error.UnknownFormat, other.require("good"));
    try t.expect(std.mem.startsWith(u8, other.diagnostic, "good: "));
    try other.require("base");
    // Its counterpart arrives, and it works again.
    try other.swap(items[0]);
    try other.require("good");
    try t.expectError(error.DuplicateFormat, Modules.compose(a, compiler, cache, &.{ items[0], items[2] }, &.{}, &diagnostic));
    try t.expect(std.mem.startsWith(u8, diagnostic, "bad: base.v"));
}

fn layoutPackage(a: Allocator, ui: Str, location: *Str) !manifest.Package {
    const base =
        \\{"abi":49,"name":"studio","title":"Studio","formats":{"out":{}},"projection":"out",
        \\ "schema":{"type":"object","fields":{
        \\   "gain":{"type":"number","min":0,"max":1},"mute":{"type":"boolean"},
        \\   "tag":{"type":"string"},"mode":{"type":"string","enum":["a","b"],"default":"a"},
        \\   "count":{"type":"integer"},"points":{"type":"array","items":{"type":"number"}},
        \\   "notes":{"type":"array","identity":true,"items":{"type":"object","fields":{
        \\     "pitch":{"type":"integer","min":0,"max":127}}}}}},
        \\ "actions":{"center":{"title":"Center","args":{"type":"object","fields":{
        \\   "n":{"type":"integer","min":1,"max":2,"default":1}}}}},
        \\ "editors":{"main":{"target":"studio","title":"Editor","as":"image","schema":{"type":"object","fields":{}}}},
        \\ "ui":
    ;
    const raw = try std.mem.concat(a, u8, &.{ base, ui, "}" });
    return manifest.Package.init(a, try manifest.Archive.parse(a, try box(a, raw)), location);
}

test "layout validates declared fields, row identity, controls, actions and canvas ownership" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var location: Str = "";
    _ = try layoutPackage(a,
        \\{"kind":"column","children":[
        \\ {"kind":"group","title":"Main","collapsed":false,"children":[
        \\   {"kind":"row","children":[{"kind":"field","path":"/gain","control":"slider"},
        \\     {"kind":"field","path":"/mute","control":"toggle"}]}]},
        \\ {"kind":"field","path":"/mode","control":"segments"},
        \\ {"kind":"field","path":"/mode","control":"menu"},
        \\ {"kind":"field","path":"/tag","control":"text"},
        \\ {"kind":"field","path":"/points/0","control":"number"},
        \\ {"kind":"list","path":"/notes"},
        \\ {"kind":"field","path":"/notes/@/pitch","control":"knob"},
        \\ {"kind":"field","path":"/notes/@n1/pitch"},
        \\ {"kind":"action","name":"center"},{"kind":"action","name":"center","args":{"n":2}},
        \\ {"kind":"canvas","editor":"studio/main","height":48},
        \\ {"kind":"canvas","editor":"studio/main","height":1024}]}
    , &location);
    const Case = struct { Str, anyerror, Str };
    const cases = [_]Case{
        .{ "{\"kind\":\"unknown\"}", error.UnknownUiKind, "ui.kind" },
        .{ "{\"kind\":\"group\",\"title\":\"  \",\"children\":[]}", error.EmptyTitle, "ui.title" },
        .{ "{\"kind\":\"group\",\"title\":\"T\",\"collapsed\":1}", error.ExpectedBoolean, "ui.collapsed" },
        .{ "{\"kind\":\"row\",\"children\":[]}", error.EmptyUiChildren, "ui.children" },
        .{ "{\"kind\":\"column\",\"children\":[{\"kind\":\"field\",\"path\":\"/missing\"}]}", error.UnknownUiField, "ui.children[0].path" },
        .{ "{\"kind\":\"field\",\"path\":\"/gain\",\"value\":1}", error.UnknownUiProperty, "ui.value" },
        .{ "{\"kind\":\"field\",\"path\":\"/gain\",\"control\":\"meter\"}", error.UnknownUiControl, "ui.control" },
        .{ "{\"kind\":\"field\",\"path\":\"/mode\",\"control\":\"toggle\"}", error.UiControlTypeMismatch, "ui.control" },
        .{ "{\"kind\":\"field\",\"path\":\"/tag\",\"control\":\"segments\"}", error.UiControlTypeMismatch, "ui.control" },
        .{ "{\"kind\":\"field\",\"path\":\"/count\",\"control\":\"slider\"}", error.UiControlNeedsBounds, "ui.control" },
        .{ "{\"kind\":\"field\",\"path\":\"/notes/0/pitch\"}", error.InvalidUiRow, "ui.path" },
        .{ "{\"kind\":\"field\",\"path\":\"/points/@\"}", error.InvalidUiRow, "ui.path" },
        .{ "{\"kind\":\"list\",\"path\":\"/points\"}", error.UiListNeedsIdentity, "ui.path" },
        .{ "{\"kind\":\"action\",\"name\":\"other\"}", error.UnknownAction, "ui.name" },
        .{ "{\"kind\":\"action\",\"name\":\"center\",\"args\":{\"n\":3}}", error.AboveMaximum, "ui.args" },
        .{ "{\"kind\":\"action\",\"name\":\"center\",\"args\":{\"bad\":1}}", error.UnknownField, "ui.args" },
        .{ "{\"kind\":\"canvas\",\"height\":47,\"editor\":\"studio/main\"}", error.InvalidCanvasHeight, "ui.height" },
        .{ "{\"kind\":\"canvas\",\"height\":1025,\"editor\":\"studio/main\"}", error.InvalidCanvasHeight, "ui.height" },
        .{ "{\"kind\":\"canvas\",\"height\":120,\"editor\":\"studio/missing\"}", error.InvalidCanvasEditor, "ui.editor" },
        .{ "{\"kind\":\"canvas\",\"height\":120,\"editor\":\"other/main\"}", error.InvalidCanvasEditor, "ui.editor" },
    };
    for (cases) |case| {
        try t.expectError(case[1], layoutPackage(a, case[0], &location));
        try t.expect(std.mem.startsWith(u8, location, case[2]));
    }
}

fn withCode(a: Allocator, raw: Str, code: Str) !Str {
    const encoder = std.base64.standard.Encoder;
    const encoded = try a.alloc(u8, encoder.calcSize(code.len));
    return std.json.Stringify.valueAlloc(a, .{
        .manifest = raw,
        .bitcode = encoder.encode(encoded, code),
        .sha256 = &std.fmt.bytesToHex(manifest.bodyDigest(raw, code), .lower),
    }, .{});
}

fn sample(a: Allocator, folder: Str, name: Str) !Str {
    const path = try a.print("{s}/{s}.cti", .{ folder, name });
    return std.Io.Dir.cwd().readFileAlloc(t.io, path, a, .unlimited);
}

test "capability entries follow the format version and reject missing or incompatible exports" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var m = try Modules.init(a, runtime, cache);
    defer m.deinit();

    // Reuse the same bitcode. ct_draw has three pointer arguments and
    // ct_render has two. No test needs to execute a mismatched prototype.
    const dial = try manifest.Archive.parse(a, try sample(a, dir, "demo.dial"));
    const implementation = try withCode(a,
        \\{"abi":49,"name":"demo.impl","title":"Impl","requires":["demo.api","demo.scale"],"link":["demo.scale"],
        \\ "implements":{"demo.run":{"args":{"type":"object","fields":{}}}}}
    , dial.code);
    const correct = try box(a,
        \\{"abi":49,"name":"demo.api","title":"API","formats":{"demo.run":{"entry":"ct_draw"}}}
    );
    const wrong = try box(a,
        \\{"abi":49,"name":"demo.api","title":"API","formats":{"demo.run":{"entry":"ct_render"}}}
    );
    const missing = try box(a,
        \\{"abi":49,"name":"demo.api","title":"API","formats":{"demo.run":{"entry":"no_such_entry"}}}
    );
    try installFile(&m, dir, "demo.scale");
    _ = try m.install(implementation);
    try t.expectError(error.MissingDependency, m.require("demo.impl"));
    try t.expectError(error.MissingSymbol, m.install(missing));
    try t.expectEqualStrings("demo.impl: no_such_entry", m.diagnostic);
    try t.expectError(error.InvalidCapabilitySignature, m.install(wrong));
    try t.expectEqualStrings("demo.impl: ct_render", m.diagnostic);
    try t.expect(m.format("demo.run") == null);
    _ = try m.install(correct);
    _ = try m.symbol("demo.impl", "ct_draw");

    var why: module_file.Why = .{};
    const next = try Installed.read(wrong, &why);
    defer next.release();
    try m.swap(next);
    try t.expectError(error.InvalidCapabilitySignature, m.require("demo.impl"));
    m.drop("demo.impl");
    try t.expectError(error.InvalidCapabilitySignature, m.install(implementation));
    try t.expect(m.manifest("demo.impl") == null);
    m.drop("demo.api");
    _ = try m.install(correct);
    _ = try m.install(implementation);
    try m.require("demo.impl");
}

test "third-party providers can arrive first, are ordered by preference, and disappear on removal" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const root = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, root) catch @panic("test package cleanup failed");
    var m = try Modules.init(a, runtime, root);
    defer m.deinit();
    const rows = try sample(a, dir, "demo.rows");
    const code = (try manifest.Archive.parse(a, rows)).code;
    const other = try withCode(a,
        \\{"abi":49,"name":"third","title":"Third","requires":["demo.rows"],"editors":{
        \\ "desk":{"title":"Desk","target":"demo.rows","as":"image","schema":{"type":"object","fields":{}}},
        \\ "best":{"title":"Best","target":"demo.rows","as":"image","primary":true,
        \\ "schema":{"type":"object","fields":{"selected":{"type":"local","target":"/rows"}}}}}}
    , code);
    _ = try m.install(other);
    try t.expectEqual(0, (try m.editorsFor(a, "demo.rows")).array.items.len);
    _ = try m.install(rows);
    const entries = (try m.list(a)).array.items;
    try t.expectEqual(2, entries.len);
    try t.expectEqualStrings("demo.rows", entries[0].object.get("name").?.string);
    try t.expectEqualStrings("third", entries[1].object.get("name").?.string);
    const choices = (try m.editorsFor(a, "demo.rows")).array.items;
    try t.expectEqual(3, choices.len);
    try t.expectEqualStrings("third/best", choices[0].string);
    try t.expectEqualStrings("demo.rows/main", choices[1].string);
    try t.expectEqualStrings("third/desk", choices[2].string);
    const bad = try withCode(a,
        \\{"abi":49,"name":"foreign","title":"Unrelated","requires":["demo.rows"],"editors":{
        \\ "other":{"title":"Wrong","target":"demo.rows","as":"image","schema":{
        \\ "type":"object","fields":{"selected":{"type":"local","target":"/nonexistent"}}}}}}
    , code);
    try t.expectError(error.MissingField, m.install(bad));
    try t.expect(std.mem.startsWith(u8, m.diagnostic, "foreign: editors.other"));
    try t.expect(m.manifest("foreign") == null);
    const invalid_ui = try box(a,
        \\{"abi":49,"name":"bad","title":"Invalid","projection":"out","schema":{"type":"object","fields":{}},
        \\ "ui":{"kind":"group","title":"G","children":[{"kind":"field","path":"/typo"}]}}
    );
    try t.expectError(error.UnknownUiField, m.install(invalid_ui));
    try t.expect(std.mem.startsWith(u8, m.diagnostic, "bad: ui.children[0].path (/typo)"));
    m.drop("third");
    try t.expectEqual(1, (try m.editorsFor(a, "demo.rows")).array.items.len);
    try t.expect(m.manifest("third") == null);
    try m.require("demo.rows");
    _ = try m.install(other);
    m.drop("demo.rows");
    try t.expect(m.format("demo.total") == null);
    try t.expectEqual(0, (try m.editorsFor(a, "demo.rows")).array.items.len);
    _ = try m.install(rows);
    try t.expectEqual(3, (try m.editorsFor(a, "demo.rows")).array.items.len);
}

test "a worker retains a digest-checked package closure across uninstall and owner teardown" {
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const root = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, root) catch @panic("test package cleanup failed");
    var worker: Modules = undefined;
    var started = false;
    defer if (started) worker.deinit();
    {
        var session = std.heap.ArenaAllocator.init(t.allocator);
        defer session.deinit();
        const owner = session.allocator();
        var m = try Modules.init(owner, runtime, root);
        defer m.deinit();
        for ([_]Str{ "demo.scale", "demo.dial", "demo.readout" }) |name| {
            _ = try m.install(try sample(owner, dir, name));
        }
        try m.require("demo.readout");
        _ = try m.symbol("demo.dial", "ct_render");
        var pinned = std.json.Value{ .object = .empty };
        try pinned.object.put(owner, "demo.dial", .{ .string = "wrong" });
        try t.expectError(error.PackageDigestMismatch, m.snapshot(a, pinned));
        try pinned.object.put(owner, "demo.dial", .{ .string = m.digest("demo.dial").? });
        try t.expectError(error.MissingDependency, m.snapshot(a, pinned));
        try pinned.object.put(owner, "demo.scale", .{ .string = m.digest("demo.scale").? });
        worker = try m.snapshot(a, pinned);
        started = true;
        try t.expect(worker.manifest("demo.readout") == null);
        try t.expectError(error.ReadOnlyModules, worker.add(m.installed("demo.scale").?));
        m.drop("demo.scale");
        try t.expectError(error.MissingDependency, m.require("demo.readout"));
        try t.expectError(error.MissingDependency, m.symbol("demo.dial", "ct_render"));
        _ = try m.install(try sample(owner, dir, "demo.scale"));
        _ = try m.symbol("demo.dial", "ct_render");
    }
    _ = try worker.symbol("demo.dial", "ct_render");
    const scale: *const fn (f64, f64) callconv(.c) f64 = @ptrCast(@alignCast(try worker.symbol("demo.scale", "dial_scale")));
    try t.expectEqual(@as(f64, 25), scale(0.25, 100));
}

test "attachment leases belong to actual readers and survive the uninstall race" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var why: module_file.Why = .{};
    const item = try Installed.read(try box(a,
        \\{"abi":49,"name":"sample","title":"Sample"}
    ), &why);
    defer item.release();
    item.files = &.{ "piano/A4", "piano/A5" };
    item.folder = "/samples";
    // No native code is invoked here, so no LLVM installation is needed.
    var compiler = module_file.Compiler{ .value = undefined };
    var owner = try Modules.empty(a, &compiler, ".");
    defer owner.deinit();
    try owner.add(item);
    var detached = try owner.fork(a);
    defer detached.deinit();
    var earlier = try owner.fork(a);
    defer earlier.deinit();
    var left = module_file.OpenFiles{};
    var right = module_file.OpenFiles{};
    try t.expect(try left.get(a, &detached, "sample", "piano/missing") == null);
    try item.reserveRemoval();
    item.cancelRemoval();
    try t.expectEqualStrings("/samples/files/piano", (try left.get(a, &detached, "sample", "piano")).?);
    try t.expectEqualStrings("/samples/files/piano/A4", (try left.get(a, &detached, "sample", "piano/A4")).?);
    try t.expectEqual(@as(usize, 1), item.file_leases.load(.acquire));
    _ = try right.get(a, &earlier, "sample", "piano/A5");
    try t.expectError(error.PackageInUse, item.reserveRemoval());
    left.deinit();
    try t.expectError(error.PackageInUse, item.reserveRemoval());
    right.deinit();
    try item.reserveRemoval();
    // Even a reinstallation under the very same name and path cannot
    // silently give the old reader the new instance.
    owner.drop("sample");
    const next = try Installed.read(try box(a,
        \\{"abi":49,"name":"sample","title":"New sample"}
    ), &why);
    defer next.release();
    next.files = item.files;
    next.folder = item.folder;
    try owner.add(next);
    try t.expect(!detached.validFor(&owner));
    try t.expectError(error.StaleInput, left.get(a, &detached, "sample", "piano/A5"));
    try t.expectEqualStrings("/samples/files/piano/A4", (try right.get(a, &owner, "sample", "piano/A4")).?);
    right.deinit();
    try next.reserveRemoval();
}

test "unused declared attachments do not invalidate a worker, an observed absence does" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var compiler = module_file.Compiler{ .value = undefined };
    var owner = try Modules.empty(a, &compiler, ".");
    defer owner.deinit();
    var why: module_file.Why = .{};
    const observer = try Installed.read(try box(a,
        \\{"abi":49,"name":"read","title":"Read","data":["sample"]}
    ), &why);
    defer observer.release();
    try owner.add(observer);
    var unused = try owner.fork(a);
    defer unused.deinit();
    try unused.require("read");
    var missing = try owner.fork(a);
    defer missing.deinit();
    try missing.require("read");
    var files = module_file.OpenFiles{};
    defer files.deinit();
    try t.expect(try files.get(a, &missing, "sample", "A4") == null);
    const data = try Installed.read(try box(a,
        \\{"abi":49,"name":"sample","title":"Sample"}
    ), &why);
    defer data.release();
    try owner.add(data);
    try t.expect(unused.validFor(&owner));
    try t.expect(!missing.validFor(&owner));
}

const instances = @import("../execution/instances.zig");
const Memory = @import("../execution/memory.zig").Memory;

const Table = struct {
    builds: usize = 0,
    drops: usize = 0,
    gate: ?*std.Io.Mutex = null,
    blocked: bool = false,

    fn create(raw: ?*anyopaque, _: *Memory) callconv(.c) ?*anyopaque {
        const self: *Table = @ptrCast(@alignCast(raw.?));
        self.builds += 1;
        return self;
    }

    fn destroy(raw: ?*anyopaque, _: *Memory) callconv(.c) void {
        const self: *Table = @ptrCast(@alignCast(raw.?));
        self.drops += 1;
        if (self.gate) |gate| {
            if (gate.tryLock()) gate.unlock(t.io) else self.blocked = true;
        }
    }

    fn borrow(self: *Table, m: *Modules, caller: Str, provider: ?Str) !instances.Lease {
        _ = try m.symbol(caller, "ct_render");
        const owner = m.callScope(caller).provider(provider) orelse return error.NoProvider;
        return instances.acquire(.{
            .provider = owner.name,
            .digest = &owner.digest,
            .packages = owner.packages,
            .kind = "table",
            .key = "same",
        }, owner.pin, self, create, destroy) orelse error.NoLease;
    }

    fn warm(self: *Table, m: *Modules, caller: Str, provider: ?Str) !void {
        const lease = try self.borrow(m, caller, provider);
        defer lease.release();
        try t.expectEqual(@as(*anyopaque, self), lease.object);
        try t.expectEqual(1, self.builds);
    }
};

test "call scopes separate declaration identity from native code across mixed edges and removal" {
    const bridge = @import("../execution/bridge.zig");
    const CT = @import("../execution/bridge/abi.zig").CT;
    const CTV = @import("../execution/bridge/frame.zig").CTV;
    const V = std.json.Value;
    const Fixture = struct {
        table: Table = .{},
        fault: enum { none, leap, link, no_binding, provider } = .none,
        status: u32 = 999,
        seen: usize = 0,

        fn read(_: *anyopaque, _: i64, _: V) anyerror!V {
            return error.UnexpectedRead;
        }
        fn file(raw: *anyopaque, caller: Str, name: Str, _: Str) anyerror!?[:0]const u8 {
            const self: *@This() = @ptrCast(@alignCast(raw));
            try t.expectEqualStrings("", name);
            try t.expectEqualStrings("demo.scale", caller);
            self.seen += 1;
            return "scale";
        }
        fn nested(ct: *CT, input: CTV) callconv(.c) CTV {
            const self: *@This() = @ptrCast(@alignCast(ct.user.frame.ctx.user));
            var target: ?*CT = ct;
            var object: ?*anyopaque = null;
            switch (self.fault) {
                .none => {},
                .leap => _ = ct.symbol(ct, "demo.scale", "dial_scale", &target),
                .link => _ = ct.linked(ct, "demo.dial"),
                .no_binding => _ = ct.symbol(ct, "demo.dial", "ct_render", null),
                .provider => _ = ct.acquireInstance(ct, "demo.scale", "test", null, 0, 0, 0, &self.table, Table.create, Table.destroy, null, &object, &self.status),
            }
            if (self.fault != .none) return input; // An ignored error must still reject the call.
            _ = ct.symbol(ct, "demo.dial", "ct_render", &target) orelse return null;
            const dial = target orelse return null;
            const leaf = dial.linked(dial, "demo.scale") orelse return null;
            if (leaf != dial.linked(dial, "demo.scale") or leaf == dial or leaf.memory != ct.memory or
                leaf.request != ct.request or leaf.state != ct.state) return ct.fail(ct, "different frame");
            // No separate image for this leaf has been loaded yet.
            _ = leaf.acquireInstance(leaf, null, "test", null, 0, 0, 0, &self.table, Table.create, Table.destroy, null, &object, &self.status) orelse return null;
            const original = object;
            const fn_ptr = leaf.symbol(leaf, "demo.scale", "dial_scale", &target) orelse return null;
            const dynamic = target orelse return null;
            if (dynamic == leaf or dynamic == dial) return ct.fail(ct, "wrong containing image");
            const calc: *const fn (f64, f64) callconv(.c) f64 = @ptrCast(@alignCast(fn_ptr));
            if (calc(25, 4) != 100) return ct.fail(ct, "wrong symbol");
            const token = dynamic.acquireInstance(dynamic, null, "test", null, 0, 0, 0, &self.table, Table.create, Table.destroy, null, &object, &self.status) orelse return null;
            if (original != object) return ct.fail(ct, "lost shared provider");
            ct.releaseInstance(ct, token);
            if (leaf.file(leaf, null, "test") == null or dynamic.fileDigest(dynamic, null, "test") == null)
                return ct.fail(ct, "lost file scope");
            return if (ct.user.frame.entry == .ct_locate) ct.array(ct) else input;
        }
    };
    const runtime = try env("CUTRANS_TEST_LLVM");
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const cache = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, cache) catch @panic("test cache cleanup failed");
    var m = try Modules.init(a, runtime, cache);
    defer m.deinit();
    for ([_]Str{ "demo.scale", "demo.dial", "demo.readout" }) |name| try installFile(&m, dir, name);
    _ = try m.symbol("demo.readout", "ct_render");
    var probe = Fixture{};
    instances.open();
    defer instances.close();
    var ctx = bridge.Context{
        .scope = m.callScope("demo.readout"),
        .read = Fixture.read,
        .user = &probe,
        .file = Fixture.file,
        .file_digest = Fixture.file,
    };
    const empty = V{ .object = .empty };
    for ([_]@TypeOf(probe.fault){ .leap, .link, .no_binding, .provider }) |fault| {
        probe.fault = fault;
        try t.expectError(if (fault == .no_binding) error.MissingBoundCall else error.UndeclaredDependency, bridge.invoke(a, ctx, @ptrCast(&Fixture.nested), "ct_render", empty, empty, null, empty));
    }
    try t.expectEqual(@backingInt(instances.Status.invalid), probe.status);
    try t.expectEqual(0, probe.table.builds);
    probe.fault = .none;
    var load_lock: std.c.pthread_mutex_t = .{};
    for ([_]Str{ "ct_render", "ct_service", "ct_locate" }) |entry| {
        if (std.mem.eql(u8, entry, "ct_service")) ctx.scope.?.load_lock = &load_lock;
        _ = try bridge.invoke(a, ctx, @ptrCast(&Fixture.nested), entry, empty, empty, null, empty);
        try t.expectEqual(0, instances.stats().leases);
        try t.expectEqual(1, probe.table.builds);
        try t.expectEqual(@backingInt(instances.Status.ok), probe.status);
    }
    try t.expectEqual(6, probe.seen);

    const Image = @import("modules_runtime.zig").Image;
    const outer: *Image = @ptrCast(@alignCast(ctx.scope.?.provider(null).?.pin.context));
    const actual: *Image = @ptrCast(@alignCast(m.callScope("demo.dial").provider(null).?.pin.context));
    try t.expectEqual(1, outer.refs.load(.acquire)); // No extra pin held by the instance.
    m.drop("demo.scale");
    try t.expectEqual(1, actual.refs.load(.acquire));
    try t.expectEqual(1, actual.imports.items[0].refs.load(.acquire));
    try t.expectEqual(0, probe.table.drops);
    try t.expectEqual(1, instances.trim());
    try t.expectEqual(1, probe.table.drops);
}

// Same manifest and bitcode, a different installation due solely to a file.
fn scaleWithAttachment(a: Allocator, home: Str, dir: Str, original: Str) !Str {
    const sha = @import("../environment/assets.zig").digest;
    const folder = try a.print("{s}/other", .{home});
    const archive = try sample(a, dir, "demo.scale");
    const data = "attached";
    const note = try std.json.Stringify.valueAlloc(a, .{
        .name = "demo.scale",
        .release = 2,
        .digest = &sha(try std.mem.concat(a, u8, &.{ original, &sha(data) })),
        .requires = [_]Str{},
        .files = .{
            .{ .path = "demo.scale.cti", .size = archive.len, .sha256 = &sha(archive) },
            .{ .path = "files/sample", .size = data.len, .sha256 = &sha(data) },
        },
    }, .{});
    const cwd = std.Io.Dir.cwd();
    try cwd.createDirPath(t.io, try a.print("{s}/files", .{folder}));
    for ([_]Str{ "demo.scale.cti", "files/sample", "package.json" }, [_]Str{ archive, data, note }) |name, bytes|
        try cwd.writeFile(t.io, .{ .sub_path = try a.print("{s}/{s}", .{ folder, name }), .data = bytes });
    return folder;
}

test "uninstall retires exact provider and transitive receipt versions across spaces outside the gate" {
    const host = @import("../session.zig");
    const j = host.j;
    const dir = try env("CUTRANS_TEST_MODULES_DIR");
    const runtime = try env("CUTRANS_TEST_LLVM");
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const home = try testCache(a);
    defer std.Io.Dir.cwd().deleteTree(t.io, home) catch @panic("test package cleanup failed");
    var session = try host.Session.init(t.io, a, home, runtime);
    defer session.deinit();
    var gate: std.Io.Mutex = .init;
    session.gate = &gate;
    gate.lockUncancelable(t.io);
    defer gate.unlock(t.io);
    var detail: ?Str = null;
    const scale = try a.print("{s}/demo.scale.cti", .{dir});
    _ = try session.install(a, scale);
    const original = session.library.newest("demo.scale").?.retain();
    defer original.release();
    _ = try session.install(a, try scaleWithAttachment(a, home, dir, original.digest()));
    const other = session.library.newest("demo.scale").?;
    try t.expectEqual(original.pkg.source.digest, other.pkg.source.digest);
    try t.expect(!j.eq(original.digest(), other.digest()));
    for ([_]Str{ "demo.dial", "demo.readout", "demo.rows" }) |name|
        _ = try session.install(a, try a.print("{s}/{s}.cti", .{ dir, name }));

    const left = try j.str(try session.blank(a, &detail), "space");
    const right = try j.str(try session.blank(a, &detail), "space");
    try session.use(left, original);
    const old = session.modulesOf(left);
    const new = session.modulesOf(right);
    var worker = try old.fork(a);
    defer worker.deinit();

    // readout -> dial -> scale. Both callers of dial share the library
    // instance. Only readout's own table belongs to the readout package.
    var old_scale = Table{ .gate = &gate };
    var old_dial = Table{ .gate = &gate };
    var old_readout = Table{};
    var new_scale = Table{};
    var new_dial = Table{};
    var new_readout = Table{};
    var rows = Table{};
    try old_scale.warm(old, "demo.dial", "demo.scale");
    try old_dial.warm(old, "demo.readout", "demo.dial");
    try old_dial.warm(old, "demo.dial", null);
    try new_scale.warm(new, "demo.dial", "demo.scale");
    try new_dial.warm(new, "demo.readout", "demo.dial");
    try new_readout.warm(new, "demo.readout", null);
    try rows.warm(old, "demo.rows", null);
    try rows.warm(new, "demo.rows", null);
    const first = try old_readout.borrow(old, "demo.readout", null);
    const second = try old_readout.borrow(&worker, "demo.readout", null);
    try t.expectEqual(1, old_readout.builds);
    try t.expectEqual(first.object, second.object);

    const remove = try j.obj(a, .{ .plugin = j.string("demo.scale"), .digest = j.string(original.digest()[0..8]) });
    _ = try session.uninstall(a, remove, &detail);
    try t.expectEqual(1, old_scale.drops);
    try t.expectEqual(1, old_dial.drops);
    try t.expect(!old_scale.blocked and !old_dial.blocked);
    try t.expectEqual(0, old_readout.drops);
    try t.expectError(error.NoLease, old_readout.borrow(&worker, "demo.readout", null));
    try new_readout.warm(old, "demo.readout", null);
    try new_dial.warm(new, "demo.dial", null);
    try new_scale.warm(new, "demo.dial", "demo.scale");
    try rows.warm(old, "demo.rows", null);

    // Reinstall the same bytes while old leases are outstanding. An old
    // snapshot cannot take a new lease against the fresh installation.
    _ = try session.install(a, scale);
    try session.use(left, session.library.find("demo.scale", original.digest()).?);
    try session.use(right, other);
    var reinstalled = Table{};
    try reinstalled.warm(old, "demo.readout", null);
    try t.expectError(error.NoLease, old_readout.borrow(&worker, "demo.readout", null));
    first.release();
    try t.expectEqual(0, old_readout.drops);
    second.release();
    try t.expectEqual(1, old_readout.drops);
    try reinstalled.warm(old, "demo.readout", null);

    // Removing the consumer cannot evict the provider it called.
    _ = try session.uninstall(a, try j.obj(a, .{ .plugin = j.string("demo.readout") }), &detail);
    try t.expectEqual(1, reinstalled.drops);
    try t.expectEqual(1, new_readout.drops);
    try new_dial.warm(new, "demo.dial", null);
    try rows.warm(new, "demo.rows", null);
    const all = try j.obj(a, .{ .plugin = j.string("demo.scale") });
    var reinstalled_dial = Table{ .gate = &gate };
    try reinstalled_dial.warm(old, "demo.dial", null);
    // A busy attachment blocks the entire selection before any removal.
    try other.reserveRemoval();
    try t.expectError(error.PackageInUse, session.uninstall(a, all, &detail));
    other.cancelRemoval();
    try reinstalled_dial.warm(old, "demo.dial", null);
    try new_dial.warm(new, "demo.dial", null);

    // Fail only the second receipt deletion. Finish retiring the first
    // version and reopen admission for the one still in the library.
    const cwd = std.Io.Dir.cwd();
    const receipt = try a.print("{s}/package.json", .{other.folder});
    const saved = try a.print("{s}/held", .{home});
    try cwd.renamePreserve(receipt, cwd, saved, t.io);
    try t.expectError(error.FileNotFound, session.uninstall(a, all, &detail));
    try cwd.renamePreserve(saved, cwd, receipt, t.io);
    try t.expectEqual(1, reinstalled_dial.drops);
    try t.expect(!reinstalled_dial.blocked);
    try t.expectEqual(1, session.library.all("demo.scale").len);
    try new_dial.warm(new, "demo.dial", null);
    try new_scale.warm(new, "demo.dial", "demo.scale");
    _ = try session.uninstall(a, all, &detail);
    try t.expectEqual(1, new_dial.drops);
    try t.expectEqual(1, new_scale.drops);
    try rows.warm(old, "demo.rows", null);
}

test "resolved version set deduplicates a diamond and excludes optional data" {
    var arena = std.heap.ArenaAllocator.init(t.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var compiler = module_file.Compiler{ .value = undefined };
    var m = try Modules.empty(a, &compiler, ".");
    defer m.deinit();
    var why: module_file.Why = .{};
    for ([_]Str{
        \\{"abi":49,"name":"top","title":"Top","requires":["left","right"],"data":["unused"]}
        ,
        \\{"abi":49,"name":"left","title":"Left","requires":["leaf"]}
        ,
        \\{"abi":49,"name":"right","title":"Right","requires":["leaf"]}
        ,
        \\{"abi":49,"name":"leaf","title":"Leaf"}
        ,
        \\{"abi":49,"name":"unused","title":"Optional data"}
        ,
    }) |raw| {
        const item = try Installed.read(try box(a, raw), &why);
        defer item.release();
        try m.add(item);
    }
    {
        // Editor and service probes borrow the registry, but their allocator
        // is released as soon as the query completes.
        var query = std.heap.ArenaAllocator.init(t.allocator);
        defer query.deinit();
        var probe = m;
        probe.a = query.allocator();
        try probe.require("top");
    }
    const top = m.packages.get("top").?;
    try t.expectEqual(4, top.versions.count());
    for ([_]Str{ "top", "left", "right", "leaf" }) |name| {
        const item = m.installed(name).?;
        try t.expectEqual(item.pkg.sha256, top.versions.get(item).?);
    }
    try t.expect(!top.versions.contains(m.installed("unused").?));
    m.drop("leaf");
    try t.expectEqual(0, top.versions.count());
    try t.expectError(error.MissingDependency, m.require("top"));
}
