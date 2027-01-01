#include "Workspace.h"
#include "Frontend.h"
#include <stdio.h>

#define PUT(o,k,v) c->put(c,(o),(k),(v))
#define TEXT(o,k,v) PUT((o),(k),c->str(c,(v)))
#define NUMBER(o,k,v) PUT((o),(k),c->num(c,(v)))
#define FLAG(o,k) PUT((o),(k),c->boolean(c,1))
#define OBJ() c->object(c)
static int eq(const char *a, const char *b) {
    return a && b && !strcmp(a,b);
}
static CTV gui(CT *c, CTV in) {
    int edit=eq(c->text(c->get(in,"route")), "inspector");
    CTV root=ct_ui(c,"row");
    ct_ui_number(c,ct_add(c,root,ct_ui(c,"outline")),"width",230);
    CTV body=ct_add(c,root,ct_ui(c,"column"));
    CTV bar=ct_add(c,body,ct_ui(c,"row"));
    NUMBER(bar,"height",46);
    NUMBER(bar,"gap",8);
    ct_add(c,bar,ct_label(c,"双人校样台"));
    CTV image=ct_add(c,bar,ct_link(c,"tab/stage","校样画面","stage"));
    CTV params=ct_add(c,bar,ct_link(c,"tab/inspector","校准参数","inspector"));
    FLAG((edit ? params : image),"selected");
    if (!c->number(c->get(in,"id"))) ct_add(c,body,ct_ui(c,"empty"));
    else if (!edit) ct_add(c,body,ct_ui(c,"monitor"));
    else {
        CTV properties=ct_add(c,body,ct_ui(c,"properties"));
#ifdef GUI_LAYOUT
        CTV tile=ct_ui(c,"canvas");
        TEXT(tile,"editor","demo.dial/main");
#ifdef HALF_POINT
        NUMBER(tile,"height",128.5);
#else
        NUMBER(tile,"height",128);
#endif
        PUT(properties,"layout",tile);
#else
        (void)properties;
#endif
    }
    CTV result=ct_root(c,root,edit ? "inspector" : "stage");
    CTV bindings=OBJ(), transport=OBJ();
    TEXT(transport,"type","inspect.station/window");
    TEXT(transport,"instance","window");
    TEXT(transport,"origin","first");
    TEXT(transport,"extent","span");
    TEXT(transport,"position","t");
    PUT(bindings,"transport",transport);
    PUT(result,"bindings",bindings);
    TEXT(result,"openRoute","stage");
    TEXT(result,"editRoute","inspector");
    return result;
}
static CTV schema(CT *c, CTV in) {
    CTV out=OBJ(), group=OBJ(), field=OBJ(), surface=OBJ(), children=c->array(c);
#ifdef USE_DECLARED_UI
    PUT(out,"layout",c->get(in,"ui"));
    TEXT(out,"bounded","knob");
    return out;
#endif
    if (!eq(c->text(c->get(in,"plugin")),"demo.dial")) {
        PUT(out,"layout",c->get(in,"ui"));
        return out;
    }
    TEXT(group,"kind","group");
    TEXT(group,"title","校样旋钮与局部预览");
    TEXT(field,"kind","field");
    TEXT(field,"path","/amount");
    TEXT(surface,"kind","canvas");
    TEXT(surface,"editor","demo.dial/main");
#ifdef COPY_HEIGHT
    PUT(surface,"height",c->get(c->at(c->get(c->get(in,"ui"),"children"),1),"height"));
#elif defined(HALF_POINT)
    NUMBER(surface,"height",128.5);
#else
    NUMBER(surface,"height",128);
#endif
    c->append(c,children,field);
#ifndef SKIP_SURFACE
    c->append(c,children,surface);
#endif
    PUT(group,"children",children);
    PUT(out,"layout",group);
    TEXT(out,"bounded","knob");
    return out;
}
// Leave the left half unused, keep the requested aspect ratio.
static CTV canvas(CT *c, CTV in) {
    double w=c->number(c->get(in,"width"));
    double h=c->number(c->get(in,"height"));
    double a=c->number(c->get(in,"aspect"));
    if (a <= 0 || w <= 0 || h <= 0) return c->fail(c,"No area");
    double iw=w*.45;
    if (iw/a>h*.90) iw=h*.90*a;
    CTV out=OBJ();
    NUMBER(out,"x",w*.5);
    NUMBER(out,"y",h*.05);
    NUMBER(out,"width",iw);
    NUMBER(out,"height",iw/a);
    return out;
}
// Only the subset exercised by the SDK Python client.
static CTV mcp(CT *c, CTV in) {
    CTV p=c->get(in,"packet"), out=OBJ(), reply=OBJ(), result=OBJ();
    const char *method=c->text(c->get(p,"method"));
    if (eq(method,"notifications/initialized")) {
        FLAG(out,"silent");
    } else if (eq(method,"tools/list")) {
        FLAG(out,"catalog");
    } else if (eq(method,"tools/call")) {
        CTV params=c->get(p,"params");
        PUT(out,"op",c->get(params,"name"));
        PUT(out,"args",c->get(params,"arguments"));
        FLAG(out,"media");
    } else {
        if (eq(method,"initialize")) {
            CTV info=OBJ(), caps=OBJ();
            TEXT(info,"name","inspect.station");
            TEXT(info,"version","1");
            PUT(caps,"tools",OBJ());
            PUT(result,"capabilities",caps);
            PUT(result,"serverInfo",info);
            PUT(result,"protocolVersion",c->get(c->get(p,"params"),"protocolVersion"));
        }
        TEXT(reply,"jsonrpc","2.0");
        PUT(reply,"id",c->get(p,"id"));
        PUT(reply,"result",result);
        PUT(out,"reply",reply);
    }
    return out;
}
static CTV frontend(CT *c, CTV in) {
    const CTEndpoint *link=ct_endpoint(c,in);
    if (!link) return c->fail(c,"launch via frontend");
    CTV args=c->get(in,"args");
    for (size_t i=0; i<c->count(args); i++) {
        char *s=ct_exchange(link,c->text(c->at(args,i)));
        if (!s) return c->fail(c,"connection ended");
        puts(s);
        free(s);
    }
    return OBJ();
}
CTV ct_service(CT *c, CTV in) {
    const char *s=c->text(c->get(c->request,"service"));
    if (eq(s,"gui")) return gui(c,in);
    if (eq(s,"schema")) return schema(c,in);
    if (eq(s,"canvas")) return canvas(c,in);
    if (eq(s,"mcp")) return mcp(c,in);
    if (eq(s,"frontend")) return frontend(c,in);
    return c->fail(c,"unknown service");
}
