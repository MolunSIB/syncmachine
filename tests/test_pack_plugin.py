"""Тесты инструмента упаковки и подписи плагинов (шаг 14a-2)."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from core.plugin_package import inspect_plugin_zip
from tools.pack_plugin import PackError, main, pack_plugin


def make_source(tmp_path: Path, name: str = "demo") -> Path:
    """Каталог плагина с минимальной точкой входа."""
    root = tmp_path / name
    root.mkdir()
    (root / "plugin.py").write_text(
        "from core.plugin_base import FolderPlugin\n\nPLUGIN = None\n",
        encoding="utf-8",
    )
    return root


def test_pack_signed_plugin(tmp_path: Path) -> None:
    """Пакет подписывается, ключ создаётся при первом запуске."""
    source = make_source(tmp_path)
    output = tmp_path / "dist" / "demo.zip"
    key = tmp_path / "signing.key"

    result = pack_plugin(source, output, key_path=key, version="1.2.3")

    assert result.signed is True
    assert result.key_created is True
    assert result.files == 1
    assert key.is_file()
    assert output.is_file()
    inspection = inspect_plugin_zip(output)
    assert inspection.signed is True
    assert inspection.signature_valid is True
    assert inspection.fingerprint == result.fingerprint
    assert inspection.manifest.version == "1.2.3"


def test_pack_reuses_existing_key(tmp_path: Path) -> None:
    """Повторная упаковка использует тот же ключ."""
    source = make_source(tmp_path)
    key = tmp_path / "signing.key"
    first = pack_plugin(source, tmp_path / "a.zip", key_path=key)
    second = pack_plugin(source, tmp_path / "b.zip", key_path=key)

    assert first.key_created is True
    assert second.key_created is False
    assert first.fingerprint == second.fingerprint


def test_pack_unsigned_plugin(tmp_path: Path) -> None:
    """Флаг --unsigned оставляет пакет без подписи."""
    source = make_source(tmp_path)
    result = pack_plugin(
        source,
        tmp_path / "demo.zip",
        key_path=tmp_path / "signing.key",
        unsigned=True,
    )

    assert result.signed is False
    assert result.fingerprint is None
    assert not (tmp_path / "signing.key").exists()
    assert inspect_plugin_zip(result.path).signed is False


def test_pack_rejects_invalid_plugin_id(tmp_path: Path) -> None:
    """Идентификатор из имени каталога проверяется."""
    source = make_source(tmp_path, "Bad-Id")
    with pytest.raises(PackError, match="идентификатор"):
        pack_plugin(source, tmp_path / "demo.zip", unsigned=True)


def test_pack_rejects_missing_entry(tmp_path: Path) -> None:
    """Точка входа должна существовать."""
    source = make_source(tmp_path)
    with pytest.raises(PackError, match="Точка входа"):
        pack_plugin(source, tmp_path / "demo.zip", entry="missing.py", unsigned=True)


def test_pack_rejects_empty_directory(tmp_path: Path) -> None:
    """Пустой каталог упаковать нельзя."""
    source = tmp_path / "demo"
    source.mkdir()
    with pytest.raises(PackError, match="нет файлов"):
        pack_plugin(source, tmp_path / "demo.zip", unsigned=True)


def test_pack_rejects_symlink(tmp_path: Path) -> None:
    """Символические ссылки не попадают в пакет."""
    source = make_source(tmp_path)
    target = source / "link.py"
    try:
        os.symlink(source / "plugin.py", target)
    except (OSError, NotImplementedError):
        pytest.skip("символические ссылки недоступны")

    with pytest.raises(PackError, match="Символические ссылки"):
        pack_plugin(source, tmp_path / "demo.zip", unsigned=True)


def test_pack_skips_cache_files(tmp_path: Path) -> None:
    """Служебные каталоги и байткод не упаковываются."""
    source = make_source(tmp_path)
    cache = source / "__pycache__"
    cache.mkdir()
    (cache / "plugin.cpython-311.pyc").write_bytes(b"cache")
    (source / "plugin.pyc").write_bytes(b"cache")

    result = pack_plugin(source, tmp_path / "demo.zip", unsigned=True)

    assert result.files == 1
    with zipfile.ZipFile(result.path) as archive:
        names = archive.namelist()
    assert names == ["plugin.json", "plugin.py"]


def test_cli_packs_plugin(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Командная строка собирает пакет и печатает отпечаток."""
    source = make_source(tmp_path)
    output = tmp_path / "demo.zip"

    code = main(
        [
            str(source),
            "-o",
            str(output),
            "--key",
            str(tmp_path / "signing.key"),
            "--version",
            "0.9.0",
        ]
    )

    assert code == 0
    assert output.is_file()
    captured = capsys.readouterr()
    assert "Пакет:" in captured.out
    assert "Отпечаток издателя:" in captured.out


def test_cli_reports_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Ошибка упаковки возвращает код 1 и сообщение."""
    code = main([str(tmp_path / "missing"), "-o", str(tmp_path / "demo.zip")])

    assert code == 1
    assert "Ошибка:" in capsys.readouterr().err
