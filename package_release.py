"""Build an installable ZIP from the skill files in a published Git revision."""
import argparse
from io import BytesIO
from pathlib import Path
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def build(revision, output):
    root = Path(__file__).resolve().parent
    source = subprocess.check_output(
        ['git', 'archive', '--format=zip', revision, 'ai-raw-colorist/'], cwd=root
    )
    with ZipFile(BytesIO(source)) as tree, ZipFile(output, 'w') as package:
        for name in sorted(tree.namelist()):
            if name.endswith('/'):
                continue
            item = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            package.writestr(item, tree.read(name), compress_type=ZIP_DEFLATED, compresslevel=9)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--revision', default='HEAD')
    args = parser.parse_args()
    build(args.revision, args.output)
