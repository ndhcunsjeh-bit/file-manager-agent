# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parents[1]
ENTRY = ROOT / "src" / "file_manager" / "__main__.py"
ICON = ROOT / "packaging" / "windows" / "app.ico"

hidden_imports = [
    "keyring.backends.Windows",
    "keyring.backends.fail",
    "keyring.backends.null",
]

a = Analysis(
    [str(ENTRY)],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[(str(ROOT / "src" / "file_manager" / "assets"), "file_manager/assets")],
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "_pytest",
        "coverage",
        "tkinter",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtQml",
        "PySide6.QtQuick",
    ],
    noarchive=False,
    optimize=1,
)
# Avoid bundling unrelated native libraries from the build machine's PATH
# (for example Poppler's ICU 78) as well as Qt modules this Widgets-only app
# never imports. Qt uses the Windows-provided ICU and only Core/Gui/Widgets/Svg.
DROP_BINARY_NAMES = {
    "icuuc.dll",
    "icudt78.dll",
    "libcrypto-3-x64.dll",
    "libssl-3-x64.dll",
    "opengl32sw.dll",
    "qt6network.dll",
    "qt6opengl.dll",
    "qt6pdf.dll",
    "qt6qml.dll",
    "qt6qmlmeta.dll",
    "qt6qmlmodels.dll",
    "qt6qmlworkerscript.dll",
    "qt6quick.dll",
    "qt6virtualkeyboard.dll",
    "qtnetwork.pyd",
    "qpdf.dll",
    "qtuiotouchplugin.dll",
    "qtvirtualkeyboardplugin.dll",
    "qnetworklistmanager.dll",
    "qcertonlybackend.dll",
    "qopensslbackend.dll",
    "qschannelbackend.dll",
}


def _keep_binary(entry):
    destination = str(entry[0]).replace("\\", "/").lower()
    source = str(entry[1]).replace("\\", "/").lower()
    if "openai.codexprimaryruntime" in source:
        return False
    return destination.rsplit("/", 1)[-1] not in DROP_BINARY_NAMES


a.binaries = [entry for entry in a.binaries if _keep_binary(entry)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="FileManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON),
    version=str(ROOT / "packaging" / "windows" / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FileManager",
)
