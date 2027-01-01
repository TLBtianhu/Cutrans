#include "Cutrans.h"

static int equals(CT *c, CTV value, const char *name) {
    return c->kind(value) == CT_STRING && !strcmp(c->text(value), name);
}

static CTV field(CT *c, const char *name, CTV value) {
    CTV object = c->object(c);
    c->put(c, object, name, value);
    return object;
}

static CTV answer(CT *c, CTV id, const char *key, CTV body) {
    CTV packet = field(c, "jsonrpc", c->str(c, "2.0"));
    c->put(c, packet, "id", id);
    c->put(c, packet, key, body);
    return field(c, "reply", packet);
}

static CTV reject(CT *c, CTV id, int code, const char *reason) {
    CTV error = field(c, "code", c->num(c, code));
    c->put(c, error, "message", c->str(c, reason));
    return answer(c, id, "error", error);
}

static CTV dispatch(CT *c, CTV operation, CTV args) {
    CTV route = field(c, "op", operation);
    c->put(c, route, "args", args);
    c->put(c, route, "media", c->boolean(c, 1));
    return route;
}

static CTV initialize(CT *c, CTV id, CTV params) {
    if (c->kind(c->get(params, "protocolVersion")) != CT_STRING ||
        c->kind(c->get(params, "capabilities")) != CT_OBJECT ||
        c->kind(c->get(params, "clientInfo")) != CT_OBJECT)
        return reject(c, id, -32602, "Expected protocolVersion, capabilities and clientInfo");
    CTV info = field(c, "name", c->str(c, "sample.desk.mcp"));
    c->put(c, info, "version", c->str(c, "1.0"));
    CTV result = field(c, "serverInfo", info);
    c->put(c, result, "protocolVersion", c->str(c, "2025-11-25"));
    c->put(c, result, "capabilities", field(c, "tools", c->object(c)));
    c->put(c, result, "instructions", c->str(c, "Use view.list then view.attach. For shortcuts request desk/describe."));
    return answer(c, id, "result", result);
}

static CTV describe(CT *c, CTV id) {
    CTV shortcuts = field(c, "desk/observe", c->str(c, "observe"));
    c->put(c, shortcuts, "desk/seek", c->str(c, "view.update with space, observer, viewId, generation and seconds"));
    return answer(c, id, "result", field(c, "methods", shortcuts));
}

static CTV seek(CT *c, CTV id, CTV params) {
    CTV seconds = c->get(params, "seconds");
    if (c->count(params) != 5 || c->kind(seconds) != CT_NUMBER ||
        c->kind(c->get(params, "generation")) != CT_NUMBER ||
        c->kind(c->get(params, "space")) != CT_STRING ||
        c->kind(c->get(params, "observer")) != CT_STRING ||
        c->kind(c->get(params, "viewId")) != CT_STRING)
        return reject(c, id, -32602, "Expected space, observer, viewId, generation and seconds");
    // A shortcut for moving the shared cursor must never retarget the view.
    CTV args = c->clone(c, params);
    c->put(c, args, "seconds", NULL);
    c->put(c, args, "position", field(c, "t", seconds));
    return dispatch(c, c->str(c, "view.update"), args);
}

CTV ct_service(CT *c, CTV input) {
    CTV packet = c->get(input, "packet"), nil = c->get(input, "nullValue");
    if (c->get(input, "error"))
        return reject(c, nil, -32700, "Parse error");
    if (c->kind(packet) != CT_OBJECT)
        return reject(c, nil, -32600, "Expected a JSON-RPC request");

    CTV method = c->get(packet, "method"), id = c->get(packet, "id");
    if (!equals(c, c->get(packet, "jsonrpc"), "2.0") ||
        c->kind(method) != CT_STRING ||
        (id && c->kind(id) != CT_NUMBER && c->kind(id) != CT_STRING))
        return reject(c, nil, -32600, "Invalid request");
    if (!id)
        return field(c, "silent", c->boolean(c, 1));

    CTV params = c->get(packet, "params");
    if (!params) params = c->object(c);
    if (c->kind(params) != CT_OBJECT)
        return reject(c, id, -32602, "Expected named parameters");

    if (equals(c, method, "initialize"))
        return initialize(c, id, params);
    if (equals(c, method, "ping"))
        return answer(c, id, "result", c->object(c));
    if (equals(c, method, "tools/list"))
        return field(c, "catalog", c->boolean(c, 1));
    if (equals(c, method, "tools/call")) {
        CTV name = c->get(params, "name"), args = c->get(params, "arguments");
        if (c->kind(name) != CT_STRING || !*c->text(name) || (args && c->kind(args) != CT_OBJECT))
            return reject(c, id, -32602, "Expected a tool name and optional arguments object");
        return dispatch(c, name, args ? args : c->object(c));
    }
    if (equals(c, method, "desk/describe")) return describe(c, id);
    if (equals(c, method, "desk/seek")) return seek(c, id, params);
    if (equals(c, method, "desk/observe")) return dispatch(c, c->str(c, "observe"), params);
    return reject(c, id, -32601, "Method not found");
}
