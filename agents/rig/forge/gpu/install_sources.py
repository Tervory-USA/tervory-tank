"""Build-only installer for verified upstream archives, including git submodules."""
import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path


def https_open(url: str, timeout: int):
    """Fetch only https:// addresses; the opener carries no file, ftp, data or plain-http handler."""
    if not isinstance(url, str) or not url.startswith("https://"):
        raise RuntimeError("Only https:// artifact addresses are allowed")
    opener = urllib.request.OpenerDirector()
    # ProxyHandler keeps the build's https proxy settings, as urlopen did.
    for handler in (urllib.request.ProxyHandler(), urllib.request.HTTPSHandler(), urllib.request.HTTPRedirectHandler(),
                    urllib.request.HTTPErrorProcessor(), urllib.request.HTTPDefaultErrorHandler()):
        opener.add_handler(handler)
    return opener.open(url, timeout=timeout)


def checked_members(packed: tarfile.TarFile, target: Path) -> list[tarfile.TarInfo]:
    """Every member must be a plain file, folder or in-tree link that lands inside target."""
    root = target.resolve()
    members = []
    for member in packed.getmembers():
        if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
            raise RuntimeError("Archive holds a special file: " + member.name)
        path = (root / member.name).resolve()
        if not path.is_relative_to(root):
            raise RuntimeError("Archive path escaped destination: " + member.name)
        if member.issym() or member.islnk():
            base = path.parent if member.issym() else root
            if not (base / member.linkname).resolve().is_relative_to(root):
                raise RuntimeError("Archive link escaped destination: " + member.name)
        members.append(member)
    return members


def install(row, destination, strip_root=True):
    with tempfile.TemporaryDirectory() as directory:
        archive = Path(directory) / "source.tar.gz"
        digest, size = hashlib.sha256(), 0
        with https_open(row["url"], timeout=120) as source, archive.open("wb") as output:
            while chunk := source.read(1024 * 1024):
                output.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        if digest.hexdigest() != row["sha256"] or ("size" in row and size != row["size"]):
            raise ValueError("Upstream source checksum mismatch")
        unpacked = Path(directory) / "unpacked"
        with tarfile.open(archive) as source:
            source.extractall(unpacked, members=checked_members(source, unpacked), filter="data")
        roots = list(unpacked.iterdir())
        origin = roots[0] if strip_root and len(roots) == 1 and roots[0].is_dir() else unpacked
        shutil.copytree(origin, destination, dirs_exist_ok=True)


if __name__ == "__main__":
    root = Path("/opt")
    manifest = json.loads(Path(sys.argv[1]).read_text())
    if isinstance(manifest, dict):
        install(manifest, root / "meshroom")
    else:
        for row in manifest:
            install(row, root / row["destination"])
