#include "Workspace.h"

static CTV error(CT *c, CTV reply, CTV out, int code, const char *msg) {
    CTV e=c->object(c);
    ct_ui_number(c,e,"code",code);
    ct_ui_text(c,e,"message",msg);
    c->put(c,reply,"error",e);
    c->put(c,out,"reply",reply);
    return out;
}

CTV ct_service(CT *c, CTV in) {
    CTV p=c->get(in,"packet"),id=c->get(p,"id"),out=c->object(c),reply=c->object(c);
    ct_ui_text(c,reply,"jsonrpc","2.0");
    c->put(c,reply,"id",id ? id : c->get(in,"nullValue"));
    if (c->get(in,"error")) return error(c,reply,out,-32700,"Parse error");
    const char *method=c->text(c->get(p,"method")), *version=c->text(c->get(p,"jsonrpc"));
    if (!method || !version || strcmp(version,"2.0")) return error(c,reply,out,-32600,"Invalid request");
    if (!id) {
        c->put(c,out,"silent",c->boolean(c,1));
        return out;
    }
    CTV params=c->get(p,"params");
    if (!strcmp(method,"tools/list")) {
        c->put(c,out,"catalog",c->boolean(c,1));
        return out;
    }
    if (!strcmp(method,"tools/call")) {
        CTV op=c->get(params,"name"),args=c->get(params,"arguments");
        if (c->kind(op)!=CT_STRING || (args && c->kind(args)!=CT_OBJECT))
            return error(c,reply,out,-32602,"Invalid params");
        c->put(c,out,"op",op);
        c->put(c,out,"args",args ? args : c->object(c));
        c->put(c,out,"media",c->boolean(c,1));
        return out;
    }
    CTV result=c->object(c);
    if (!strcmp(method,"initialize")) {
        CTV caps=c->object(c),info=c->object(c);
        ct_ui_text(c,info,"name","pass.mcp");
        ct_ui_text(c,info,"version","1.0");
        ct_ui_text(c,result,"protocolVersion","2025-11-25");
        c->put(c,caps,"tools",c->object(c));
        c->put(c,result,"capabilities",caps);
        c->put(c,result,"serverInfo",info);
    } else if (strcmp(method,"ping")) return error(c,reply,out,-32601,"Method not found");
    c->put(c,reply,"result",result);
    c->put(c,out,"reply",reply);
    return out;
}
