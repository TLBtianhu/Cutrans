"""Recheck the records of the 0.48 builds on the machine that ran them.

Use tests/integration/README.md to run the tests from scratch. This rechecks
actual output, failure reproduction, release identities and package bytes.
"""
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
DIR = ROOT / '.local/task-records'
RELEASES = ROOT / 'out/releases'
INDEX = {}
LIMITS = []


def load(task, name):
    p = DIR/task/'proof'/(name+'.json')
    payload = p.read_bytes()
    INDEX[str(p.relative_to(DIR))] = sha256(payload).hexdigest()
    return json.loads(payload)


def release(build):
    base = RELEASES / ('Cutrans 0.48 · 构建 ' + str(build))
    stamp = json.loads((base/'frozen.json').read_bytes())
    task = 'main' + str(build)
    assert stamp == load(task,'freeze')
    assert len(stamp['acceptance']['tools']) == 100
    joint = load(task,'joint-check')
    assert (joint['desktop'],joint['headless']) == (stamp['binary'],stamp['headless'])
    assert len(joint['suites']) == 37 and joint['packages'] == 119 and joint['toolCount'] == 100
    latest = {v['case']: v['returncode'] for v in joint['runs']}
    assert len(latest) == 13 and not any(latest.values())
    for name,digest in joint['reports'].items():
        load(task,name)
        assert INDEX[f'{task}/proof/{name}.json'] == digest
    stall = load(task,'stall-all')['gui']['stalls'][-1]
    assert stall['elapsed_ns'] >= 5e9 and stall['received_ns'] < stall['start_ns']+stall['elapsed_ns']
    assert len(stall['streams'])==2
    assert all(v['frames'] and not v['missing_frames'] for v in stall['streams'].values())
    assert load('version'+str(build),'signed-layout')['desktop']==stamp['binary']
    assert len(load('version'+str(build),'isolated')['tests']) >= 8
    return stamp


def independent(previous, current, build):
    task=f"authors{build}"
    old = load('gcold111','result')
    assert old['headlessSha256']==previous['headless']
    assert set(old['failedObservers'])=={'sameCancel','differentCancel'}
    for key in old['failedObservers']:
        assert old['waiters'][key]['before']['waiting'] == 1
    for name in ('gchain','gswap','glease','gdevice','gidentity'):
        load(name+'111','result')
    replay = load(task,'authors')
    assert (replay['desktop'],replay['host']) == (current['binary'],current['headless'])
    groups = {}
    for key,digest in replay['cases'].items():
        groups[key] = load(task,key+'/result')
        assert INDEX[task+'/proof/'+key+'/result.json']==digest
    assert len(groups)==6
    loom = groups['call_chain']
    assert loom['transferSha256']==load('gchain111','result')['transferSha256']
    assert loom['lifecycle']['repeat']['hits']==loom['lifecycle']['cold']['creates']==4
    swap = groups['alternate_backend']['swap']
    assert [r['lift'] for r in swap['allA'][:8]]==[0,2,4,6,1,3,5,7]
    assert [r['lift'] for r in swap['allB'][:8]]==[7,5,3,1,6,4,2,0]
    for edition in ('allA','allB'):
        assert swap[edition][-1]==swap[edition][2]
    for name in ('loom.cloth','loom.swatch','loom.draft'):
        assert swap['initial'][name]==swap['both'][name]
        assert swap['initial'][name][0]['fileSHA256']==loom['transferSha256'][name+'.cti']
    assert groups['pool_lifetime']['passed']
    grey=groups['pool_lifetime']['resources']
    assert grey['shared']['entries'][0]['bytes']==524320 and grey['warning']['entries'][0]['bytes']==32
    pool=groups['external_device']['snapshots']
    assert pool['twoConsumers']['leases']==2 and pool['oneLeftBeyondDelay']['leases']==1
    assert pool['twoConsumers']['knownBytes']==1048576 and pool['twoConsumers']['unknownCount']==1
    assert pool['idleTimer']['knownBytes']==0 and pool['idleTimer']['bytes']==424
    change=groups['identity_review']['change']
    assert change['before']==change['undo'] and change['before']['pieces']==13 and change['after']['pieces']==19
    for case in ('stock','edge','order'):
        assert 'Compositions/5.cut /roll' in groups['identity_review']['offline'][case]['message']
    cold=groups['cold_start']
    assert not cold['failedObservers'] and cold['headlessSha256']==current['headless']
    for key in old['failedObservers']:
        assert cold['waiters'][key]['before']['waiting']==1


def replace(current, build):
    task=f"sync{build}"
    result = load(task,'backend-replace')
    assert result['host']==current['headless'] and result['desktop']==current['binary']
    assert len(result['archives']) >= 3 and len(result['upper']) == 4
    assert all(row['ctis']==result['upper'] for row in result['archives'])
    assert [len(images) for images in result['cache']]==[4,2,0]
    assert [v['output']['value'] for v in result['gui']]==[30,50,70]
    for phase in ('restart','restore'):
        checks=sorted((v['release'],[c['value'] for c in v['values']]) for v in result['checks'] if v['phase']==phase)
        assert checks==[(1,[21,21]),(2,[35,35]),(3,[49,49])]
    stats=result['resources']
    assert stats['retired']['creates']==stats['survivors']['creates']
    assert stats['survivors']['hits']-stats['retired']['hits']==8
    assert stats['trim']['creates']==stats['trim']['destroys'] and not stats['trim']['bytes']
    voice = load('mlx111',f'signed{build}/voice-provider')
    assert voice['host']==current['headless']
    for name in ('ct.subtitle','ct.tts'):
        assert voice['cpu']['installed'][name]==voice['mlx']['installed'][name]
    assert voice['cpu']['installed']['ct.speech'] != voice['mlx']['installed']['ct.speech']
    assert 'ct.mlx' not in voice['cpu']['dependencies'] and not voice['cpu']['owners']
    for k in ('pcm','text'):
        assert voice['cpu'][k]!=voice['mlx'][k]


def desktop(current, build):
    task=f"sync{build}"
    signed = load(task,'sync')
    assert signed['desktop']==current['binary'] and signed['continued'] and signed['duplicateRejected']
    edits = load(task,'handoff')['desktop']
    assert edits['syncPoints']==2 and edits['revisions']==[1,2,3]
    assert load(task,'local-effects')['reopened']==21
    d=load(task,'decode-instances')['oneByteShort']
    last = d['samples'][-1]
    assert last['allocationDenied']==last['requests']==last['failures'] and last['requests']>0
    assert not last['bytes'] and not last['scratch']['leaks'] and not last['detached']['leaks']


def verify_ui(current, build):
    def signed(task, name):
        out=load(task, name)
        assert out['desktop']==current['binary'] and out.get('host',current['headless'])==current['headless']
        return out
    probe=load(f'meter{build}','instance-handoff')
    assert probe['headlessSha256']==current['headless'] and not probe['development']
    assert probe['before']['waiting']==3 and probe['before']['creating']==1
    a=probe['after']
    assert [a[k] for k in ('creates','requests','hits','failures','cancelled','leases')]==[1,4,2,0,1,0]
    assert len(probe['values'])==3 and not probe['trimmed']['bytes']
    r=signed(f'meter{build}','runtime-resources')['runtime']
    assert r['editedAndReadDuringDrop'] and r['viewAndWorkUnchanged']
    assert not r['trimmed']['bytes']
    assert r['afterUninstall']['bytes']==2048
    assert [e['provider'] for e in r['afterUninstall']['entries']]==['test.alpha']
    assert r['during']['destroying']==(2 if build==112 else 1)
    voice=signed('mlx111',f'signed{build}/voice-gui')
    assert voice['after']==voice['before']+1 and voice['fullPcm']
    menu=load('names111',f'signed{build}/live')
    assert menu['consistentDuringGesture'] and '重新选择' in menu['notice']
    braid=signed('review111',f'signed{build}/braid')
    for k in ('initial','current'):
        assert braid[k]==braid[k+'GUI']
    assert [braid[k]['scrapMm'] for k in ('initial','current')]==[76,10]
    comparison=signed('review111',f'signed{build}/media-review')
    assert comparison['blocks']==['image','audio','image','audio','text']
    assert comparison['amplitudes']==[.25,.5]
    prep = load('warm111ui',('112/' if build==112 else '')+'preparation')
    assert prep['host']==current['headless'] and prep['discardedPairs']==12 and prep['independentCancel']
    assert prep['pressureCancelled'] and '当前修订 2' in prep['desktop']['sample']['label']


def rerun_original():
    # The two original authors repeated their runs before the integration suite.
    initial=load('gswap111','result')
    replay=load('gswap111','signed112/result')
    assert initial.pop('release')!=replay.pop('release') and initial==replay
    original=load('gcold111','result')
    fixed=load('gcold111','candidate/result')
    assert original['ctiSha256']==fixed['ctiSha256'] and not fixed['failedObservers']
    for key in original['failedObservers']:
        assert fixed['waiters'][key]['before']['waiting']==1
        assert fixed['waiters'][key]['after']['failures']==0


def edge_cases(current):
    diag = load("sync113","diagnostics")
    assert diag["host"]==current["headless"] and diag["desktop"]==current["binary"]
    assert diag["copyUnchanged"] and diag["recoveredRevision"]==4
    for op in ("offline","import","gui-offline"):
        assert "Compositions/3.cut /rows/@right/pick" in diag["errors"][op]
    prior=load("gswap111","result")
    latest=load("gswap111","signed113/result")
    assert prior.pop("release")!=latest.pop("release") and prior==latest
    original=load("gcold111","result")
    cold=load("authors113","candidate/result")
    assert original["ctiSha256"]==cold["ctiSha256"] and cold["headlessSha256"]==current["headless"]
    assert not cold["failedObservers"]
    for key in original["failedObservers"]:
        assert cold["waiters"][key]["before"]["waiting"]==1
        assert cold["waiters"][key]["after"]["failures"]==0
    base=DIR/"meter113/proof"
    old=(base/"112-edge.log").read_text()
    assert "successorCalls=2 failures=2" in old and "trimmedWhileDelayed=1" in old
    assert "destroying=2 idle=0" in old and "3 failed" in old
    new=(base/"113-edge.log").read_text()
    assert "All 42 tests passed" in new
    for case in ("handoff cohort shares one immediate failure",
                 "handoff cohort reserves late readers", "trim keeps unrelated",
                 "handoff keeps one queue for new arrivals"):
        assert any(case in line and line.endswith('...OK') for line in new.splitlines())
    during=load('meter113','runtime-resources')['runtime']['during']
    assert during['destroying']==1 and during['idle']==1
    for path in ("112-edge.log","113-edge.log"):
        INDEX[str((base/path).relative_to(DIR))]=sha256((base/path).read_bytes()).hexdigest()


def signed_checks():
    first=release(111)
    rerun_original()
    for build in (112,113):
        seal=release(build)
        independent(first,seal,build)
        replace(seal,build)
        desktop(seal,build)
        verify_ui(seal,build)
    edge_cases(seal)
    return seal


def performance(seal):
    baseline = json.loads((RELEASES/"Cutrans 0.47 · 构建 110/frozen.json").read_bytes())
    calls=load('perf112','call-scope')
    assert [t['abi'] for t in calls['log']]==[47,48,48,47,47,48]
    for trial in calls['log']:
        exe = baseline if trial['abi']==47 else seal
        assert trial['executable']==exe['headless']
        assert trial['creates']==1 and not trial['leases']
        n=len(trial['times']['1'])
        assert n>=101 and len(trial['times']['128'])==n and trial['hits']==129*(n+5)-1
    paired=load("perf112","paired")
    assert set(paired['hashes'])=={"before","offset","recolored","inserted"}
    assert len(paired['runs'])==2
    for i in range(6):
        sample=load("perf112",f"forwarding-{i}")
        expected=baseline if i in (0,3,4) else seal
        assert sample['host']==expected['headless'] and sample['digests']==paired['hashes']
        assert sample['revisions']==1 and sample['inserted']==['ff8855']*2
        assert len(sample['timings']['observe-release'])>=51
    return baseline


def availability(current):
    offline=load('main113','offline')
    assert offline['binary']==current['binary'] and offline['appOnly'] and not offline['explicitRuntime']
    assert offline['missingEmbeddedRejected'] and offline['cold'] and offline['cold'].keys()==offline['rebuilt'].keys()
    assert set(offline['calls'])=={'gui','canvas','schema','mcp'}
    a=load("version113","signed-layout")
    assert a["inventory"]["offline"]==a["inventory"]["source"]==120
    assert [len(entry['added']) for entry in a['indirectClients']]==[4,1,0]
    for comparison in ('comparedTo111','comparedTo112'):
        assert a[comparison]['identicalFactoryCTI']==119 and not a[comparison]['changedCTI']
    assert not a['comparedTo112']['changedPackages']
    upper=load("mlx111","signed113/upstream-cti")
    assert upper['public']==upper['full']
    for name in ('ct.tts','ct.subtitle'):
        path=RELEASES/"Cutrans 0.48 · 构建 113/Plugins"/(name+'.cti')
        assert sha256(path.read_bytes()).hexdigest()==upper['public'][name]
    graph=load("mlx111","signed113/voice-instances")['speechRequires']
    assert graph['ct.speech']==['ct.mlx']
    assert graph['ct.tts']==graph['ct.subtitle']==['ct.media','ct.speech']
    assert load("version113","isolated")["archive"]==current["archive"]
    during=load("meter113","runtime-resources")["runtime"]
    assert during["rescue"]["hits"]==during["during"]["hits"]+1
    assert during["rescue"]["creates"]==during["during"]["creates"]
    assert during["partial"]["trimmed"]==during["trimmed"]["trimmed"]==1
    assert during["partial"]["idle"]==1 and not during["trimmed"]["idle"]
    speech=load('mlx111','signed113/mlx-clients')
    assert speech['host']==current['headless'] and not speech['final']['bytes']
    assert not speech['autoShrink']['entries'][0]['pool']['idleBytes']
    assert speech['quietSeconds']>=5


def voice_outputs(current):
    a=load("mlx110","voice-instances")
    b=load("mlx111","signed113/voice-instances")
    assert b['host']==current['headless'] and b["bankPcm"]==a['bankPcm']
    for section,field,count in (('takes','pcm',11),('recognition','wordsAndTiming',6)):
        assert len(a[section])==count
        for k,row in a[section].items():
            assert b[section][k][field]==row[field]
    assert b['recognition']['asr.afterQuiet']['wordsAndTiming']==a['recognition']['asr.warm']['wordsAndTiming']
    events={v['label']:v for v in b['events']}
    def pool(key):
        row,=[v for v in events[key]['entries'] if v['provider']=='ct.mlx']
        return row['pool']['idleBytes']
    for active,quiet in [('asr.rebuilt','asr.quiet'),('partial.asr','partial.quiet')]:
        assert pool(active)>0 and not pool(quiet)
        assert events[quiet]['footprintBytes']<events[active]['footprintBytes']
    assert events['asr.rebuilt']['creates']==events['asr.afterQuiet']['creates']
    assert events['asr.rebuilt']['hits']<events['asr.afterQuiet']['hits']
    assert events['partial.asr']['budgetBytes']==128*1024*1024
    reference=load('mlx111','voice-cancel-baseline')
    changed=load("mlx111","signed113/voice-cancel-current")
    assert changed['host']==current['headless'] and changed['samples']==reference['samples']
    assert len(changed['trials'])==len(reference['trials'])==24


def check_other_timings(baseline,current):
    resources=load('meter113','resource-queries')
    prep=load('warm111ui','prepare-cost')
    review=load('review111','signed113/review-timing')
    choices=load('names111','signed113/choices-10000')
    voices=load('mlx111','signed113/voice-paired')['runs']
    assert voices['current']['pcm']==voices['baseline']['pcm']
    assert len({r['output'] for v in voices.values() for r in v['rows']})==1
    assert load('mlx111','signed113/native')['dftIdentical']
    mlx=load('mlx111','signed113/mlx')
    assert mlx['baseline']['model']==mlx['current']['model']
    for case,version,stamp in [('baseline','old',baseline),('current','new',current)]:
        assert voices[case]['host']==stamp['headless']
        assert [r['mode'] for r in voices[case]['rows'][2:]] == ['rebuild','reuse','reuse','reuse']*4
        assert resources['inputs'][case]['host']==stamp['headless']
        assert prep[case]['host']==stamp['headless']
        assert review['builds'][version]['host']==stamp['headless']
    assert resources['inputs']['baseline']['source']==resources['inputs']['current']['source']
    assert prep['baseline']['source']==prep['current']['source']
    assert set(prep['cases'])=={'baseline','direct','code','sample'}
    assert len(prep['order'])>=12 and len(resources['trials'])>=18
    assert len(review['timings_ns']['new_paired'])>=40 and review['outputs']
    assert choices['rows']==10000 and choices['rounds']>=16 and choices['itemsHash']
    for name in ('member','local'):
        assert set(choices['measurements'][name])=={'Cutrans 0.47 · 构建 110','Cutrans 0.48 · 构建 113'}


def check_playback(baseline,current):
    prep=load('play111','prepare')
    assert prep['passed'] and prep['desktop']==current['binary'] and prep['headless']==current['headless']
    assert prep['empty']['state']=='closed' and prep['empty']['creates']==0
    assert prep['prewarm']['preparation']['status']=='prepared'
    assert min(prep[k]['gapNs'] for k in ('prewarm','offline'))>=40_000_000_000
    block=load('play111','first-block')
    assert block['rounds']>=4 and len(block['trials'])==7*block['rounds']
    for kind,stamp in [('reference',baseline),('release',current)]:
        app=block['releases'][kind]
        assert app['host']==stamp['headless'] and app['desktop']==stamp['binary'] and app['sdk']==stamp['archive']
    assert len(block['medianNs'])==7 and block['pcm']
    # This optional hardware stress test really did fail. Retain the exact
    # evidence and distinguish it from ordinary playback and the core suite.
    trace=load('play111','device-all-current-1798798788319116000')
    assert trace['host']==current['headless'] and trace['desktop']==current['binary']
    assert trace['passed'] is False and trace['failures']==['desktop/0']
    cold,*rest=trace['desktopTrials']
    assert cold['liveSeconds']==.3 and cold['gapNs']>=40_000_000_000
    assert not cold['callbacks'] and cold['audio']['first_signal_ns'] is None
    d=cold['device']
    s=cold['audio']
    assert s['first_block_ns'] < s['stopped_ns']
    assert s['started_ns']+s['stopped_ns'] < d['requestedNs']+d['startedNs']
    assert len(rest)==6 and all(t['callbacks']>0 and not t['underruns'] for t in rest)
    assert rest[-1]['sameProcess'] and rest[-1]['audio']['device_reused']
    LIMITS.append(dict(test='device_reuse',passed=False,case='desktop/0',
                       reason='First device callback unavailable before Stop on a cold 0.3 s trial'))
    print("设备专项未通过 · 40 秒后首次短试听在设备启动前停止。该次原始失败已记录。")
    sessions=trace['lifecycle']
    assert sessions['shared']['streams']==3 and sessions['shared']['creates']==1
    assert sessions['releaseDelayNs']>=5_000_000_000
    assert sessions['wake']['device']['generation']==2 and sessions['afterTrim']['device']['generation']==3
    assert len(trace['loads'])==12
    streams=[s for t in trace['loads'] for s in t['streams']]
    assert len(streams)==18 and all(not s['missingFrames'] and not s['underruns'] for s in streams)
    assert all(baseline['inputs'][path]==current['inputs'][path] for path in
               ('src/host/platform/audio_macos.zig','src/host/platform/audio_output.zig'))
    immediate=load('play111','device-desktop-immediate-1798798962361471000')
    short=load('play111','device-desktop-immediate-1798799004369589000')
    ready=load('play111','device-desktop-ready-1798799046407052000')
    for trial,stamp in [(immediate,baseline),(short,current),(ready,current)]:
        assert trial['host']==stamp['headless'] and trial['desktop']==stamp['binary']
        assert trial['inputs']==trace['inputs'] and trial['script']==ready['script']
        row,=trial['desktopTrials']
        assert row['gapNs']>=40_000_000_000 and row['liveSeconds']==.3
    assert immediate['passed'] and ready['passed']
    row,=ready['desktopTrials']
    assert row['device']['requestedNs']+row['device']['firstCallbackNs'] < row['audio']['started_ns']
    assert row['audio']['first_signal_ns'] and not row['underruns']
    assert not short['passed'] and short['failures']==['desktop/0']
    row,=short['desktopTrials']
    assert 0<row['time']<=.05 and row['audio']['first_signal_ns']>300_000_000
    LIMITS.append(dict(test='device_reuse --wake immediate',passed=False,case='desktop/0',
                       reason='Short trial received less than 50 ms of PCM'))
    repeat=load('play111','device-all-current-1798799090077775000')
    for key in ('inputs','desktop','host','script','revision','rounds','idleSeconds','loadSettings'):
        assert repeat[key]==trace[key]
    assert repeat['script']==sha256((ROOT/'tests/system/playback/device_reuse.py').read_bytes()).hexdigest()
    assert repeat['passed'] and not repeat['failures']
    assert len(repeat['loads'])==12 and len(repeat['desktopTrials'])==7
    assert all(row['time']>.05 and row['callbacks'] and not row['underruns'] for row in repeat['desktopTrials'])
    assert min(row['gapNs'] for row in repeat['desktopTrials'][:2])>=40_000_000_000
    measured=load('play111','device-comparison')
    assert measured['repeat']['passed'] and measured['repeat']['host']==current['headless']
    print('原脚本整套重测已通过，首次和单次冷机失败记录均保留。')


def main():
    if not __debug__:
        raise RuntimeError("Run without the Python -O switch")
    if sys.argv[1:] not in ([], ['--signed-only']):
        raise SystemExit("Pass --signed-only to check signed functional tests before the timing runs")
    current=signed_checks()
    availability(current)
    voice_outputs(current)
    timing=not sys.argv[1:]
    if timing:
        baseline=performance(current)
        check_playback(baseline,current)
        check_other_timings(baseline,current)
    subprocess.run([sys.executable,'-B',ROOT/'tests/tooling/source_layout.py'],cwd=ROOT,check=True)
    subprocess.run([sys.executable,'-B',ROOT/'tests/release_layout.py','--compare-sources'],cwd=ROOT,check=True)
    out=Path(os.environ['CUTRANS_PROOF_DIR'])/('proof.json' if timing else 'functional.json')
    summary=dict(version=current['version'],desktop=current['binary'],host=current['headless'],
                 sdk=current['archive'],performance=timing,knownFailures=LIMITS,records=INDEX)
    out.write_text(json.dumps(summary,indent=2,ensure_ascii=False,sort_keys=True)+'\n')
    print(current['version'],len(INDEX),'records verified',out)


if __name__=='__main__':
    main()
