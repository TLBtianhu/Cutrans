"""Test the published Canvas.h on its own, then drive the signed desktop and SDK MCP client."""
import argparse
from base64 import b64decode
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service_fixture import prepare_services
from sdk_fixture import copy_sdk

ROOT=Path(__file__).resolve().parents[3]
PROOF=Path(os.environ["CUTRANS_PROOF_DIR"])
LABEL="专业画布"
THEMES=("light","dark")


def digest(p):
    return sha256(p.read_bytes()).hexdigest()


CHECK=r'''
#include <assert.h>
#include <stdlib.h>
#include "Canvas.h"

static const double w=300,h=222;
static double k;
static int dark;
static void *pixels;

static CTV arg(CTV o,const char *key) {
    (void)o;
    if (!strcmp(key,"width")) return &w;
    if (!strcmp(key,"height")) return &h;
    if (!strcmp(key,"scale")) return &k;
    if (!strcmp(key,"x") || !strcmp(key,"y")) return &k;
    return NULL;
}
static double number(CTV v) { return v ? *(const double *)v : 0; }
static CTV appearance(CT *c) { (void)c; return dark ? "dark" : "light"; }
static const char *text(CTV v) { return v; }
static CTV alloc(CT *c,size_t n,void **p) {
    (void)c;
    assert(n==4*w*h);
    pixels=*p=calloc(n,1);
    return pixels;
}
int main(void) {
    CT c={.get=arg,.number=number,.appearance=appearance,.text=text,.buffer=alloc};
    CTPoint p[]={{12,16},{25,25},{25,45}};
    for (dark=0;dark<=1;dark++) for (k=.5;k<=8;k*=2) {
        CTCanvas b;
        assert(ct_canvas(&c,&b));
        assert(b.w==w/k && b.h==h/k && b.width==w && b.height==h);
        assert(b.image==pixels && b.pixels[0]==(b.ink.background>>16));
        CTPoint cursor=ct_point(&c,NULL);
        assert(cursor.x==1 && cursor.y==1);
        CTRect r={0,0,b.w,b.h};
        assert(ct_hit_rect(cursor,r) && !ct_hit_rect((CTPoint){b.w,0},r));
        assert(ct_hit_node(p[0],p[0],1) && !ct_hit_node(p[0],p[1],5));
        assert(ct_hit_nodes((CTPoint){25,35},p,3,10)==2);
        assert(ct_hit_nodes((CTPoint){25,35},p,3,9)==-1);
        CTAxis hz={20,20000,0,b.w,1},db={-27,27,b.h,0,0};
        assert(fabs(ct_unmap(hz,ct_map(hz,1000))-1000)<1e-7);
        assert(fabs(ct_unmap(db,ct_map(db,-6))+6)<1e-7);
        assert(ct_map(hz,0)==0 && ct_unmap(db,b.h)==-27);
        CTAxis zero={12,12,1,1,0};
        assert(ct_map(zero,2)==1 && ct_unmap(zero,0)==12);
        double next=0;
        assert(ct_label_fit(&next,30,1,10,4) && next==15);
        assert(!ct_label_fit(&next,30,14,15,4) && next==15);
        assert(ct_label_fit(&next,30,15,15,0) && next==30);
        ct_tick_at(&b,r,hz,1000,0,1);
        ct_tick_at(&b,r,db,0,1,1);
        float trace[]={-3,2,10000,54};
        ct_plot(&b,-1,1/k,trace,4,20,b.ink.accent,2,.3);
        ct_panel(&b,(CTRect){-10,-10,15,15},0,b.ink.info,.6,0);
        for (int i=0;i<2;i++) {
            unsigned rgb=i?b.ink.accent:b.ink.selected,on=i?b.ink.onAccent:b.ink.onSelected;
            double l[2]={0,0};
            for (int j=0;j<2;j++) for (int a=0;a<3;a++) {
                double v=(((j?on:rgb)>>(a*8))&255)/255.;
                l[j]+=(a==0?.0722:a==1?.7152:.2126)*(v<=.04045?v/12.92:pow((v+.055)/1.055,2.4));
            }
            assert((fmax(l[0],l[1])+.05)/(fmin(l[0],l[1])+.05)>=4.5);
        }
        assert(ct_hit_curve((CTPoint){23,30},p,3,2)==1 && ct_hit_curve(cursor,p,3,4)==-1);
        ct_grid(&b,r,(CTPoint){-8,-8},16,16);
        ct_grid(&b,r,cursor,0,-1);
        ct_ruler(&b,(CTRect){-8,0,b.w+8,5},-4,3,4);
        ct_curve(&b,p,3,b.ink.trace,2);
        ct_note(&b,(CTRect){-3,3,20,10},b.ink.warning,.5,1);
        ct_selection(&b,(CTRect){1,22,45,30});
        ct_stroke(&b,(CTPoint){b.w+1,b.h+1},(CTPoint){-1,-1},b.ink.error,1,.5);
        ct_node(&b,p[0],7,1);
        size_t i=(size_t)(k*p[0].y)*(size_t)w+(size_t)(k*p[0].x);
        assert(b.pixels[i*4]==(b.ink.selected>>16));
        for (size_t x=3;x<4*w*h;x+=4) assert(b.pixels[x]==255);
        free(pixels);
    }
}
'''


def unit(sdk,work):
    code=(sdk/"docs/Canvas.md").read_text().split("```c\n",1)[1].split("```",1)[0]
    cc=["cc","-std=c11","-Wall","-Werror","-Wextra","-O1","-I",sdk / "api","-x","c","-"]
    subprocess.run(cc+["-fsyntax-only"],input=code.encode(),check=True,cwd=work)
    exe=work/"chart-unit"
    subprocess.run(cc+["-fsanitize=address,undefined","-fno-sanitize-recover=all","-o",exe],input=CHECK.encode(),check=True,cwd=work)
    subprocess.run([exe],check=True,cwd=work,timeout=15)
    return dict(header=digest(sdk/"api/Canvas.h"),example=sha256(code.encode()).hexdigest(),
                themes=list(THEMES),scale=[.5,1,2,4,8],sanitized=True)


def pack(sdk,work):
    # No host implementation in the package author's directory.
    src=work/"src"
    sys.path.insert(0, str(ROOT / "tools"))
    from plugins.plugin import package_inputs
    packages=("ct.singing.voice","ct.listen","ct.score.sheet","ct.singing","ct.analysis",
              "ct.singing.editor","ct.analysis.editor")
    for name in packages:
        for relative in package_inputs(ROOT/"plugins",ROOT/"plugins/src"/name):
            dest=work/relative
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/"plugins"/relative,dest)
    example=src/"desk.dial"
    example.mkdir()
    from sdk_fixture import editor_manifest, sdk_libraries
    (example/"plugin.json").write_text(editor_manifest(sdk, example.name))
    (example/"plugin.c").write_text((sdk/"docs/Canvas.md").read_text().split("```c\n",1)[1].split("```",1)[0])
    modules={"ct.timeline":sdk/"deps/ct.timeline", "ct.media":sdk/"deps/ct.media", **{name:src/name for name in packages},
             "demo.scale":sdk/"example/demo.scale","demo.dial":sdk/"example/demo.dial",
             "desk.dial":example}
    outputs={}
    for name in ("ct.singing","ct.analysis","ct.singing.editor","ct.analysis.editor","demo.scale","demo.dial","desk.dial"):
        path=modules[name]
        out=work/(name+".cti")
        subprocess.run([sys.executable,"-B",sdk/"pack.py",path,out,"--target","aarch64-macos",
                        *sdk_libraries(modules, name)],
                       cwd=work,check=True,stdout=subprocess.DEVNULL)
        outputs[name]=digest(out)
    return outputs


def mock_dial(sdk,work):
    def run(*args):
        cmd=[sys.executable,"-B",sdk/"mock.py",work/"src/desk.dial",
             "--lib",sdk/"example/demo.scale","--lib",sdk/"example/demo.dial",
             "--request",json.dumps(dict(width=600,height=444,scale=2)),*args]
        return json.loads(subprocess.check_output(cmd,cwd=work))["result"]
    hashes={theme:run("--draw","--appearance",theme)["sha256"] for theme in THEMES}
    assert len(set(hashes.values()))==2
    stroke=[dict(phase=phase,x=x,y=244) for phase,x in [("down",150),("drag",300),("up",300)]]
    assert run("--interact",json.dumps(stroke))["values"]["amount"]==.5
    return hashes


def pixels(file,theme,editor):
    # Inspect actual editor pixels in both the PNG from observe and the
    # desktop screenshot. A change in desktop chrome alone would fail.
    image=file.read_bytes()
    w,h=struct.unpack_from(">II",image,16)
    rgba=subprocess.check_output(
        ["ffmpeg","-nostdin","-v","error","-i","pipe:0","-frames:v","1","-f","rawvideo","-pix_fmt","rgba","pipe:1"],
        input=image)
    assert len(rgba)==w*h*4
    region=b"".join(rgba[4*(w*y+w//3):4*(w*y+2*w//3)] for y in range(h//3,2*h//3))
    colors=("f3f6fa","10161f") if editor=="desk.dial/strip" else ("eaf0f6","151d29")
    counts={k:region.count(bytes.fromhex(hexcode+"ff")) for k,hexcode in zip(THEMES,colors)}
    assert counts[theme]>w*h*.002 and counts[theme]>max(1,counts[THEMES[1-THEMES.index(theme)]])*10,(file,counts)
    out=dict(size=[w,h],sha256=sha256(image).hexdigest(),rgba=sha256(rgba).hexdigest(),colors=counts)
    if editor=="ct.singing.editor/main" and file.name.startswith("mcp-"):
        # The first vowel spans beat 1..2, i.e. x=90..140 points, on a 2x surface.
        # Ignore the edge mark. Verify visible glyphs and a separate pitch trace.
        assert (w,h)==(880,964)
        words=b"".join(rgba[4*(w*y+185):4*(w*y+276)] for y in range(42,83))
        base=bytes.fromhex(("dce6f1" if theme=="light" else "2d3d4e")+"ff")
        trace=bytes.fromhex(("914a05" if theme=="light" else "ffe9b8")+"ff")
        glyphs=len(words)//4-words.count(base)
        curve=sum(rgba[4*(w*y+185):4*(w*y+276)].count(trace) for y in range(624,784))
        assert glyphs>40 and words.count(trace)==0 and curve>50,(theme,glyphs,curve)
        out["lyricPixels"],out["pitchPixels"]=glyphs,curve
    if editor=="desk.dial/strip" and file.name.startswith("gui-"):
        # Derive the node center from the rendered editor. GUI scripts use
        # window points, while MCP pointer uses its own observation pixels.
        marker=bytes.fromhex(("8e4200" if theme=="light" else "ffb74d")+"ff")
        nodes=[]
        for y in range(h//3,2*h//3):
            x,end=4*(w*y+w//4),4*(w*y+2*w//3)
            while (x:=rgba.find(marker,x,end))!=-1:
                nodes.append((x//4%w,y))
                x+=4
        assert len(nodes)>10,(file,len(nodes))
        out["node"]=[round((sum(coordinates)/len(nodes)+.5)/scale,3)
                     for coordinates,scale in zip(zip(*nodes),(w/1280,h/800))]
    return out


def integration(folder,sdk,work,packed):
    sys.path.insert(0,str(sdk))
    from client import Client
    from packages.music import voicebank
    desktop=folder/"Cutrans 0.49.app/Contents/MacOS/cutrans"
    headless=desktop.with_name("cutrans-headless")
    rec=json.loads((folder/"frozen.json").read_bytes())
    assert digest(desktop)==rec["binary"] and digest(headless)==rec["headless"]
    assert digest(sdk/"api/Canvas.h")==rec["sdk"]["api/Canvas.h"]
    for name in ("ct.singing","ct.analysis","ct.singing.editor","ct.analysis.editor"):
        assert packed[name]==digest(folder/"Plugins"/(name+".cti")),name
    home=work/"home"
    env=dict(os.environ,HOME=str(work),CFFIXED_USER_HOME=str(work),TMPDIR=str(work)+"/",CUTRANS_HOME=str(home))
    env.pop("CUTRANS_RUNTIME",None)

    prepare_services(headless, home, env=env)
    def isolated():
        client=Client(headless,home=home,mode="isolated")
        client.env=env
        return client

    def call(op,**args):
        return c.call(op,space=space,**args)

    def state(i):
        r=call("read",id=i)
        request = dict(t=.6, frames=1024, rate=48000) if i == song else {}
        shot=call("observe",id=i,request=request)
        if "audio" in shot:
            sound=b64decode(shot["audio"])
            result=sound[sound.index(b"data")+8:]
            assert len(result)>=2048 and any(result),"An empty projection would not test preservation of samples."
        else:
            result=json.dumps(shot["value"],sort_keys=True).encode()
        return r["revision"],r["value"],sha256(result).hexdigest()

    def observe(editor,theme,k):
        w,h=(300,222) if editor=="desk.dial/strip" else (440,482)
        return call("observe",id=targets[editor],editor=editor,appearance=theme,
                    request=dict(width=int(w*k),height=int(h*k),scale=k))

    mcp,gui,gestures,baseline={},{},[],{}
    with isolated() as c:
        for dep in ("ct.timeline","ct.media","ct.singing.voice","ct.listen","ct.score.sheet"):
            c.call("install",path=str(folder/"Plugins"/(dep+".cti")))
        for name in packed:
            c.call("install",path=str(work/(name+".cti")))
        c.call("env.create",environment=LABEL)
        space=c.call("open",environment=LABEL)["space"]
        # One isolated test vowel, synthesized locally with the audio test fixture.
        song=call("create",plugin="ct.singing",values=dict(notes=[dict(beat=1,duration=1,pitch=60,lyric="あ")]))["id"]
        voicebank(work/"voice.zip")
        zipped=call("asset.import",path=str(work/"voice.zip"))["id"]
        job=call("job.start",id=song,name="importBank",args=dict(file=zipped))["job"]
        deadline=time.monotonic()+45
        while (status:=call("job.status",job=job))["status"] in ("queued","running"):
            assert time.monotonic()<deadline,status
            time.sleep(.02)
        assert status["status"]=="ready",status
        call("job.commit",job=job)
        source=work/"trace.ctdata"
        with source.open("wb") as data:
            for n in range(1200):
                level=.6+.22*math.sin(n/5)+.15*math.cos(n/22)
                data.write(struct.pack("<fffff",-level,level,level/2,60+1.4*math.sin(n/27),1))
        aid=call("asset.import",path=str(source))["id"]
        analysis=call("create",plugin="ct.analysis",values=dict(source=song,overview=aid,
                      notes=[dict(start=1,pitch=60,duration=1.5,strength=.9)],
                      chords=[dict(start=1,chord=0,duration=4)]))["id"]
        dial=call("create",plugin="demo.dial",values=dict(amount=.25))["id"]
        gui_dials={t:call("create",plugin="demo.dial",values=dict(amount=.25))["id"] for t in THEMES}
        targets={"ct.singing.editor/main":song,"ct.analysis.editor/main":analysis,"desk.dial/strip":dial}
        call("view",id=song,editor="ct.singing.editor/main",
             settings=dict(range=dict(first=0,span=4),lowPitch=54,rows=22,grid=4,length=1,tool="move"))
        for editor,i in targets.items():
            before=state(i)
            for theme in THEMES:
                name=editor.split("/")[0]+"-"+theme
                shot=observe(editor,theme,2)
                file=PROOF/("mcp-"+name+".png")
                file.write_bytes(b64decode(shot["image"],validate=True))
                mcp[name]=pixels(file,theme,editor)
                assert state(i)==before,(editor,theme)
            assert b64decode(observe(editor,"light",2)["image"])==(PROOF/("mcp-"+editor.split("/")[0]+"-light.png")).read_bytes()

        for editor in ("ct.singing.editor/main","desk.dial/strip"):
            i=targets[editor]
            for theme in THEMES:
                for k in (.5,2):
                    before=state(i)
                    shot=observe(editor,theme,k)
                    start,end=((105,352),(155,272)) if i==song else ((75,122),(150,122))
                    for phase,(x,y) in [("down",start),("drag",end),("up",end)]:
                        call("pointer",observation=shot["observation"],phase=phase,x=x*k,y=y*k)
                    values=call("read",id=i)["value"]
                    if i==song:
                        note,=values["notes"]
                        result=[note["beat"],note["pitch"]]
                        assert result==[2,64] and note["$id"]==before[1]["notes"][0]["$id"],(editor,theme,k,values)
                    else:
                        result=values["amount"]
                        assert result==.5,(editor,theme,k,values)
                    call("undo")
                    assert before[1:]==state(i)[1:],(editor,theme,k)
                    gestures.append(dict(editor=editor,theme=theme,scale=k,value=result))
        call("env.flush")
        baseline={editor:state(i) for editor,i in targets.items()}

    def stage(editor,theme,i,file,gesture=""):
        script=f"resize:1280x800;id:stage/views;id:menu/views/{editor};live:0.6;"+gesture
        cmd=[desktop,"--studio","--silent","--environment",LABEL,"--id",str(i),
             f"--nanoui-snapshot={file}","--nanoui-script="+script]
        if theme=="dark":
            cmd.append("--nanoui-dark")
        v=json.loads(subprocess.check_output(cmd,cwd=work,env=env,timeout=60))
        assert not v["message"] and v["id"]==i,v

    for editor,i in targets.items():
        for theme in THEMES:
            name=editor.split("/")[0]+"-"+theme
            file=PROOF/("gui-"+name+".png")
            stage(editor,theme,i,file)
            gui[name]=pixels(file,theme,editor)
    with isolated() as c:
        space=c.call("open",environment=LABEL)["space"]
        for editor,i in targets.items():
            assert baseline[editor]==state(i),editor
    moved={}
    for theme,i in gui_dials.items():
        x,y=gui["desk.dial-"+theme]["node"]
        stage("desk.dial/strip",theme,i,PROOF/("drag-"+theme+".png"),f"down:{x},{y};move:{x+96},{y};up;live:0.3;")
        with isolated() as c:
            space=c.call("open",environment=LABEL)["space"]
            moved[theme]=call("read",id=i)["value"]["amount"]
            assert .32<moved[theme]<.65,moved
    assert abs(moved["light"]-moved["dark"])<1e-6,moved
    return dict(build=rec["version"],desktop=rec["binary"],mcp=mcp,gui=gui,gestures=gestures,desktopDrag=moved,
                unchangedAfterReopen={e:dict(revision=v[0],projection=v[2]) for e,v in baseline.items()})


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--only-sdk",action="store_true")
    sys.path.insert(0, str(ROOT / "tools"))
    from freeze import release as current_release
    parser.add_argument("--release",type=Path,default=current_release)
    args=parser.parse_args()
    folder=args.release.resolve()
    with tempfile.TemporaryDirectory(dir=os.environ["CUTRANS_SCRATCH_DIR"]) as temp:
        work=Path(temp)
        sdk=copy_sdk(ROOT/"sdk" if args.only_sdk else folder/"SDK",work/"SDK")
        report=dict(canvas=unit(sdk,work),packed=pack(sdk,work),mock=mock_dial(sdk,work))
        if not args.only_sdk:
            report.update(integration(folder,sdk,work,report["packed"]))
            for theme in THEMES:
                assert report["mcp"]["desk.dial-"+theme]["rgba"]==report["mock"][theme]
    dest=PROOF/("unit.json" if args.only_sdk else "charts35.json")
    dest.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(dest)
