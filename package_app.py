"""After build_app.py, run with standalone Python 3.12:
python3 package_app.py path/to/prepared/runtime new-output-folder
Only the source paths listed below and a clean package_runtime.py output are used.
"""
import argparse
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
MODULES = """
action_worker adapt build_app catalog cli director encoder encoder_batch engine events exporter fusion
identity_v2 ingest_pipeline ingest_preview library_rules media_tools model_hub model_lifecycle ops
performance_meter picture_index reference_rank retrieval scene_fields semantic server sku storage
storage_fixtures storage_manager studio studio_asr studio_folder studio_mcp studio_optional
studio_pcm studio_proxy studio_render studio_smart studio_tools studio_voice studio_words
timeline vectors visual_traits
""".split()


def package(runtime, destination):
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("Use Python 3.12.")
    runtime = runtime.resolve()
    if (not (runtime / 'THIRD_PARTY.txt').is_file() or
            not (runtime / 'py/bin/python3').is_file() or
            any((runtime / 'bin' / t).exists() for t in ('ffmpeg', 'ffprobe')) or
            any(p.is_symlink() or p == runtime / 'models' or p.name in ('__pycache__', '.env', 'session.json')
                or p.suffix in ('.log', '.sqlite3', '.pyc', '.safetensors') for p in runtime.rglob('*'))):
        raise SystemExit('Expected a clean package_runtime.py output.')
    destination.mkdir(parents=True, exist_ok=False)
    bundle = destination / 'shotAtlas.app'
    shutil.copytree(ROOT / bundle.name, bundle)
    plist = bundle / 'Contents/Info.plist'
    info = plistlib.loads(plist.read_bytes())
    info.pop('ShotAtlasProjectRoot', None)
    info.update(ShotAtlasStandalonePackage=True, LSMinimumSystemVersion='26.0',
                CFBundleIdentifier='local.shotatlas.gallery.standalone')
    plist.write_bytes(plistlib.dumps(info))
    work = bundle / 'Contents/Resources/Workspace'
    work.mkdir()
    shutil.copytree(runtime, work / 'runtime', copy_function=shutil.copy)
    for pattern in ('web/*.js', 'web/*.css', 'web/index.html', 'web/shotAtlas-*.png',
                    'soundbank/*.wav', 'soundbank/LICENSE.txt', 'atlas'):
        for f in ROOT.glob(pattern):
            if f.is_symlink():
                raise ValueError(f)
            out = work / f.relative_to(ROOT)
            out.parent.mkdir(exist_ok=True)
            shutil.copy(f, out)
    # Keep Python source readable. Include the license even if only the app is copied.
    for name in MODULES:
        shutil.copy(ROOT / (name + '.py'), work)
    for path in (bundle / 'Contents/Resources', destination):
        shutil.copy(ROOT / 'LICENSE', path)
        for notice in ('README.md', 'LICENSES.txt'):
            (path / 'notices').mkdir(exist_ok=True)
            shutil.copy(ROOT / 'notices' / notice, path / 'notices')
    shutil.copy(ROOT / 'notices/ffmpeg-9.0.2.tar.xz', destination / 'notices')
    shutil.copy(ROOT / '先读我.txt', destination)
    shutil.copy(ROOT / '使用说明.md', destination)
    subprocess.run(['/usr/bin/codesign', '--force', '--sign', '-', '--timestamp=none', bundle], check=True)
    subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '--deep', bundle], check=True)
    print(bundle)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    package(args.runtime, args.output.resolve())
