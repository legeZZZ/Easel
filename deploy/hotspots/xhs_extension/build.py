"""Build an unpackable Chrome extension ZIP using only the Python standard library."""
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parent
manifest = json.loads((root / 'manifest.json').read_text())
files = ['manifest.json', 'background.js', 'batch.js', 'observer.js', 'douyin-observer.js', 'channels-observer.js', 'page.js', 'README.md', 'DOUYIN.md', 'CHANGELOG.md']
output = root / 'dist' / f"xhs_extension-{manifest['version']}.zip"
output.parent.mkdir(exist_ok=True)
with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
    for name in files:
        archive.write(root / name, f'xhs_extension/{name}')
print(output)
