"""Cross-check 0.36 receipts against both actual releases. No replay from a dev binary."""
import json
import statistics
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
from freeze import root, require, sha, build, files, release


def read(path):
    return json.loads(path.read_bytes())


def verify36(rec):
    previous = read(root / 'out/Cutrans 0.35 · 构建 85/frozen.json')
    def proof(job, name):
        return root / '.local/task-records' / (job + '86') / 'proof' / (name + '.json')

    def load(job, name):
        return read(proof(job, name))

    def headers(records, old=False):
        source = previous if old else rec
        require(records['desktop'] == source['binary'] and records['host'] == source['headless']
                and records['sdk'] == source['archive'], '程序或公开接口不同 '+str(records.keys()))

    def compare(name):
        a, b = [load('speed',f'build{k}/{name}') for k in (85, build)]
        headers(a,True)
        headers(b)
        # 85's offscreen probe recorded the actual package hashes. Verify
        # them against that release's native run, which also captured the CLI.
        anchor=load('speed','build85/foreground')
        require(a['packages']==anchor['packages'] and b['kernel']==anchor['kernel']
                and all(sha(root/'examples/interactive_rendering/relay'/file)==digest for file,digest in b['kernel'].items())
                and a['delay_ms']==b['delay_ms'] and a['poll_ms']==b['poll_ms']
                and a['rounds'] == b['rounds'] >= 5
                and all(b['oracle'].get(k)==h for k,h in a['oracle'].items()), '等待实验输入不一致')
        rows = {}
        require(len(a['results']) == len(b['results']) > 0, '画布数量有变')
        for x,y in zip(a['results'], b['results']):
            require(x['window']==y['window'] and len(x['trials'])==len(y['trials'])==a['rounds'],name)
            require(y['median_ms']['displayed'] < x['median_ms']['displayed'], '原画布未提速')
            # 86 has extra oracle entries for the observer exchange tests.
            # Check both the actual inputs and both sizes of output for each paired trial.
            for old,trial in zip(x['trials'],y['trials']):
                require((old['old_k'],old['k']) == (trial['old_k'],trial['k'])
                        and str(old['old_k']) in a['oracle']
                        and old['mcp']['sha256']==trial['mcp']['sha256']==a['oracle'][str(old['k'])]
                        and old['desktop']['sha256']==trial['desktop']['sha256'], '等待实验参数或画面不一致')
                require(all(t['desktop']['frame']['revision'] == t['revision'] for t in (old,trial)),
                        '交付了旧修订')
            if name=='foreground':
                require(all(z['native']['closed_normally'] and z['native']['active_on_start'] for z in (x,y)),
                        '前台未覆盖完整使用流程')
            rows[x['window']] = [x['median_ms'],y['median_ms']]
        if name=='latency':
            e=b['exchange']
            require(len(rows)==2 and all(e[k] for k in ('gui_first','mcp_first','memo','review')),
                    '等待权或编辑者互换未验完')
        return rows

    protocol=load('regress','protocol36')
    headers(protocol)
    require(all(len(protocol[k]['rejected'])>=9 and protocol[k]['shared'] and protocol[k]['released']
                for k in ('headlessMcp','desktopMcp')), '协议验证不完整')
    samples=load('suites','abi36')
    require(samples['host']==rec['headless'] and samples['archive']==rec['archive']
            and samples['examples']>=54 and samples['reopened']>=56, '独立包复开不完整')

    participants=load('flight','pending34')['gui']['three_connections']
    require(all(participants[k]['first_superseded_ns']>0 for k in ('exact_survived','all_left')) and
            participants['all_left']['last_superseded_ns']>0, '三连接取消和收尾未覆盖')
    for trial in load('flight','yield35')['trials']:
        stats=trial['cache']
        require(sum(row['transient_bytes'] for row in stats)==2*3840*2160*4 and
                sum(row['handoffs'] for row in stats)>=5 and max(row['peak_bytes'] for row in stats)<=96*1024**2,
                '4K 在途交付重复计算或越过缓存预算')
    errors=load('kit','diagnostics36')
    require(len(errors)>=14 and {'create','patch','action','view','batch','preview','reordered'} <= set(errors),
            '字段校验入口不完整')
    history=load('model','checkpoints35')
    diagnostic=history['on']['diagnostics']
    require([e['status'] for e in diagnostic['fallback']]==['invalid','hit']
            and [e['position'] for e in diagnostic['fallback']]==[str(2**64-1),str(2**64-2)]
            and diagnostic['kept']==128 and diagnostic['truncated']
            and history['off']['diagnostics']['fallback'][0]['reason']=='disabled', '快照回退、位置或截断有误')
    gpu=load('metal','metal36')
    gui=gpu['gui']
    require(gpu['host']==rec['headless'] and gpu['desktop']==rec['binary'] and
            gui['initial']['textureBytes']>0 and gui['initial']['readbacks']==0 and
            gui['shared']['readbacks']==gui['final']['readbacks']==1 and gpu['recovery'], '设备直显与按需读回不符')
    ink=load('ink','ink36')
    require(ink['host']==rec['headless'] and ink['canvas']==rec['sdk']['Canvas.h']
            and len(ink['editors'])>=23 and len(ink['eqDrag'])>=6, '公共画布覆盖不完整')
    timeline=load('ui','timeline36/report')
    require(timeline['host']==rec['headless'] and timeline['gui']==rec['binary'] and timeline['sdk']==rec['sdk']['Timeline.h']
            and len(timeline['windows'])>=9 and timeline['mcp'], '取景或控件依赖未覆盖')
    wire=load('wire','wire36')
    for version in (85,build):
        headers(wire['builds'][str(version)],version==85)
    require(wire["builds"][str(build)]==load("wire","wire35")["builds"][str(build)]
            and wire["delivery"]["released_pool"]["chargedBytes"]==0, "取图程序或计费回收不匹配")
    require(wire['runs']>=9 and all(wire[k]['bypass_verified']==6*(wire['runs']+1)
            for k in ('delivery','previous_delivery')), '跨版本交付核对不完整')
    memory=[]
    pixels=set()
    for number,program in ((85,previous),(build,rec)):
        mem=load('memory',f'gui-frames-{number}/memory-4k')
        require(mem['desktop']==program['binary'] and mem['headless']==program['headless'],'内存样本宿主错误')
        paired=load('memory',f'gui-frames-{number}/interleaved-memory')
        require(paired['desktop']==program['binary'] and paired['headless']==program['headless'],
                '交替取样版本不匹配')
        rows=paired['trials']
        require(len(rows)>=3, '内存样本不足')
        for row in rows:
            state=row['stages']['observe8']
            pixels.add(row['rgbaSha256'])
            if number==build:
                pool=state['pool']
                require(pool['frames']==8 and pool['blocks']==1 and pool['pixelBytes']==3840*2160*4,
                        '同一来源计费或编号不符')
                require(mem['budget']['reopened']['chargedBytes']==0 and mem['inFlight']['retired']['borrows']
                        and mem['inFlight']['released']['chargedBytes']==0, '关闭空间或借用结束后未归还')
        memory.append(dict(build=number, blocks=[len(row['stages']['observe8']['mappings']) for row in rows],
                           footprint=statistics.median(row['stages']['observe8']['memory']['footprintBytes'] for row in rows)))
    require(len(pixels)==1 and all(i==1 for i in memory[1]['blocks']) and memory[0]['footprint']>memory[1]['footprint'],
            '4K 原图或实际物理内存不符')
    authors={}
    for author in ('delta','echo','orbit'):
        r=load(author, 'integration')
        headers(r)
        require(r['baseline']==sha(proof(author,'baseline')) and r['gui'] and r['mcp'], '独立作者证据不完整 '+author)
        authors[author]=sha(proof(author,'integration'))
    handoff=load("main","handoff36")
    headers(handoff)
    require(handoff["files"]==files(release/"三位作者的观察实验") and
            handoff["mismatch"]=="ProjectionMismatch" and len(handoff["packages"])==5 and
            all(sha(proof("main","blind36-"+key).with_suffix(".png"))==value for key,value in handoff["screens"].items()),
            '独立插件未交付或截图变化')
    return dict(native=compare('foreground'),offscreen=compare('latency'),memory=memory,authors=authors,
                texture=gui['initial']['textureBytes'],editors=len(ink['editors']),views=len(timeline['windows']))
