#include "Workspace.h"
#include <stdio.h>

enum Page { PORT, MEASURE, PAIR, LOG, CARGO, HELM, SCREEN, PAGES };
static const char *paths[PAGES]={
    "群岛/泊位", "群岛/测绘", "潮汐@双时刻", "手记.cut", "船舱+交接", "绕礁/操舵", "远眺#放映"
};
static const char *titles[PAGES]={"泊位","测绘","对时","手记","交接","操舵","放映"};
static const char *links[PAGES]={
    "islet/port","islet/measure","islet/pair","islet/log","islet/cargo","islet/helm","islet/screen"
};
static const char *duet="绕礁/操舵+校对";

static CTV box(CT *c, CTV parent, const char *kind, double gap) {
    CTV node=ct_add(c,parent,ct_ui(c,kind));
    ct_ui_number(c,node,"gap",gap);
    return node;
}

static CTV bar(CT *c, CTV parent) {
    CTV n=box(c,parent,"row",6);
    ct_ui_number(c,n,"height",42);
    ct_ui_number(c,n,"padding",5);
    c->put(c,n,"chrome",c->boolean(c,1));
    return n;
}

static CTV button(CT *c, CTV parent, const char *key, const char *title) {
    CTV b=ct_add(c,parent,ct_ui(c,"button"));
    ct_ui_text(c,b,"key",key);
    ct_ui_text(c,b,"text",title);
    return b;
}

static void history(CT *c, CTV parent, const char *key, const char *title, const char *op) {
    CTV b=button(c,parent,key,title), cmd=c->object(c), args=c->object(c);
    ct_ui_text(c,args,"revision","$revision");
    ct_ui_text(c,cmd,"op",op);
    c->put(c,cmd,"args",args);
    c->put(c,b,"command",cmd);
}

// Reusing an existing viewId keeps its previous target. Scope our view IDs by
// composition so that changing the selection cannot edit yesterday's chart.
static void chart(CT *c, CTV parent, double id, const char *key, double t, int edit) {
    CTV surface=ct_add(c,parent,ct_ui(c,"surface"));
    char view[96];
    snprintf(view,sizeof(view),"%s-%llu",key,(unsigned long long)id);
    ct_ui_text(c,surface,"key",key);
    ct_ui_text(c,surface,"observer","islet");
    ct_ui_text(c,surface,"viewId",view);
    ct_ui_number(c,surface,"id",id);
    CTV position=c->object(c);
    ct_ui_number(c,position,"t",t);
    ct_ui_text(c,surface,"cursor","t");
    c->put(c,surface,"position",position);
    ct_ui_number(c,surface,"aspect",1.6);
    if (edit) ct_ui_text(c,surface,"editor","islet.chart/rudder");
}

CTV ct_service(CT *c, CTV input) {
    const char *route=c->text(c->get(input,"route"));
    const char *event=c->text(c->get(input,"event"));
    double width=c->number(c->get(input,"width")), id=c->number(c->get(input,"id"));
    int wide=width>=930;
    enum Page page=PORT;
    if (route) for (int i=0;i<PAGES;i++) if (!strcmp(route,paths[i])) page=i;
    int compare=route && !strcmp(route,duet);
    if (compare) page=HELM;
    if (page==HELM && event && !strcmp(event,"翻转校对")) compare=!compare;
    CTV root=ct_ui(c,"column");
    ct_ui_number(c,root,"gap",6);
    ct_ui_number(c,root,"padding",8);
    CTV menu=bar(c,root);
    if (wide) {
        ct_add(c,menu,ct_label(c,"潮汐群岛"));
        ct_add(c,menu,ct_ui(c,"spacer"));
    }
    for (int i=0;i<PAGES;i++) {
        if (i==4 && width<540) menu=bar(c,root);
        CTV b=ct_add(c,menu,ct_link(c,links[i],titles[i],paths[i]));
        c->put(c,b,"selected",c->boolean(c,i==page));
    }
    if (!id || page==PORT) {
        CTV area=box(c,root,"row",10);
        CTV list=ct_add(c,area,ct_ui(c,"outline"));
        if (id && width>640) {
            ct_ui_number(c,list,"width",278);
            CTV side=box(c,area,"column",8);
            ct_add(c,side,ct_label(c,"航线预览  ·  选择「操舵」调整弧度"));
            chart(c,side,id,"harbour",2,0);
        }
    } else if (page==MEASURE) {
        CTV panel=box(c,root,wide?"row":"column",8);
        CTV props=ct_add(c,panel,ct_ui(c,"properties"));
        if (wide) ct_ui_number(c,props,"width",360);
        chart(c,panel,id,"numbers",2,0);
    } else if (page==PAIR) {
        CTV views=box(c,root,wide?"row":"column",8);
        for (int late=0;late<2;late++) {
            CTV col=box(c,views,"column",5);
            ct_add(c,col,ct_label(c,late?"B   /   3 s":"A   /   1 s"));
            chart(c,col,id,late?"late":"early",late?3:1,0);
        }
    } else if (page==LOG) ct_add(c,root,ct_ui(c,"sourceText"));
    else if (page==CARGO) ct_add(c,root,ct_ui(c,"collection"));
    else if (page==HELM) {
        CTV tools=bar(c,root);
        if (width>=750) ct_add(c,tools,ct_label(c,"拖动红色控制点，松开后保存航线"));
        ct_add(c,tools,ct_ui(c,"spacer"));
        history(c,tools,"islet/undo","撤销","undo");
        history(c,tools,"islet/redo","重做","redo");
        CTV switcher=button(c,tools,"islet/toggle",compare?"收起成片":"对照成片");
        ct_ui_text(c,switcher,"event","翻转校对");
        c->put(c,switcher,"primary",c->boolean(c,1));
        CTV work=box(c,root,wide?"row":"column",10);
        CTV canvas=box(c,work,"column",6);
        ct_add(c,canvas,ct_label(c,width>=750?"编辑航线  /  2 s":"编辑航线  /  拖动红色控制点"));
        chart(c,canvas,id,"rudder",2,1);
        if (compare) {
            CTV proof=box(c,work,"column",6);
            ct_add(c,proof,ct_label(c,"成片  /  2 s"));
            chart(c,proof,id,"clean",2,0);
        }
    } else {
        CTV header=bar(c,root);
        ct_add(c,header,ct_label(c,"抵达终点  /  20 s"));
        ct_add(c,header,ct_ui(c,"spacer"));
        ct_add(c,header,ct_link(c,"islet/return","返回操舵",paths[HELM]));
        chart(c,root,id,"cinema",20,0);
    }
    CTV out=ct_root(c,root,compare?duet:paths[page]);
    ct_ui_text(c,out,"openRoute",paths[PORT]);
    c->put(c,out,"chrome",c->boolean(c,0));
    return out;
}
