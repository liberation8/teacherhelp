# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for TeacherHelper (Windows x64, single-file, windowed).

Build from the repository root:
    pwsh -NoProfile -File scripts\build_exe.ps1
or directly:
    .venv\Scripts\python.exe -m PyInstaller --noconfirm --clean ^
        --distpath dist --workpath build\teacher_helper_onefile ^
        packaging\teacher_helper_onefile.spec

Output: dist\TeacherHelper.exe (single file; rename/copy freely).
The Vosk offline model is intentionally NOT bundled.
"""

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

PROJECT_ROOT = Path(SPECPATH).resolve().parent
ENTRY_SCRIPT = PROJECT_ROOT / "app" / "__main__.py"
ICON_FILE = PROJECT_ROOT / "assets" / "icon.ico"
ASSETS_DIR = PROJECT_ROOT / "assets"
NOTICES_FILE = PROJECT_ROOT / "THIRD_PARTY_NOTICES.md"

hiddenimports = [
    # Runtime third-party modules (some are imported lazily inside functions).
    "vosk",
    "sounddevice",
    "_cffi_backend",
    "certifi",
    "httpx",
    "httpcore",
    "h11",
    "anyio",
    "cryptography",
    # QR-code rendering for the OAuth scan-login dialog (pure Python).
    "segno",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    # Application modules resolved through importlib.import_module or imported
    # only inside functions (not visible to static analysis). Listed explicitly
    # so the frozen build keeps WorkBuddy accounts, local workspaces and the
    # OAuth scan-login dialog available.
    "app.core.workbuddy",
    "app.core.workspaces",
    "app.ui.agent_widgets",
    "app.ui.oauth_dialog",
]

# Pygments resolves lexers/styles/formatters dynamically by module name.
hiddenimports += collect_submodules("pygments.lexers")
hiddenimports += collect_submodules("pygments.styles")
hiddenimports += collect_submodules("pygments.formatters")

datas = []
# CA bundle (cacert.pem) used by httpx / certifi for TLS verification.
datas += collect_data_files("certifi")
# Application assets next to the bundled internal data directory.
if ASSETS_DIR.is_dir():
    datas += [(str(ASSETS_DIR), "assets")]
# License notices travel inside the single-file archive as well.
if NOTICES_FILE.is_file():
    datas += [(str(NOTICES_FILE), ".")]

binaries = []
# Vosk native DLLs (libvosk.dll, libgcc_s_seh-1.dll, libstdc++-6.dll,
# libwinpthread-1.dll). sounddevice/portaudio, PySide6 and cryptography are
# handled by the PyInstaller hooks for those packages.
binaries += collect_dynamic_libs("vosk")

a = Analysis(
    [str(ENTRY_SCRIPT)],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "PIL"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TeacherHelper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON_FILE),
)
