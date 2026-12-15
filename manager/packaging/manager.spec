# PyInstaller spec for bp-deploy-manager.exe (one file). Build on Windows from the repository root:
#
#   py -3.11 -m venv .venv && .venv\Scripts\activate
#   pip install -r manager/requirements.txt pyinstaller
#   pyinstaller manager/packaging/manager.spec
#
# Output: dist\bp-deploy-manager.exe. See BUILD.md in this directory for the check list.
# The exe bundles: the static web screens (manager/web), catalog/*.yaml, the bpdeploy package (validation, secret
# derivation, inventory) and pyVmomi. ovftool is NOT bundled and not needed.
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

HERE = SPECPATH  # manager/packaging
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))

datas = [
    (os.path.join(ROOT, "manager", "web"), os.path.join("manager", "web")),
    (os.path.join(ROOT, "catalog"), "catalog"),
]
binaries = []
hiddenimports = (
    collect_submodules("manager")
    + collect_submodules("bpdeploy")
    + ["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto", "uvicorn.lifespan.on", "multipart", "python_multipart"]
)
# pyVmomi loads its type modules by name at run time, so it needs everything it owns (code and data files).
for pkg in ("pyVmomi", "pyVim"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [os.path.join(HERE, "entry.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "ansible", "molecule"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="bp-deploy-manager",
    console=True,  # the console shows the start message and lets the person stop the exe (Ctrl+C)
    upx=False,
    # TODO(환경 확인): code signing (design 보안 규칙 "코드 서명을 권장"): sign dist\\bp-deploy-manager.exe with the company certificate.
)
