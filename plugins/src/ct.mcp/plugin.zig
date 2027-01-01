//! Stateless JSON-RPC adaptation. The runtime owns connections, the tool
//! catalogue, command execution and streaming of media blocks.
const std = @import("std");
const ct = @import("cutrans");
const Call = ct.Call;
const Value = ct.Value;

fn item(c: Call, key: ct.String, value: Value) Value {
    const out = c.object() orelse return null;
    c.put(out, key, value orelse return null);
    return out;
}

fn reply(c: Call, id: Value, key: ct.String, value: Value) Value {
    const packet = item(c, "jsonrpc", c.str("2.0")) orelse return null;
    c.put(packet, "id", id);
    c.put(packet, key, value orelse return null);
    return item(c, "reply", packet);
}

fn fault(c: Call, id: Value, code: i32, message: ct.String) Value {
    const problem = item(c, "code", c.num(@floatFromInt(code))) orelse return null;
    if (!c.putText(problem, "message", message)) return null;
    return reply(c, id, "error", problem);
}

fn initialize(c: Call, id: Value, params: Value) Value {
    const requested = c.text(c.get(params, "protocolVersion")) orelse "";
    const version = if (ct.equal(requested, "2025-03-26") or ct.equal(requested, "2025-06-18"))
        requested
    else
        "2025-11-25";
    const server = item(c, "name", c.str("cutrans")) orelse return null;
    if (!c.putText(server, "version", "0.49.0")) return null;
    const result = item(c, "protocolVersion", c.str(version)) orelse return null;
    c.put(result, "serverInfo", server);
    const tools = item(c, "listChanged", c.boolean(false));
    c.put(result, "capabilities", item(c, "tools", tools) orelse return null);
    return reply(c, id, "result", result);
}

fn validId(c: Call, id: Value) bool {
    return switch (c.kind(id)) {
        ct.abi.CT_STRING => true,
        ct.abi.CT_NUMBER => blk: {
            const n = c.scalar(id);
            break :blk @trunc(n) == n;
        },
        else => false,
    };
}

fn mediaPath(c: Call, paths: Value, keys: []const ct.String) bool {
    const path = c.array() orelse return false;
    for (keys) |key| c.append(path, c.str(key) orelse return false);
    c.append(paths, path);
    return true;
}

fn tool(c: Call, id: Value, params: Value) Value {
    const name = c.get(params, "name");
    const op = c.slice(name) orelse "";
    if (op.len == 0) return fault(c, id, -32602, "Missing tool name");
    const args = c.get(params, "arguments") orelse c.object() orelse return null;
    if (c.kind(args) != ct.abi.CT_OBJECT)
        return fault(c, id, -32602, "Expected tool arguments");
    const command = item(c, "op", name) orelse return null;
    c.put(command, "args", args);
    const transaction = std.mem.eql(u8, op, "transaction") and c.get(args, "target") != null;
    const preview = std.mem.eql(u8, op, "preview");
    if (transaction or preview or std.mem.eql(u8, op, "observe") or std.mem.eql(u8, op, "job.observe") or std.mem.eql(u8, op, "frame.get")) {
        const paths = c.array() orelse return null;
        if (transaction or preview) {
            if (!mediaPath(c, paths, if (transaction) &.{ "sample", "comparison", "original" } else &.{ "comparison", "original" })) return null;
        }
        if (!mediaPath(c, paths, if (transaction) &.{"sample"} else &.{})) return null;
        c.put(command, "media", paths);
    }
    return command;
}

export fn ct_service(raw: *ct.CT, input: Value) Value {
    const c = Call{ .raw = raw };
    const none = c.get(input, "nullValue");
    if (c.text(c.get(input, "error"))) |message| return fault(c, none, -32700, message);
    const packet = c.get(input, "packet");
    if (c.kind(packet) != ct.abi.CT_OBJECT) return fault(c, none, -32600, "Invalid Request");

    const id = c.get(packet, "id");
    if (id != null and !validId(c, id)) return fault(c, none, -32600, "Invalid id");
    const method = c.slice(c.get(packet, "method")) orelse "";
    if (!c.matches(packet, "jsonrpc", "2.0") or method.len == 0)
        return fault(c, id orelse none, -32600, "Invalid Request");
    if (id == null) return item(c, "silent", c.boolean(true));
    if (std.mem.startsWith(u8, method, "notifications/"))
        return fault(c, id, -32600, "Notifications must omit id");

    const params = c.get(packet, "params");
    if (params != null and c.kind(params) != ct.abi.CT_OBJECT)
        return fault(c, id, -32602, "Expected object params");
    if (std.mem.eql(u8, method, "initialize")) return initialize(c, id, params);
    if (std.mem.eql(u8, method, "ping")) return reply(c, id, "result", c.object());
    if (std.mem.eql(u8, method, "tools/list")) return item(c, "catalog", c.boolean(true));
    if (std.mem.eql(u8, method, "tools/call")) return tool(c, id, params);
    return fault(c, id, -32601, "Method not found");
}
