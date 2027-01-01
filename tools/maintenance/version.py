"""Read the current host identity without loading the build or signing tools."""
import re
from typing import NamedTuple


class HostVersion(NamedTuple):
    full: str
    build: int

    @property
    def series(self):
        return self.full.rsplit(".", 1)[0]

    @property
    def app(self):
        return f"Cutrans {self.series}.app"


def host_version(root):
    source = root / "src/host/version.zig"
    if source.resolve() != source or not source.is_file():
        raise ValueError(f"需要普通版本文件 {source}")
    text = source.read_text(encoding="utf-8")
    versions = re.findall(r'^pub const version\s*=\s*"(\d+\.\d+\.\d+)";', text, re.M)
    numbers = re.findall(r"^pub const build\s*=\s*(\d+);", text, re.M)
    if len(versions) != 1 or len(numbers) != 1:
        raise ValueError(f"未能唯一确定构建号和版本 {source}")
    return HostVersion(versions[0], int(numbers[0]))
