# -*- mode: python ; coding: utf-8 -*-
"""Сборка одного исполняемого файла SyncMachine для Windows и Linux."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(SPECPATH).resolve()
VERSION_FILE = os.environ.get("SYNCMACHINE_VERSION_FILE") or None
BINARY_NAME = "syncthing.exe" if os.name == "nt" else "syncthing"
SYNCTHING = ROOT / "vendor" / "syncthing" / BINARY_NAME
ICON_NAME = "icon.ico" if os.name == "nt" else "icon.png"

if not SYNCTHING.is_file():
    raise SystemExit(f"Не найден vendor/syncthing/{BINARY_NAME}")

analysis = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[(str(SYNCTHING), "syncthing")],
    datas=[
        (str(ROOT / "locales"), "locales"),
        (str(ROOT / "licenses"), "licenses"),
        (str(ROOT / "assets" / "icon.png"), "assets"),
    ],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pytest", "pytestqt"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(analysis.pure)

exe = EXE(
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="SyncMachine",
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
    icon=str(ROOT / "assets" / ICON_NAME),
    version=VERSION_FILE if os.name == "nt" else None,
)
