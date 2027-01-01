"""One-shot NanoUI script rendezvous. No running application needed at import."""
from pathlib import Path
import math
import time
import uuid


class Pause:
    """Wait for the desktop to reach a script position before attaching a client."""

    def __init__(self, directory, *, timeout=30):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        root = Path(directory).resolve(strict=True)
        if not root.is_dir() or ";" in str(root):
            raise ValueError("expected an existing directory without ';'")
        self._path = root / ("step-" + uuid.uuid4().hex)
        self.timeout = timeout

    @property
    def step(self):
        return f"sync:{self.timeout},{self._path}"

    def wait(self, process):
        """The timeout on this side includes any preceding script steps."""
        deadline = time.monotonic() + self.timeout
        while True:
            if process.poll() is not None:
                raise RuntimeError(f"desktop exited before handoff ({process.returncode})")
            if self._path.is_dir():
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("desktop did not reach sync")
            time.sleep(.005)

    def resume(self):
        """Called only after wait. A duplicate handoff is an error."""
        (self._path / "resume").touch(exist_ok=False)
