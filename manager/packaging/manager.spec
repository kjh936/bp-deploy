# PyInstaller spec. Build on Windows: pyinstaller manager/packaging/manager.spec
# Run from the repository root. Output: dist/bp-deploy-manager.exe
from PyInstaller.utils.hooks import collect_submodules

block_cipher = None

a = Analysis(
    ["entry.py"],
    pathex=["../.."],
    datas=[
        ("../web", "manager/web"),
        ("../../catalog", "catalog"),
    ],
    hiddenimports=collect_submodules("manager") + collect_submodules("bpdeploy") + ["uvicorn.logging", "uvicorn.loops.auto", "uvicorn.protocols.http.auto"],
    cipher=block_cipher,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz, a.scripts, a.binaries, a.zipfiles, a.datas,
    name="bp-deploy-manager",
    console=True,  # the console shows the start message and lets the person stop the exe
    upx=False,
)
