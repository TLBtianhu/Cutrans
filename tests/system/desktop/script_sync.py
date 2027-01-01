"""Exercise a one-shot handoff without a session, plugin or active window."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'tools'))
from freeze import app, binary, release, save, sha
sys.path.insert(0, str(release / 'SDK' if len(sys.argv) == 1 else ROOT / 'sdk'))
from automation import Pause


def test(gui, tmp):
    env = dict(os.environ, CUTRANS_HOME=str(tmp / 'home'), HOME=str(tmp),
               CFFIXED_USER_HOME=str(tmp), TMPDIR=str(tmp) + '/')
    def launch(script):
        return [gui, '--studio', '--silent', '--nanoui-script=' + script,
                '--nanoui-snapshot=' + str(tmp / 'shot.png')]

    ready = Pause(tmp)
    reached = tmp / 'next.json'
    with subprocess.Popen(launch(ready.step + ';targets:' + str(reached)), cwd=tmp, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            ready.wait(p)
            assert not reached.exists()
            ready.resume()
            try:
                ready.resume()
            except FileExistsError:
                pass
            else:
                raise AssertionError("duplicate signal accepted")
            out, err = p.communicate(timeout=20)
            assert not p.returncode and reached.stat().st_size > 2, (out, err)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
    rejected = []
    for step, reason in ((ready.step, 'PathAlreadyExists'), (Pause(tmp, timeout=.1).step,'SyncTimeout'),
                          ('sync:nan,/tmp', 'BadSync'), ('sync:1,relative', 'BadSync')):
        reached.unlink(missing_ok=True)
        failed = subprocess.run(launch(step + ';targets:' + str(reached)), cwd=tmp, env=env,
                                capture_output=True, timeout=20)
        assert not reached.exists() and reason.encode() in failed.stderr, (reason,failed.stderr[-600:])
        rejected.append(reason)
    return dict(desktop=sha(gui), continued=True, duplicateRejected=True, stopped=rejected)


if __name__ == '__main__':
    with TemporaryDirectory(dir=os.environ['CUTRANS_SCRATCH_DIR']) as tmp:
        gui = release/app/binary if len(sys.argv) == 1 else Path(sys.argv[1]).resolve()
        record = test(gui, Path(tmp))
        print(record)
        save(Path(os.environ['CUTRANS_PROOF_DIR']) / 'sync.json', record)
