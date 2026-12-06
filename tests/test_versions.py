"""Тесты поиска, восстановления и удаления версий Syncthing."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

import pytest

from core.config import FolderConfig
from core.errors import VersionError
from core.versions import (
    TAG_FORMAT,
    FileVersion,
    delete_version,
    parse_version_name,
    restore_version,
    scan_folder_versions,
    scan_versions,
)

FOLDER_ID = "1" * 32
OLD_FOLDER_ID = "2" * 32


def make_folder(tmp_path: Path, *, folder_id: str = FOLDER_ID, label: str = "Мир") -> FolderConfig:
    return FolderConfig(folder_id=folder_id, label=label, path=str(tmp_path / "world"))


def timestamp(tag: str) -> float:
    return datetime.strptime(tag, TAG_FORMAT).timestamp()


@pytest.mark.parametrize(
    ("name", "expected_name", "tag"),
    [
        ("world~20260101-120000.dat", "world.dat", "20260101-120000"),
        ("world.dat~20260101-120000", "world.dat", "20260101-120000"),
        ("archive.tar~20260101-120000.gz", "archive.tar.gz", "20260101-120000"),
        ("~20260101-120000.env", ".env", "20260101-120000"),
        ("notes.txt", "notes.txt", None),
        ("world~20261340-120000.dat", "world~20261340-120000.dat", None),
    ],
)
def test_parse_version_name(name: str, expected_name: str, tag: str | None) -> None:
    """Имя и время версии извлекаются из метки Syncthing."""
    parsed_name, parsed_time = parse_version_name(name)

    assert parsed_name == expected_name
    if tag is None:
        assert parsed_time is None
    else:
        assert parsed_time == timestamp(tag)


def test_scan_finds_tagged_and_trashcan_versions(tmp_path: Path) -> None:
    """Поиск видит версии с меткой и без неё, включая вложенные каталоги."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    (versions / "region").mkdir(parents=True)
    (versions / "world~20260101-120000.dat").write_text("old", encoding="utf-8")
    (versions / "world~20260102-120000.dat").write_text("newer", encoding="utf-8")
    (versions / "region" / "r.0.0~20260101-120000.mca").write_text("chunk", encoding="utf-8")
    trash = versions / "notes.txt"
    trash.write_text("trash", encoding="utf-8")
    os.utime(trash, (timestamp("20260103-120000"), timestamp("20260103-120000")))
    (versions / ".syncthing.temp").write_text("temp", encoding="utf-8")

    found = scan_folder_versions(make_folder(tmp_path))

    assert [item.original_relative for item in found] == [
        "notes.txt",
        "region/r.0.0.mca",
        "world.dat",
        "world.dat",
    ]
    assert [item.version_relative for item in found] == [
        "notes.txt",
        "region/r.0.0~20260101-120000.mca",
        "world~20260102-120000.dat",
        "world~20260101-120000.dat",
    ]
    assert [item.tagged for item in found] == [False, True, True, True]
    assert [item.version_time for item in found] == [
        timestamp("20260103-120000"),
        timestamp("20260101-120000"),
        timestamp("20260102-120000"),
        timestamp("20260101-120000"),
    ]
    assert found[1].original_path == root / "region" / "r.0.0.mca"
    assert found[2].size == len("newer")


def test_scan_without_versions_dir_is_empty(tmp_path: Path) -> None:
    """Отсутствующий ``.stversions`` — это пустая история, а не ошибка."""
    (tmp_path / "world").mkdir()

    assert scan_folder_versions(make_folder(tmp_path)) == ()


def test_scan_missing_folder_reports_failure(tmp_path: Path) -> None:
    """Отсутствующий каталог не роняет поиск по остальным папкам."""
    missing = FolderConfig(
        folder_id=OLD_FOLDER_ID,
        label="Архив",
        path=str(tmp_path / "absent"),
    )
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    (versions / "world~20260101-120000.dat").write_text("old", encoding="utf-8")

    report = scan_versions([missing, make_folder(tmp_path)])

    assert report.scanned_folders == 1
    assert len(report.failures) == 1
    assert "Архив" in report.failures[0]
    assert [item.folder_id for item in report.versions] == [FOLDER_ID]


def test_scan_can_limit_to_one_folder(tmp_path: Path) -> None:
    """Проверка одной папки не возвращает чужие версии."""
    first_root = tmp_path / "world"
    (first_root / ".stversions").mkdir(parents=True)
    (first_root / ".stversions" / "a~20260101-120000.dat").write_text("a", encoding="utf-8")
    second_root = tmp_path / "other"
    (second_root / ".stversions").mkdir(parents=True)
    (second_root / ".stversions" / "b~20260101-120000.dat").write_text("b", encoding="utf-8")
    first = make_folder(tmp_path)
    second = FolderConfig(folder_id=OLD_FOLDER_ID, label="Другая", path=str(second_root))

    report = scan_versions([first, second], folder_id=OLD_FOLDER_ID)

    assert report.scanned_folders == 1
    assert [item.original_relative for item in report.versions] == ["b.dat"]


def test_restore_tagged_version_archives_current(tmp_path: Path) -> None:
    """Восстановление заменяет файл и сохраняет текущее содержимое."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    target = root / "world.dat"
    target.write_text("current", encoding="utf-8")
    version_path = versions / "world~20260101-120000.dat"
    version_path.write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]

    restore_version(version)

    assert target.read_text(encoding="utf-8") == "old"
    assert not version_path.exists()
    archived = list(versions.glob("world~*.dat"))
    assert len(archived) == 1
    assert re.fullmatch(r"world~\d{8}-\d{6}\.dat", archived[0].name)
    assert archived[0].read_text(encoding="utf-8") == "current"


def test_restore_tagged_version_creates_missing_file(tmp_path: Path) -> None:
    """Если текущего файла нет, версия просто становится основным файлом."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    (versions / "world~20260101-120000.dat").write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]

    restore_version(version)

    assert (root / "world.dat").read_text(encoding="utf-8") == "old"
    assert list(versions.iterdir()) == []


def test_restore_trashcan_version_keeps_untagged_archive(tmp_path: Path) -> None:
    """Версия корзины заменяет файл, а прежний файл остаётся без метки."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    (root / "notes.txt").write_text("current", encoding="utf-8")
    (versions / "notes.txt").write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]

    restore_version(version)

    assert (root / "notes.txt").read_text(encoding="utf-8") == "old"
    assert (versions / "notes.txt").read_text(encoding="utf-8") == "current"
    assert [item.name for item in versions.iterdir()] == ["notes.txt"]


def test_delete_version_prunes_empty_directories(tmp_path: Path) -> None:
    """Удаление версии убирает пустые каталоги внутри ``.stversions``."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    nested = versions / "region"
    nested.mkdir(parents=True)
    path = nested / "r.0.0~20260101-120000.mca"
    path.write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]

    delete_version(version)

    assert not path.exists()
    assert not nested.exists()
    assert versions.is_dir()


def test_restore_missing_version_raises(tmp_path: Path) -> None:
    """Исчезнувшая версия даёт понятную ошибку."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    path = versions / "world~20260101-120000.dat"
    path.write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]
    path.unlink()

    with pytest.raises(VersionError, match="уже удалена"):
        restore_version(version)


def test_restore_rejects_directory_as_current(tmp_path: Path) -> None:
    """Каталог на месте текущего файла не перезаписывается."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    (root / "world.dat").mkdir()
    (versions / "world~20260101-120000.dat").write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]

    with pytest.raises(VersionError, match="каталогом"):
        restore_version(version)


def test_restore_rejects_foreign_path(tmp_path: Path) -> None:
    """Версия вне ``.stversions`` не восстанавливается."""
    root = tmp_path / "world"
    versions = root / ".stversions"
    versions.mkdir(parents=True)
    path = versions / "world~20260101-120000.dat"
    path.write_text("old", encoding="utf-8")
    version = scan_folder_versions(make_folder(tmp_path))[0]
    foreign = FileVersion(
        folder_id=version.folder_id,
        folder_label=version.folder_label,
        folder_path=version.folder_path,
        original_path=version.original_path,
        version_path=version.version_path,
        original_relative="../escape.dat",
        version_relative=version.version_relative,
        size=version.size,
        modified=version.modified,
        version_time=version.version_time,
        tagged=version.tagged,
    )

    with pytest.raises(VersionError, match="не похож"):
        restore_version(foreign)

    assert root.joinpath("..", "escape.dat").exists() is False
