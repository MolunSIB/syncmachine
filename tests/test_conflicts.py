"""Тесты поиска и разрешения конфликтных копий Syncthing."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config import FolderConfig
from core.conflicts import (
    ConflictFile,
    ConflictResolution,
    conflict_original_name,
    resolve_conflict,
    scan_conflicts,
    scan_folder_conflicts,
)
from core.errors import ConflictError

FOLDER_ID = "1" * 32
OLD_FOLDER_ID = "2" * 32


def make_folder(tmp_path: Path, *, folder_id: str = FOLDER_ID, label: str = "Мир") -> FolderConfig:
    return FolderConfig(folder_id=folder_id, label=label, path=str(tmp_path / "world"))


def make_conflict(name: str) -> ConflictFile:
    conflict_path = Path("D:/world") / name
    original_name = conflict_original_name(name)
    assert original_name is not None
    return ConflictFile(
        folder_id=FOLDER_ID,
        folder_label="Мир",
        conflict_path=conflict_path,
        original_path=conflict_path.with_name(original_name),
        relative_path=name,
        original_relative=original_name,
        size=10,
        modified=0.0,
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("world.dat.sync-conflict-20260101-120000-ABCDEFG", "world.dat"),
        ("world.sync-conflict-20260101-120000-ABCDEFG.dat", "world.dat"),
        ("world.sync-conflict-20260101-120000-ABCDEFG", "world"),
        ("archive.tar.sync-conflict-20260101-120000-ABCDEFG.gz", "archive.tar.gz"),
        ("world.dat", None),
        ("sync-conflict-20260101-120000-ABCDEFG.dat", None),
        ("world.sync-conflict-2026-ABCDEFG.dat", None),
    ],
)
def test_conflict_original_name(name: str, expected: str | None) -> None:
    """Имя исходного файла восстанавливается из копии Syncthing."""
    assert conflict_original_name(name) == expected


def test_scan_finds_conflicts_and_skips_versions(tmp_path: Path) -> None:
    """Поиск находит копии, включая вложенные, и не трогает .stversions."""
    root = tmp_path / "world"
    (root / "region").mkdir(parents=True)
    (root / ".stversions").mkdir()
    (root / "world.dat").write_text("current", encoding="utf-8")
    (root / "world.sync-conflict-20260101-120000-ABCDEFG.dat").write_text(
        "conflict",
        encoding="utf-8",
    )
    (root / "region" / "r.0.0.mca").write_text("current", encoding="utf-8")
    (root / "region" / "r.0.0.sync-conflict-20260101-120000-ABCDEFG.mca").write_text(
        "conflict",
        encoding="utf-8",
    )
    (root / ".stversions" / "old.sync-conflict-20260101-120000-ABCDEFG.dat").write_text(
        "version",
        encoding="utf-8",
    )
    (root / "notes.txt").write_text("plain", encoding="utf-8")

    conflicts = scan_folder_conflicts(make_folder(tmp_path))

    assert [item.relative_path for item in conflicts] == [
        "region/r.0.0.sync-conflict-20260101-120000-ABCDEFG.mca",
        "world.sync-conflict-20260101-120000-ABCDEFG.dat",
    ]
    first = conflicts[1]
    assert first.original_path == root / "world.dat"
    assert first.original_relative == "world.dat"
    assert first.original_exists is True
    assert first.size == len("conflict")


def test_scan_missing_folder_reports_failure(tmp_path: Path) -> None:
    """Отсутствующий каталог не роняет поиск по остальным папкам."""
    missing = FolderConfig(
        folder_id=OLD_FOLDER_ID,
        label="Архив",
        path=str(tmp_path / "absent"),
    )
    valid = make_folder(tmp_path)
    root = tmp_path / "world"
    root.mkdir()
    (root / "world.sync-conflict-20260101-120000-ABCDEFG.dat").write_text(
        "conflict",
        encoding="utf-8",
    )

    report = scan_conflicts([missing, valid])

    assert report.scanned_folders == 1
    assert len(report.failures) == 1
    assert "Архив" in report.failures[0]
    assert [item.folder_id for item in report.conflicts] == [FOLDER_ID]


def test_scan_can_limit_to_one_folder(tmp_path: Path) -> None:
    """Проверка одной папки не возвращает чужие конфликты."""
    first_root = tmp_path / "world"
    first_root.mkdir()
    (first_root / "a.sync-conflict-20260101-120000-ABCDEFG.dat").write_text(
        "a",
        encoding="utf-8",
    )
    second_root = tmp_path / "other"
    second_root.mkdir()
    (second_root / "b.sync-conflict-20260101-120000-ABCDEFG.dat").write_text(
        "b",
        encoding="utf-8",
    )
    first = make_folder(tmp_path)
    second = FolderConfig(folder_id=OLD_FOLDER_ID, label="Другая", path=str(second_root))

    report = scan_conflicts([first, second], folder_id=OLD_FOLDER_ID)

    assert report.scanned_folders == 1
    assert [item.relative_path for item in report.conflicts] == [
        "b.sync-conflict-20260101-120000-ABCDEFG.dat"
    ]


def test_keep_current_deletes_conflict(tmp_path: Path) -> None:
    """Стратегия «оставить текущую» удаляет только конфликтную копию."""
    root = tmp_path / "world"
    root.mkdir()
    original = root / "world.dat"
    original.write_text("current", encoding="utf-8")
    conflict_path = root / "world.sync-conflict-20260101-120000-ABCDEFG.dat"
    conflict_path.write_text("conflict", encoding="utf-8")
    conflict = scan_folder_conflicts(make_folder(tmp_path))[0]

    resolve_conflict(conflict, ConflictResolution.KEEP_CURRENT)

    assert not conflict_path.exists()
    assert original.read_text(encoding="utf-8") == "current"


def test_keep_conflict_replaces_current(tmp_path: Path) -> None:
    """Стратегия «взять конфликтную» заменяет текущий файл копией."""
    root = tmp_path / "world"
    root.mkdir()
    original = root / "world.dat"
    original.write_text("current", encoding="utf-8")
    conflict_path = root / "world.sync-conflict-20260101-120000-ABCDEFG.dat"
    conflict_path.write_text("conflict", encoding="utf-8")
    conflict = scan_folder_conflicts(make_folder(tmp_path))[0]

    resolve_conflict(conflict, ConflictResolution.KEEP_CONFLICT)

    assert not conflict_path.exists()
    assert original.read_text(encoding="utf-8") == "conflict"


def test_keep_conflict_without_current_file(tmp_path: Path) -> None:
    """Если текущего файла нет, копия просто становится файлом."""
    root = tmp_path / "world"
    root.mkdir()
    conflict_path = root / "world.sync-conflict-20260101-120000-ABCDEFG.dat"
    conflict_path.write_text("conflict", encoding="utf-8")
    conflict = scan_folder_conflicts(make_folder(tmp_path))[0]

    resolve_conflict(conflict, ConflictResolution.KEEP_CONFLICT)

    assert (root / "world.dat").read_text(encoding="utf-8") == "conflict"


def test_resolve_missing_conflict_raises(tmp_path: Path) -> None:
    """Исчезнувшая копия даёт понятную ошибку."""
    root = tmp_path / "world"
    root.mkdir()
    conflict_path = root / "world.sync-conflict-20260101-120000-ABCDEFG.dat"
    conflict_path.write_text("conflict", encoding="utf-8")
    conflict = scan_folder_conflicts(make_folder(tmp_path))[0]
    conflict_path.unlink()

    with pytest.raises(ConflictError, match="уже удалена"):
        resolve_conflict(conflict, ConflictResolution.KEEP_CURRENT)


def test_resolve_rejects_foreign_file(tmp_path: Path) -> None:
    """Файл с именем вне шаблона копии не разрешается."""
    root = tmp_path / "world"
    root.mkdir()
    path = root / "notes.txt"
    path.write_text("text", encoding="utf-8")
    conflict = ConflictFile(
        folder_id=FOLDER_ID,
        folder_label="Мир",
        conflict_path=path,
        original_path=root / "other.txt",
        relative_path="notes.txt",
        original_relative="other.txt",
        size=4,
        modified=0.0,
    )

    with pytest.raises(ConflictError, match="не похож"):
        resolve_conflict(conflict, ConflictResolution.KEEP_CONFLICT)


def test_resolve_rejects_directory_as_current(tmp_path: Path) -> None:
    """Каталог на месте текущего файла не перезаписывается."""
    root = tmp_path / "world"
    root.mkdir()
    (root / "world.dat").mkdir()
    conflict_path = root / "world.sync-conflict-20260101-120000-ABCDEFG.dat"
    conflict_path.write_text("conflict", encoding="utf-8")
    conflict = scan_folder_conflicts(make_folder(tmp_path))[0]

    with pytest.raises(ConflictError, match="каталогом"):
        resolve_conflict(conflict, ConflictResolution.KEEP_CONFLICT)


def test_unknown_resolution_rejected(tmp_path: Path) -> None:
    """Неизвестная стратегия не применяется к файлам."""
    conflict = make_conflict("world.sync-conflict-20260101-120000-ABCDEFG.dat")
    with pytest.raises(ConflictError, match="способ"):
        resolve_conflict(conflict, "both")  # type: ignore[arg-type]
