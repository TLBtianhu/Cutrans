"""Check the development tree even when no SDK archive, user or application exists."""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
from urllib.parse import unquote
import json
import os
import re
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
ZIG_PATH = re.compile(r'(?:@import|@embedFile|\bb\.path)\("([^"]+)"\)')
DOC_LINK = re.compile(r'\]\((<[^>]+>|[^()\n]+)\)')
GUIDES = (
    'AGENTS.md', 'README.md', 'docs/README.md', 'docs/开发目录.md', 'docs/开发哲学清单.md',
    'docs/开发任务与构建回收.md', 'docs/存储与分发规范.md', 'docs/插件清单.md', 'docs/插件索引.md',
    'src/README.md', 'tools/README.md', 'plugins/README.md', 'dev/README.md',
    'examples/README.md', 'tests/README.md', 'tests/integration/README.md',
    'tests/performance/README.md', 'tests/authors/README.md', 'tests/integration/cross/README.md',
    'tests/integration/guest/README.md',
)
LOCAL = ('.local', 'out', 'dev/users', 'dev/sources', 'plugins/assets', 'plugins/dist', 'vendor/native')


def check(delivery=False):
    counts = Counter()
    errors = []

    def visit(src, file, kind):
        counts[kind] += 1
        if not file.exists():
            errors.append(f"{src.relative_to(ROOT)} → {os.path.relpath(file, ROOT)}")

    for folder in ('src', 'tests', 'tools', 'sdk/api', 'sdk/validator'):
        for src in (ROOT / folder).rglob("*.zig"):
            if 'receipts' in src.parts:
                continue
            body = src.read_text()
            for match in ZIG_PATH.finditer(body):
                name = match[1]
                if match[0].startswith('@import') and not name.endswith('.zig'):
                    continue
                if body[body.rfind('\n', 0, match.start())+1:match.start()].lstrip().startswith('//'):
                    continue
                visit(src, src.parent / name, 'zigPaths')

    # Both architectures must be buildable without checking out test fixtures.
    linux = ROOT / 'tools/build/portable/linux.py'
    recipe = runpy.run_path(str(linux))
    for manifest in recipe["DEBIAN"].values():
        visit(linux, manifest, 'platformManifests')
        if not manifest.is_relative_to(linux.parent):
            errors.append(f"Linux 构建依赖在工具目录之外 {manifest}")
    for path in recipe["SOURCES"]:
        visit(linux, path, 'platformSources')

    for name in GUIDES:
        src = ROOT / name
        for raw in DOC_LINK.findall(src.read_text()):
            target = unquote(raw.strip('<>').split('#')[0])
            if not target or '://' in target or target.startswith('mailto:'):
                continue
            dest = Path(os.path.abspath(src.parent / target))
            if not delivery and any(dest.is_relative_to(ROOT / prefix) for prefix in LOCAL):
                continue
            visit(src, dest, 'guideLinks')
    if errors:
        raise ValueError("以下位置找不到目标\n" + '\n'.join(sorted(set(errors))))
    for command in (['sdk/protocol.py', '--check', '--zig', 'src/host/protocol.zig'],
                    ['tools/plugins/catalog.py', '--check']):
        subprocess.run([sys.executable, '-B', *command], cwd=ROOT, check=True)
    return dict(counts, guides=len(GUIDES), delivery=delivery)


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--delivery', action='store_true', help='同时检查本机交付和验收材料链接')
    result = check(parser.parse_args().delivery)
    print(result)
    if os.environ.get('CUTRANS_PROOF_DIR'):
        (Path(os.environ['CUTRANS_PROOF_DIR']) / 'source-layout.json').write_text(json.dumps(result) + '\n')
