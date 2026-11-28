"""Тесты атомарной работы с JSON (шаг 3)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.jsonio import read_json, write_json_atomic


def test_roundtrip(tmp_path: Path) -> None:
    """Данные с кириллицей читаются без потерь."""
    path = tmp_path / "data.json"
    payload = {"имя": "сервер", "значение": 42, "флаг": True}
    write_json_atomic(path, payload)
    assert read_json(path) == payload


def test_creates_parent_directories(tmp_path: Path) -> None:
    """Запись создаёт недостающие каталоги."""
    path = tmp_path / "a" / "b" / "data.json"
    write_json_atomic(path, {"ok": True})
    assert path.is_file()


def test_overwrites_existing_file(tmp_path: Path) -> None:
    """Повторная запись заменяет содержимое целиком."""
    path = tmp_path / "data.json"
    write_json_atomic(path, {"version": 1})
    write_json_atomic(path, {"version": 2})
    assert read_json(path) == {"version": 2}


def test_no_temporary_files_left(tmp_path: Path) -> None:
    """После записи в каталоге остаётся только целевой файл."""
    write_json_atomic(tmp_path / "data.json", {"ok": True})
    assert [item.name for item in tmp_path.iterdir()] == ["data.json"]


def test_private_permissions(tmp_path: Path) -> None:
    """Приватный файл доступен только владельцу на POSIX."""
    if os.name != "posix":
        pytest.skip("Права 0600 проверяются только на POSIX")
    path = write_json_atomic(tmp_path / "secret.json", {"k": "v"}, private=True)
    assert path.stat().st_mode & 0o777 == 0o600


def test_missing_file_raises(tmp_path: Path) -> None:
    """Отсутствующий файл даёт FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        read_json(tmp_path / "absent.json")


def test_invalid_json_raises(tmp_path: Path) -> None:
    """Битый JSON даёт JSONDecodeError."""
    path = tmp_path / "bad.json"
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        read_json(path)
