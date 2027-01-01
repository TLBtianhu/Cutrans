"""Time a single-request stdio pipeline and compare it with the unmodified SDK."""
import base64
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter_ns as clock

import controls
import integration as it

N, W, H = 9, 3840, 2160


def raw_observe(client, target):
    # No overlapping requests. The previous, complete newline-delimited reply
    # has been consumed before sending this one. There is no pending text.
    rx = client.process.stdout.fileno()
    tx = client.process.stdin.fileno()
    start = clock()
    client.serial += 1
    args = dict(**target, stats=True, request=dict(width=W,height=H))
    req = dict(id=client.serial, method='tools/call',
               params=dict(name='observe',arguments=args), jsonrpc='2.0')
    line = (json.dumps(req,ensure_ascii=False,allow_nan=False)+'\n').encode()
    if os.write(tx,line) != len(line):
        raise IOError('short write')
    sent = clock()
    head = os.read(rx,1)  # unbuffered OS read, exactly one byte
    first = clock()
    assert head == b'{'
    parts = [head]
    while True:
        block = os.read(rx,65536)
        if not block:
            raise EOFError('incomplete response')
        parts.append(block)
        if block.endswith(b'\n'):
            break
    received = clock()
    wire = b''.join(parts)
    joined = clock()
    text = wire.decode('utf-8')
    decoded = clock()
    reply = json.loads(text)
    parsed = clock()
    assert reply['jsonrpc'] == '2.0' and reply['id'] == client.serial
    result = reply['result']
    assert not result.get('isError')
    body = {}
    for item in result['content']:
        if item['type'] == 'text':
            body.update(json.loads(item['text']))
        elif item['type'] == 'image':
            body['image'] = item['data']
    finished = clock()
    marks = [start,sent,first,received,joined,decoded,parsed,finished]
    names = ['send','wait_first_byte','read_rest','join','utf8','json','unpack']
    elapsed = {name:(hi-lo)/1e6 for name,lo,hi in zip(names,marks,marks[1:])}
    elapsed['send_to_first_byte'] = (first-start)/1e6
    elapsed['through_unpack'] = (finished-start)/1e6
    return body,elapsed,len(wire),len(parts)


def paired(client, filtered, ready, reference):
    frames = {'filtered':[], 'ready':[]}
    png = None
    for i in range(N+1):
        for name,target in ([('filtered',filtered),('ready',ready)][::(-1)**i]):
            row = {}
            for raw in ([True,False][::(-1)**(i+(name=='ready'))]):
                if raw:
                    begin = clock()
                    response,times,size,reads = raw_observe(client,target)
                    row['raw_total'] = (clock()-begin)/1e6
                    row.update(times)
                    row.update(wire_bytes=size,read_calls=reads)
                else:
                    row['sdk_total'],response = it.observe(client,target,W,H)
                stats = response['stats']
                assert stats['renders'] == 1+(name=='filtered') and stats['memoHits'] == 0
                assert (response['width'],response['height']) == (W,H)
                t = clock()
                data = base64.b64decode(response['image'],validate=True)
                if raw:
                    row['base64_outside_total'] = (clock()-t)/1e6
                if png is None:
                    assert it.pixels(response['image'],W,H) == reference
                    png = data
                assert data == png
                del data,response
            if i:
                frames[name].append(row)
    results = dict(png_sha256=it.b.sha(png),png_bytes=len(png),
                   same_png_warm_replies=4*N,arms={})
    for name,rows in frames.items():
        times = {k:it.dist([r[k] for r in rows]) for k in rows[0]
                 if k not in ('wire_bytes','read_calls')}
        results['arms'][name] = dict(timing=times, paired_raw_minus_sdk_ms=round(
            statistics.median(r['raw_total']-r['sdk_total'] for r in rows),6),rows=rows)
    return results


def main():
    assert __debug__
    prior = {f:it.b.sha((it.PROOF/f).read_bytes()) for f in ('integration.json','controls.json')}
    record = json.loads((it.PROOF/'integration.json').read_text())
    assert it.sources()==record['source'] and it.b.code_info()['sha256']==record['unchanged']
    assert all(record[k]==v for k,v in it.fingerprints().items())
    with it.workspace() as tmp:
        it.build(tmp)
        subprocess.run(['./bench',str(W),str(H),'1'],check=True,stdout=subprocess.DEVNULL)
        expected = Path('kernel.rgba').read_bytes()
        assert it.b.sha(expected) == record['sizes'][-1]['dst_rgba_sha256']
        with it.session(tmp/'wire',[]) as client:
            it.install(client,tmp,True)
            target = it.setup(client,tmp,False)
            ready = controls.precomputed(client,tmp,target['space'],expected,W,H)
            results = paired(client,target,ready,expected)
        kernel = [float(line.split()[3]) for line in Path('events.txt').read_text().splitlines()
                  if line.startswith('LUMA_MS ')]
        assert len(kernel) == 2*(N+1)
        results.update(**it.fingerprints(),width=W,height=H,python=sys.version,prior=prior,
            tests=len(Path(__file__).read_bytes().splitlines()),kernel=it.dist(kernel[2:]),
            sdk_client_sha256=it.b.sha((it.SDK/'client.py').read_bytes()),
            method='9 warm pairs per arm, alternating order after one discarded pair. '
            'SDK uses Client.call. Raw uses synchronous os.write, os.read(fd,1), then '
            'os.read(fd,65536) to newline with no pipelining. All durations are in ms. '
            'wait_first_byte starts after write. send_to_first_byte starts before request '
            'construction. Neither isolates server encoding. read_rest can overlap server '
            'production, scheduling and writing. raw_total includes cleanup after unpack. '
            'Base64 decode is outside both totals. PNG byte match checked on every response. '
            'P95 of 9 is the maximum. Per-stage medians need not add to median total.')
        assert all(it.b.sha((it.PROOF/f).read_bytes())==digest for f,digest in prior.items())
        (it.PROOF/'wire.json').write_text(json.dumps(results,indent=2)+'\n')
        for name,values in results['arms'].items():
            print(name,{k:v['p50_ms'] for k,v in values['timing'].items()},
                  values['paired_raw_minus_sdk_ms'])
        print('png',results['png_bytes'],results['png_sha256'],'kernel',results['kernel'])


if __name__ == '__main__':
    main()
