"""Prepare media tools in a standalone workspace. --check never uses the network."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import NamedTuple
import zipfile


class Tool(NamedTuple):
    url: str
    size: int
    archive_hash: str
    member: str
    binary_hash: str


TOOLS = {
    "ffmpeg": Tool(
        "https://files.pythonhosted.org/packages/40/5c/f3d8a657d362cc93b81aab8feda487317da5b5d31c0e1fdfd5e986e55d17/imageio_ffmpeg-0.6.0-py3-none-macosx_11_0_arm64.whl",
        21113891, "b1ae3173414b5fc5f538a726c4e48ea97edc0d2cdc11f103afee655c463fa742",
        "imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v7.1",
        "6d175a4743ca50256e89a8cdd731100f9cee33bd79aeea46894d209410dc6617",
    ),
    "ffprobe": Tool(
        "https://ffmpeg.martin-riedl.de/download/macos/arm64/1737140319_7.1/ffprobe.zip",
        27492619, "7bad07c2d8c8d2b7dfa95071b9c52ee7907d3a69a3165eb2a659c26248b5b764",
        "ffprobe",
        "54b3eaddd43d64a2eccfe1140ac2cb8fa8cfa5312b4d78a90916ffb6e0a15760",
    ),
}
BREW = tuple(Path(prefix) / part for part in ("opt/ffmpeg@7/bin", "opt/ffmpeg/bin", "bin")
             for prefix in ("/opt/homebrew", "/usr/local"))
BIN = Path(__file__).resolve().parent / "runtime" / "bin"


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def usable(path, name):
    if not path.is_file() or not os.access(path, os.X_OK):
        return False
    try:
        result = subprocess.run([path, "-version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return False
    match = re.match(rb"(ffmpeg|ffprobe) version (\d+)", result.stdout)
    return result.returncode == 0 and match and match[1].decode() == name and int(match[2]) >= 7


def find_local(name):
    target = BIN / name
    candidates = [path / name for path in BREW]
    if target.is_symlink() and target.readlink() in candidates:
        if usable(target, name):
            return True
        # A Homebrew upgrade or uninstall may have left our link dangling.
        target.unlink()
    if target.is_symlink() or target.exists():
        if (not target.is_symlink() and target.is_file() and
                digest(target) == TOOLS[name].binary_hash and usable(target, name)):
            return True
        raise ValueError(f"无法验证已有工具，请先将它移出后重试。文件位置为 {target}")
    for candidate in candidates:
        if usable(candidate, name):
            target.symlink_to(candidate)
            return True
    return False


def fetch(name, stage):
    info = TOOLS[name]
    binary = stage / name
    archive = stage / (name + ".zip")
    # Use macOS TLS trust, ignore curl config, and refuse redirects.
    command = ["/usr/bin/curl", "-q", "--proto", "=https", "--fail", "--silent",
               "--connect-timeout", "15", "--max-time", "240", "--max-filesize", str(info.size),
               info.url]
    print(f"正在连接 {name} 下载源…", flush=True)
    with archive.open("xb") as dest, subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL) as request:
        total = 0
        try:
            while chunk := request.stdout.read(512 * 1024):
                total += len(chunk)
                if total > info.size:
                    raise ValueError(f"{name} 下载大小异常，已停止安装。")
                dest.write(chunk)
                print(f"正在下载 {name} · {total/1e6:.1f} / {info.size/1e6:.1f} MB", flush=True)
            if request.wait() != 0:
                raise ValueError(f"{name} 下载失败，请检查网络后重试，或用 Homebrew 安装 ffmpeg@7。")
        finally:
            if request.poll() is None:
                request.terminate()
    print(f"正在核验 {name} 安装包和可执行文件…", flush=True)
    if total != info.size or digest(archive) != info.archive_hash:
        raise ValueError(f"{name} 下载校验失败，未安装。请检查网络后重试。")
    with zipfile.ZipFile(archive) as z, z.open(info.member) as src, binary.open("xb") as dest:
        shutil.copyfileobj(src, dest)
    if digest(binary) != info.binary_hash:
        raise ValueError(f"{name} 文件校验失败，未安装。请重试。")
    binary.chmod(0o700)
    if not usable(binary, name):
        raise ValueError(f"{name} 运行失败。请检查系统版本，或安装 Homebrew ffmpeg@7 后重试。")
    # Exclusive publication. A partial download can never appear at the final path.
    os.link(binary, BIN / name)


def prepare(approved):
    if BIN.is_symlink() or BIN.parent.is_symlink() or not BIN.is_dir():
        raise ValueError("运行目录不完整，请核对安装包。")
    missing = [name for name in TOOLS if not find_local(name)]
    if not missing:
        return 0
    if not approved:
        print("MISSING " + " ".join(missing), flush=True)
        return 4
    if not set(missing).issubset(approved):
        raise ValueError("需要下载的工具已变化，请重试并重新确认。")
    if shutil.disk_usage(BIN).free < 200_000_000:
        raise ValueError("请先腾出至少 200 MB 的可用空间。")
    for name in missing:
        with tempfile.TemporaryDirectory(dir=BIN, prefix=".media-") as temp:
            fetch(name, Path(temp))
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        approved = set()
    elif sys.argv[1:2] == ["--download"] and set(sys.argv[2:]).issubset(TOOLS):
        approved = set(sys.argv[2:] or TOOLS)
    else:
        sys.exit("Use --check or --download [ffmpeg] [ffprobe].")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        sys.exit(prepare(approved))
    except ValueError as error:
        print(str(error), flush=True)
    except (OSError, KeyError, zipfile.BadZipFile):
        print("媒体工具准备失败，请检查网络、可用空间和目录权限后重试。", flush=True)
    sys.exit(1)
