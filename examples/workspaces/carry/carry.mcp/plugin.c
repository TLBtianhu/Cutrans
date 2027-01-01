#include "Cutrans.h"

static void put_string(CT *c, CTV obj, const char *key, const char *value) {
    c->put(c, obj, key, c->str(c, value));
}

static CTV flag(CT *c, const char *key) {
    CTV out = c->object(c);
    c->put(c, out, key, c->boolean(c, 1));
    return out;
}

static CTV reply(CT *c, CTV id, CTV result, int code, const char *reason) {
    CTV out = c->object(c), rpc = c->object(c);
    put_string(c, rpc, "jsonrpc", "2.0");
    c->put(c, rpc, "id", id);
    if (code) {
        CTV error = c->object(c);
        c->put(c, error, "code", c->num(c, code));
        put_string(c, error, "message", reason);
        c->put(c, rpc, "error", error);
    } else {
        c->put(c, rpc, "result", result);
    }
    c->put(c, out, "reply", rpc);
    return out;
}

CTV ct_service(CT *c, CTV input) {
    CTV p = c->get(input, "packet"), nil = c->get(input, "nullValue");
    if (c->kind(c->get(input, "error")) == CT_STRING)
        return reply(c, nil, NULL, -32700, "Parse error");
    CTV id = c->get(p, "id"), params = c->get(p, "params");
    const char *method = c->text(c->get(p, "method"));
    const char *version = c->text(c->get(p, "jsonrpc"));
    if (!method || !version || strcmp(version, "2.0") ||
        (id && c->kind(id) != CT_STRING && c->kind(id) != CT_NUMBER))
        return reply(c, nil, NULL, -32600, "Invalid Request");
    if (!id) return flag(c, "silent");
    if (!strcmp(method, "initialize")) {
        CTV result = c->object(c), capabilities = c->object(c), info = c->object(c);
        put_string(c, result, "protocolVersion", "2025-11-25");
        put_string(c, info, "name", "carry.mcp");
        put_string(c, info, "version", "1.0");
        c->put(c, result, "serverInfo", info);
        c->put(c, capabilities, "tools", c->object(c));
        c->put(c, result, "capabilities", capabilities);
        return reply(c, id, result, 0, NULL);
    }
    if (!strcmp(method, "ping")) return reply(c, id, c->object(c), 0, NULL);
    if (!strcmp(method, "tools/list")) return flag(c, "catalog");
    if (!strcmp(method, "tools/call")) {
        CTV name = c->get(params, "name"), args = c->get(params, "arguments");
        if (c->kind(name) != CT_STRING || !*c->text(name) ||
            (args && c->kind(args) != CT_OBJECT))
            return reply(c, id, NULL, -32602, "Invalid params");
        CTV out = flag(c, "media");
        c->put(c, out, "op", name);
        c->put(c, out, "args", args ? args : c->object(c));
        return out;
    }
    return reply(c, id, NULL, -32601, "Method not found");
}
