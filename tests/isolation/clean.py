"""macOS recipient isolation and cache inspection for tests/system/frozen.py."""
import hashlib
import struct


PROFILE = '''(version 1)
(allow default)
(deny process-fork process-exec*)
(allow process-exec* (literal (param "MAIN")))
(deny file-read* file-write*)
(allow file-read* (subpath "/System") (subpath "/usr/share") (subpath "/usr/lib")
  (subpath "/private/etc") (subpath "/private/var/db") (literal "/"))
(allow file-read* file-write* (subpath (param "ROOT")) (subpath "/dev"))
(deny network*)'''


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def command(main, stage, port=None):
    profile = PROFILE
    if port is not None:
        profile += f'\n(allow network-outbound (remote tcp "localhost:{int(port)}"))'
    return ['/usr/bin/sandbox-exec', '-D', 'MAIN='+str(main), '-D', 'ROOT='+str(stage),
            '-p', profile, str(main)]


def recipient_env(stage):
    return {'HOME':str(stage), 'CFFIXED_USER_HOME':str(stage),
            'TMPDIR':str(stage)+'/', 'PATH':'/no-tools',
            'CUTRANS_HOME':str(stage/'User')}


def code_hash(data):
    # The linker may issue a different LC_UUID after re-linking. Compare actual
    # instructions as well as retaining both complete artifact digests.
    assert data[:8] == b'\xcf\xfa\xed\xfe\x0c\0\0\x01', 'expected arm64 Mach-O'
    ncmds = struct.unpack_from('<I',data,16)[0]
    pos = 32
    for _ in range(ncmds):
        cmd,size = struct.unpack_from('<II',data,pos)
        if cmd == 0x19:  # LC_SEGMENT_64
            sections = struct.unpack_from('<I',data,pos+64)[0]
            for i in range(sections):
                section = pos+72+80*i
                if data[section:section+16].rstrip(b'\0') == b'__text':
                    length,offset = struct.unpack_from('<QI',data,section+40)
                    assert length > 0 and offset+length <= len(data)
                    return hashlib.sha256(data[offset:offset+length]).hexdigest()
        pos += size
    raise AssertionError('missing machine code')


def native(home):
    files = {}
    for f in sorted((home/'Cache').rglob('*')):
        if f.suffix not in ('.o','.dylib') or not f.is_file():
            continue
        files[str(f.relative_to(home))] = dict(sha256=digest(f),mtime=f.stat().st_mtime_ns,
                                              bytes=f.stat().st_size,text_sha256=code_hash(f.read_bytes()))
    return files
