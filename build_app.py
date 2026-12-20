"""Rebuild and sign the independent macOS shell using Apple's local command-line tools."""
import os
from pathlib import Path
import plistlib
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
IDENTIFIER = 'local.shotatlas.gallery'
VERSION = '1.4.2'
NAME = 'shotAtlas'
DESKTOP = Path.home() / 'Desktop'
LEGACY = DESKTOP / '镜库.app'


def owned_app(path):
    if path.is_symlink() or not path.is_dir():
        return False
    try:
        info = plistlib.loads((path/'Contents/Info.plist').read_bytes())
        return (info.get('CFBundleIdentifier') == IDENTIFIER and
                info.get('ShotAtlasProjectRoot') == str(ROOT))
    except (OSError, plistlib.InvalidFileException):
        return False


def installed_app():
    desktop = DESKTOP / (NAME + '.app')
    if owned_app(desktop):
        return desktop
    if owned_app(LEGACY):
        return LEGACY
    return ROOT / (NAME + '.app')


APP = installed_app().with_name(NAME + '.app')


def run(*args):
    subprocess.run(list(map(str, args)), check=True, cwd=ROOT)


def make_icon(iconset, dest):
    # Modern .icns records contain PNG payloads, including the Retina variants.
    kinds = [(16, b"icp4", b"ic11"), (32, b"icp5", b"ic12"), (128, b"ic07", b"ic13"),
             (256, b"ic08", b"ic14"), (512, b"ic09", b"ic10")]
    records = bytearray()
    for size, plain, retina in kinds:
        for code, suffix in [(plain, ''), (retina, '@2x')]:
            png = (iconset / f'icon_{size}x{size}{suffix}.png').read_bytes()
            expected = size * (2 if suffix else 1)
            if struct.unpack('>II', png[16:24]) != (expected, expected):
                raise ValueError('图标尺寸错误')
            records.extend(struct.pack('>4sI', code, len(png)+8) + png)
    dest.write_bytes(struct.pack('>4sI', b'icns', len(records)+8) + records)


def build(before_install=None):
    current = installed_app()
    if APP.is_symlink() or (APP.exists() and not owned_app(APP)):
        raise RuntimeError('检测到同名应用，已停止覆盖')
    with tempfile.TemporaryDirectory(prefix='.build-', dir=ROOT) as temp:
        temp = Path(temp)
        cache = os.environ.get('SHOTATLAS_SWIFT_CACHE', str(temp/'modules'))
        compile_args = ['/usr/bin/swiftc', '-swift-version', '5', '-target',
                        'arm64-apple-macosx13.0', '-module-cache-path', cache]
        candidate = temp/APP.name
        bundle = candidate/'Contents'
        iconset = temp/'Atlas.iconset'
        for directory in [bundle/'MacOS', bundle/'Resources', iconset]:
            directory.mkdir(parents=True)
        run(*compile_args, '-parse-as-library', '-O', 'Launcher.swift', 'ElevenKeychain.swift', 'ElevenBridge.swift', 'RealtimeDisplay.swift', 'RealtimeComposition.swift', 'RealtimeFrames.swift', 'PlaybackCheck.swift', '-o', bundle/'MacOS'/'ShotAtlas')
        run(*compile_args, 'Icon.swift', '-o', temp/'make-icon')
        run(temp/'make-icon', iconset, ROOT/'web'/'shotAtlas-Icon-Orange.png')
        make_icon(iconset, bundle/'Resources'/'Atlas.icns')
        props = {
            'CFBundleIdentifier': IDENTIFIER, 'CFBundleName': NAME,
            'ShotAtlasProjectRoot': str(ROOT),
            'CFBundleDisplayName': NAME, 'CFBundleExecutable': 'ShotAtlas',
            'CFBundleDevelopmentRegion': 'zh_CN', 'CFBundlePackageType': 'APPL',
            'CFBundleInfoDictionaryVersion': '6.0', 'CFBundleShortVersionString': VERSION,
            'CFBundleVersion': '3', 'CFBundleIconFile': 'Atlas.icns',
            'LSMinimumSystemVersion': '13.0', 'NSHighResolutionCapable': True,
            'NSPrincipalClass': 'NSApplication', 'LSApplicationCategoryType': 'public.app-category.video',
            'LSMultipleInstancesProhibited': True,
            'NSAppTransportSecurity': {'NSAllowsLocalNetworking': True},
            'NSDesktopFolderUsageDescription': '只读取你选择的原片与 shotAtlas 的本机运行文件。',
            'NSDownloadsFolderUsageDescription': '读取你选择的本机拍摄素材。',
            'NSDocumentsFolderUsageDescription': '读取你选择的原片目录与参考图。',
            'NSRemovableVolumesUsageDescription': '读取你在外接盘上选择的拍摄素材。',
        }
        (bundle/'Info.plist').write_bytes(plistlib.dumps(props))
        run('/usr/bin/codesign', '--force', '--sign', '-', '--timestamp=none', candidate)
        run('/usr/bin/codesign', '--verify', '--strict', candidate)
        if before_install is not None:
            before_install()
        previous = temp/'previous.app'
        if current.exists():
            if not owned_app(current) or (current != APP and (APP.exists() or APP.is_symlink())):
                raise RuntimeError('应用安装位置发生变化，已停止覆盖')
            current.rename(previous)
        try:
            candidate.rename(APP)
        except Exception:
            if previous.exists() and not APP.exists():
                previous.rename(current)
            raise
        print(APP)


if __name__ == '__main__':
    build()
