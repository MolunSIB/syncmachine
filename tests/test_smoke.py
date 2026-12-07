"""Проверка целостности каркаса проекта (шаг 1)."""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

import pytest

import core
from core.version import APP_VERSION

PROJECT_ROOT = Path(__file__).resolve().parents[1]

MODULES = [
    "core.paths",
    "core.security",
    "core.errors",
    "core.logging_setup",
    "core.identity",
    "core.peer_store",
    "core.config",
    "core.manifest",
    "core.sync_engine",
    "core.plugin_base",
    "core.plugin_registry",
    "core.checks",
    "core.sync_meta",
    "core.bootstrap",
    "core.syncthing_install",
    "core.syncthing_manager",
    "core.version",
    "ui.setup_wizard",
    "plugins.minecraft.plugin",
    "plugins.minecraft.server_process",
    "plugins.minecraft.checks",
    "plugins.minecraft.ui",
    "ui.main_window",
    "ui.folder_dialog",
    "ui.settings_dialog",
    "ui.peers_dialog",
    "ui.notifications",
]

EXPECTED_PATHS = [
    "main.py",
    "requirements.txt",
    "pyproject.toml",
    "README.md",
    "core/__init__.py",
    "plugins/minecraft/plugin.py",
    "ui/main_window.py",
    "tests/fakes/fake_syncthing.py",
    "tools/build_arch.sh",
]


def test_version() -> None:
    """Версия ядра совпадает с версией проекта."""
    assert core.__version__ == APP_VERSION
    data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["version"] == APP_VERSION


@pytest.mark.parametrize("module_name", MODULES)
def test_module_imports(module_name: str) -> None:
    """Каждый модуль каркаса импортируется без ошибок."""
    assert importlib.import_module(module_name) is not None


@pytest.mark.parametrize("relative_path", EXPECTED_PATHS)
def test_expected_path_exists(relative_path: str) -> None:
    """Все ключевые файлы структуры на месте."""
    assert (PROJECT_ROOT / relative_path).is_file()


def test_pyproject_is_valid_toml() -> None:
    """pyproject.toml читается и содержит обязательные поля."""
    data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "syncmachine"
    assert data["project"]["requires-python"] == ">=3.11,<3.14"
    assert data["tool"]["pytest"]["ini_options"]["pythonpath"] == ["."]


def test_requirements_cover_runtime_stack() -> None:
    """requirements.txt содержит все пять рантайм-зависимостей."""
    lines = [
        line.strip()
        for line in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    names = {line.split(">=")[0].split("==")[0].lower() for line in lines}
    assert names == {"pyside6", "requests", "psutil", "cryptography", "platformdirs"}
