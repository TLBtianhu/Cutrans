"""Run the standalone CLI in scratch and keep only its hashes and lossless PNGs."""
import json, os, struct, subprocess, sys, zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from baseline import proof, sha

def chunk(name,data):
    return struct.pack('>I',len(data))+name+data+struct.pack('>I',zlib.crc32(name+data))

def png(rgba):
    scanlines=b''.join(b'\0'+rgba[i:i+768] for i in range(0,len(rgba),768))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',192,108,8,6,0,0,0))+
            chunk(b'IDAT',zlib.compress(scanlines))+chunk(b'IEND',b''))

if __name__=='__main__':
    with TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        subprocess.run([sys.executable,'-B','baseline.py'],check=True,
                       env=dict(os.environ,CUTRANS_PROOF_DIR=tmp))
        data=(Path(tmp)/'baseline.json').read_bytes()
        base=json.loads(data)
        dest=proof/'baseline.json'
        if dest.exists():
            original=json.loads(dest.read_text())
            assert base['sources']==original['sources']
            assert base['samples'].keys()==original['samples'].keys()
        for k,r in base['samples'].items():
            raw=Path(tmp)/(k+'.rgba')
            assert sha(raw)==r['sha256']
            encoded=png(raw.read_bytes())
            image=proof/(k+'.png')
            if dest.exists():
                assert original['samples'][k]['sha256']==r['sha256']
                assert image.read_bytes()==encoded
            else:
                image.write_bytes(encoded)
        if not dest.exists(): dest.write_bytes(data)
