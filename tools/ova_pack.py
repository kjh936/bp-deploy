"""OVA packaging without ovftool: SHA-256 manifest (.mf) + tar (design "이미지 제작 메뉴").

An OVA is a plain tar whose first member is the .ovf. The .mf lists SHA-256 of every other file.
Python 3.9 compatible, standard library only.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tarfile


def sha256_file(path: str, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def write_manifest(mf_path: str, files: list[str]) -> None:
    """OVF manifest lines: SHA256(<name>)= <hex>. Names are relative (base names)."""
    lines = [f"SHA256({os.path.basename(f)})= {sha256_file(f)}\n" for f in files]
    with open(mf_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(lines)


def write_sha256_sidecar(path: str) -> str:
    """Write `<path>.sha256` in `sha256sum` format and return its path."""
    side = path + ".sha256"
    with open(side, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f"{sha256_file(path)}  {os.path.basename(path)}\n")
    return side


def make_ova(ovf_path: str, disk_paths: list[str], ova_path: str) -> str:
    """Create manifest next to the .ovf and tar [ovf, mf, disks...] into ova_path (ovf first)."""
    base = os.path.splitext(ovf_path)[0]
    mf_path = base + ".mf"
    write_manifest(mf_path, [ovf_path] + list(disk_paths))
    members = [ovf_path, mf_path] + list(disk_paths)
    tmp = ova_path + ".part"
    with tarfile.open(tmp, "w", format=tarfile.USTAR_FORMAT) as tar:
        for member in members:
            info = tar.gettarinfo(member, arcname=os.path.basename(member))
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            with open(member, "rb") as fh:
                tar.addfile(info, fh)
    os.replace(tmp, ova_path)
    return ova_path


def verify_ova(ova_path: str) -> list[str]:
    """Return problems: ovf not first, missing mf, hash mismatch. Empty list means OK."""
    problems: list[str] = []
    with tarfile.open(ova_path, "r") as tar:
        names = tar.getnames()
        if not names or not names[0].endswith(".ovf"):
            problems.append("첫 번째 항목이 .ovf가 아닙니다")
        mfs = [n for n in names if n.endswith(".mf")]
        if not mfs:
            problems.append(".mf 파일이 없습니다")
            return problems
        manifest = tar.extractfile(mfs[0])
        if manifest is None:
            return problems + [".mf를 읽을 수 없습니다"]
        for line in manifest.read().decode("utf-8").splitlines():
            if not line.startswith("SHA256(") or ")= " not in line:
                continue
            name, expected = line[len("SHA256("):].split(")= ", 1)
            member = tar.extractfile(name)
            if member is None:
                problems.append(f"manifest에 있는 {name}가 OVA에 없습니다")
                continue
            digest = hashlib.sha256()
            for block in iter(lambda m=member: m.read(1024 * 1024), b""):
                digest.update(block)
            if digest.hexdigest() != expected.strip():
                problems.append(f"{name}의 SHA-256이 manifest와 다릅니다")
    return problems


def ovftool_validate(ovf_path: str) -> int | None:
    """Run `ovftool --schemaValidate` only when ovftool exists. None when it is not installed."""
    exe = shutil.which("ovftool")
    if exe is None:
        return None
    return subprocess.run([exe, "--schemaValidate", ovf_path], check=False).returncode  # noqa: S603
