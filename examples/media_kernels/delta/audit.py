"""Recheck evidence without starting Cutrans. Keep timing and ordering checks explicit."""
import json
from integrate import desktop, host, dist, histories
from baseline import proof, source, digest

def check(data):
    base=json.loads((proof/"baseline.json").read_text())
    for name,sha in {**base["sources"],**data["files"]}.items(): assert digest(source/name)==sha,name
    assert digest(proof/"baseline.json")==data["baseline"]
    assert (digest(desktop),digest(host),digest(dist/"Cutrans-SDK-0.46.zip"))==(
        data["desktop"],data["host"],data["sdk"])
    gui=data["gui"]
    mcp=data["mcp"]
    for name,sha in gui["screenshots"].items(): assert digest(proof/name)==sha,name
    assert len(base["cases"])==len(mcp["benchmark"]["samples"])==4
    for sample,ref in zip(mcp["benchmark"]["samples"],base["cases"]):
        assert all(sample[k]==ref[k] for k in ("w","h","tide","rgba"))
    assert all(v["rgba"]==v["cli"] for v in gui["frames"])
    assert [(v["t"],v["revision"]) for v in gui["frames"]]==[(3,3),(4,3),(6,3),(8,3),(9,4),(10,5),(0,7)]
    jobs=histories(gui["trace"])
    def job(t,tide=0):
        rows=[j for j in jobs if j[0]["t"]==t and j[0]["tide"]==tide]
        assert len(rows)==1,(t,tide,len(rows))
        return {r["event"]:r["at"] for r in rows[0]}
    replies={r["t"]:r for r in mcp["demands"] if not r["replacement"]}
    replacements=sorted((r for r in mcp["demands"] if r["replacement"]),key=lambda r:r["sent"])
    assert len(replacements)==3 and all(r["rgba"]==gui["frames"][0]["rgba"] for r in replacements)
    for t,r in zip([4,5,7],replacements):
        assert r["sent"]<replies[t]["received"] and replies[t]["error"]=="Superseded"
    for t in [2,4,5,7,9,10]:
        visits=[r for r in gui["trace"] if r["event"]=="relay" and r["t"]==t]
        # Both callers traverse two refs before the source job is completed.
        assert [r["source"] for r in visits[:4]]==[2,1,2,1]
        assert visits[3]["at"]<job(t)["joined"]
        if t in [2,5,9,10]:
            assert job(t)["start"]<replies[t]["sent"]<visits[2]["at"]
        else:
            assert replies[t]["sent"]<job(t)["start"]<visits[2]["at"]<replies[t]["received"]
    assert job(2)["start"]<job(3)["start"]<job(2)["success"]<replies[2]["received"]
    assert replies[4]["received"]<job(4)["success"]
    assert job(6)["start"]<replacements[1]["sent"]<job(5)["cancelled"]
    assert replies[7]["received"]<job(7)["cancelled"] and replies[7]["received"]<job(8)["start"]
    assert abs(job(7)["cancelled"]-job(8)["start"])<.15
    for t,change in zip((9,10),mcp["edits"]):
        assert job(t)["start"]<change["at"]<change["read_at"]<job(t)["success"]
    assert replies[9]["rgba"]==gui["frames"][4]["rgba"] and replies[9]["revision"]==3
    assert replies[10]["error"]=="StaleInput"
    assert job(10,1)["start"]<job(10)["success"]<job(10,1)["success"]
    assert mcp["gui_readback"]["value"]["tide"]==2
    assert gui["reopened"]["fields"]["field/tide"]=="3.00 rad"
    assert mcp["reopened"]["saved"]["value"]==dict(note="东岸",tide=3)
    return dict(started=len(jobs),joined=len(jobs),cancelled=sum(j[-2]["event"]=="cancelled" for j in jobs),
                gui_frames_checked=len(gui["frames"]),replacements=len(replacements),
                gui_first_cancel_ms_from_mcp_replace=1000*(job(5)["cancelled"]-replacements[1]["sent"]),
                mcp_first_cancel_ms_relative_to_next_gui_start=1000*(job(7)["cancelled"]-job(8)["start"]))

if __name__=="__main__":
    result=check(json.loads((proof/"integration.json").read_text()))
    print(json.dumps(result,indent=2))
