"""Verify the frozen 0.47 local release and its original, separate test receipts.

Run inside the release task on the original machine. This is a consistency
check, not a replay. For a new run see tests/integration/README.md.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
RECORDS = ROOT / '.local/task-records'
D = ROOT / 'out/releases/Cutrans 0.47 · 构建 110'


def main():
    subprocess.run([sys.executable, '-B', 'tests/release_layout.py', '--compare-sources'],
                   cwd=ROOT, check=True)
    subprocess.run([sys.executable, '-B', 'tests/tooling/source_layout.py'], cwd=ROOT, check=True)
    stamp = json.loads((D/'frozen.json').read_bytes())
    index = {}

    def load(group, name):
        file = RECORDS/(group+'110')/'proof'/(name+'.json')
        content = file.read_bytes()
        index[str(file.relative_to(RECORDS))] = sha256(content).hexdigest()
        return json.loads(content)

    joint = load('main','joint-check')
    assert (joint['desktop'],joint['headless']) == (stamp['binary'],stamp['headless'])
    assert len(joint['suites']) == 37 and joint['packages']==119 and joint['toolCount']==99
    assert len(joint['runs'])==13 and all(not v['returncode'] for v in joint['runs'])
    for name, digest in joint['reports'].items():
        load('main',name)
        assert index['main110/proof/'+name+'.json']==digest,name
    stall = load('main','stall-all')['gui']['stalls'][-1]
    assert stall['elapsed_ns'] >= 5e9 and stall['received_ns'] < stall['start_ns']+stall['elapsed_ns']
    assert len(stall['streams'])==2
    assert all(v['frames'] and not v['missing_frames'] for v in stall['streams'].values())
    assert load('version','signed-layout')['desktop']==stamp['binary']
    txn = load('trans','signed/transactions')
    assert txn['host']==stamp['headless'] and len(txn['rejected'])==24 and txn['final']==106
    assert load('trans','signed/member-origins')['rejected']=={'open':'RebindRequired','env.import':'RebindRequired'}
    assert load('trans','signed/forwarded')['rejected']['missingKey']=='MissingLocationMember'
    stages = load('desktop','signed/insert-plugin')
    assert [stages[k] for k in ('original','afterChain','afterOne')]==[12,26,33]
    framing=load('desktop','signed/output-framing')
    assert framing['adoptedRevision']==framing['exportRevision']+1 and framing['reusedPathRejected']
    assert len(framing['frames'])==8
    fx = load('fx','local-effects')
    assert fx['desktop']==framing['desktop']==stages['desktop']==stamp['binary']
    assert fx['reopened']==21

    files=load('compare','output-files')
    assert files['cancelled'] and files['reopened']
    for key in ('MOV','WAV','GLB','SRT','MIDI'):
        assert files[key]['assetCount']==len(files[key]['sha256'])>0
    assert files['long-video']['files'][0]['bytes'] > 512<<20
    sdk=load('export','output-sdk')
    assert all(sdk[k]['files'][0]['bytes']>4<<30 for k in ('ct.edit-large','ct.mixer-large'))
    pair=load('compare','paired')['runs']
    a,b=[pair[k] for k in sorted(pair)]
    assert [a['revisions'],b['revisions']]==[6,1]
    assert a['inserted']==['ff8855','3366cc'] and b['inserted']==['ff8855','ff8855']
    modes=load('compare','export-modes')['runs']
    assert set(modes)=={'current','previous','direct'} and all(len(v)==6 for v in modes.values())
    assert len({tuple(x['streams']) for vals in modes.values() for x in vals})==1
    assert len({x['sha256'] for case in ('current','direct') for x in modes[case]})==1
    assert all(x['revisions']==int(k!='direct') for k,rows in modes.items() for x in rows)
    for label in ('baseline','current'):
        voice=load('mlx','voice-cancel-'+label)
        assert len(voice['trials'])==24
    assert voice['host']==stamp['headless']
    assert load('mlx','voice-paired')['runs']
    assert load('startup','wave-'+stamp['headless'][:12])['host']==stamp['headless']
    cold=load('startup','first-block')
    assert len(cold['trials'])==24 and len(cold['medianNs'])==6
    assert cold['releases']['release']['host']==stamp['headless']
    load('startup','device-comparison')
    device, = (RECORDS/'startup110/proof').glob('device-all-current-*.json')
    audio=load('startup', device.stem)
    assert audio['passed'] and not audio['failures'] and audio['desktop']==stamp['binary']
    assert len(audio['loads'])==12 and all(not t['underruns'] for t in audio['desktopTrials'])

    layers=load('glayers','results')
    assert layers['adjusted'][0][0]==219 and layers['afterCut'][0][0]==195 and layers['styleBytes']==0
    eq=load('gtracks','track_eq')
    assert eq['tracks100']['changed']==eq['tracks101']['changed']==['tr43']
    assert eq['blocks']['exactWords']==62 and eq['CUT']['reopened']==2
    press=load('gcollection','catalog')
    assert [press[k]['copies'] for k in ('before','rebound','undone')]==[10,25,10]
    lamps=load('gchanges','handoff')
    assert lamps['missingAck']['err']=='RebindRequired' and lamps['noteConflict']['err']=='Conflict'
    assert lamps['desktop']['revisions']==[1,2,3]
    pool=load('gpool','shared')
    assert pool['success'] and pool['both']['hits']==19 and pool['both']['creates']==1
    assert pool['plainBusy']['leases']==pool['criticalBusy']['leases']==2 and pool['nativeAfterWarning']['beforeCache']==0
    output=load('goutput','check')
    assert output['passed'] and output['big']['bytesEach']>512<<20 and output['spaceClosedDuringWrite']
    summary=dict(build=joint['build'],desktop=joint['desktop'],host=joint['headless'],
                 reports=index, authors=6, suites=len(joint['suites']))
    (Path(os.environ['CUTRANS_PROOF_DIR'])/'acceptance.json').write_text(
        json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(joint['build'], '已核对 6 组作者、37 组回归和',len(index),'份实测记录')


if __name__=='__main__':
    main()
