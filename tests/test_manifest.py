"""Тесты манифестов папок и кэша хешей (шаг 5)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

import core.manifest as manifest_module
from core import paths
from core.errors import ManifestError
from core.manifest import (
    HashCache,
    Manifest,
    build_manifest,
    compare_manifests,
)
from plugins.minecraft.plugin import MINECRAFT_EXCLUDES


def write_file(path: Path, content: str) -> None:
    """Создаёт файл вместе с родительскими каталогами."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_known_hash(tmp_path: Path) -> None:
    """SHA-256 и размер считаются по содержимому."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")

    manifest = build_manifest(root)
    entry = manifest.entries["a.txt"]
    assert entry.sha256 == hashlib.sha256(b"hello").hexdigest()
    assert entry.size == 5


def test_nested_paths_use_forward_slashes(tmp_path: Path) -> None:
    """Пути в манифесте всегда относительные и через «/»."""
    root = tmp_path / "root"
    write_file(root / "world" / "region" / "r.0.0.mca", "data")

    manifest = build_manifest(root)
    assert set(manifest.entries) == {"world/region/r.0.0.mca"}


def test_empty_folder(tmp_path: Path) -> None:
    """Пустая папка даёт пустой манифест."""
    root = tmp_path / "root"
    root.mkdir()

    manifest = build_manifest(root)
    assert manifest.entries == {}
    assert manifest.skipped == ()
    assert compare_manifests(manifest, manifest).is_match


def test_excludes_service_files(tmp_path: Path) -> None:
    """Исключения плагина не попадают в манифест."""
    root = tmp_path / "root"
    write_file(root / "server.jar", "jar")
    write_file(root / "session.lock", "lock")
    write_file(root / "world" / "session.lock", "lock")
    write_file(root / "logs" / "latest.log", "log")
    write_file(root / "crash-reports" / "crash.txt", "crash")

    manifest = build_manifest(root, excludes=MINECRAFT_EXCLUDES)
    assert set(manifest.entries) == {"server.jar"}


def test_excludes_syncthing_service_files(tmp_path: Path) -> None:
    """Служебные файлы Syncthing не попадают в манифест по умолчанию."""
    root = tmp_path / "root"
    write_file(root / "world" / "level.dat", "data")
    write_file(root / ".stfolder" / "marker", "")
    write_file(root / ".stversions" / "old.dat", "old")
    write_file(root / ".stignore", "*.tmp")

    manifest = build_manifest(root)
    assert set(manifest.entries) == {"world/level.dat"}


def test_digest_ignores_mtime(tmp_path: Path) -> None:
    """Одинаковое содержимое даёт одинаковый digest при разных mtime."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    for root in (first, second):
        write_file(root / "a.txt", "same")
    os.utime(first / "a.txt", (1_000_000_000, 1_000_000_000))
    os.utime(second / "a.txt", (2_000_000_000, 2_000_000_000))

    assert build_manifest(first).digest() == build_manifest(second).digest()


def test_digest_changes_with_content(tmp_path: Path) -> None:
    """Изменение содержимого меняет digest."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "one")
    before = build_manifest(root).digest()
    write_file(root / "a.txt", "two")
    assert build_manifest(root).digest() != before


def test_diff_detects_added_removed_changed(tmp_path: Path) -> None:
    """Сравнение находит все три типа различий."""
    reference_root = tmp_path / "reference"
    current_root = tmp_path / "current"
    write_file(reference_root / "a.txt", "1")
    write_file(reference_root / "b.txt", "2")
    write_file(current_root / "b.txt", "22")
    write_file(current_root / "c.txt", "3")

    diff = compare_manifests(build_manifest(reference_root), build_manifest(current_root))
    assert diff.added == ("c.txt",)
    assert diff.removed == ("a.txt",)
    assert diff.changed == ("b.txt",)
    assert diff.is_match is False


def test_cache_reuses_hashes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Повторное построение с кэшем не перечитывает файлы."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")
    cache_path = tmp_path / "cache.json"

    calls: list[Path] = []
    real_hash = manifest_module._hash_file

    def counting_hash(path: Path) -> str:
        calls.append(path)
        return real_hash(path)

    monkeypatch.setattr(manifest_module, "_hash_file", counting_hash)

    build_manifest(root, cache=HashCache(cache_path))
    build_manifest(root, cache=HashCache(cache_path))
    assert len(calls) == 1


def test_cache_invalidated_when_file_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Изменение размера или mtime заставляет пересчитать хеш."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "one")
    cache_path = tmp_path / "cache.json"

    calls: list[Path] = []
    real_hash = manifest_module._hash_file

    def counting_hash(path: Path) -> str:
        calls.append(path)
        return real_hash(path)

    monkeypatch.setattr(manifest_module, "_hash_file", counting_hash)

    build_manifest(root, cache=HashCache(cache_path))
    changed = root / "a.txt"
    write_file(changed, "two")
    # Файловые системы с грубым разрешением времени могут сохранить mtime,
    # поэтому сдвигаем его явно.
    current = changed.stat().st_mtime_ns
    os.utime(changed, ns=(current + 2_000_000_000, current + 2_000_000_000))
    manifest = build_manifest(root, cache=HashCache(cache_path))
    assert len(calls) == 2
    assert manifest.entries["a.txt"].size == 3


def test_corrupted_cache_is_ignored(tmp_path: Path) -> None:
    """Битый кэш не мешает построить манифест."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")
    cache_path = tmp_path / "cache.json"
    cache_path.write_text("{oops", encoding="utf-8")

    manifest = build_manifest(root, cache=HashCache(cache_path))
    assert "a.txt" in manifest.entries


def test_cache_prunes_deleted_files(tmp_path: Path) -> None:
    """Записи об удалённых файлах исчезают из кэша."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "a")
    write_file(root / "b.txt", "b")
    cache_path = tmp_path / "cache.json"

    build_manifest(root, cache=HashCache(cache_path))
    (root / "b.txt").unlink()
    build_manifest(root, cache=HashCache(cache_path))

    data = json.loads(cache_path.read_text(encoding="utf-8"))
    assert set(data["entries"]) == {"a.txt"}


def test_manifest_roundtrip(tmp_path: Path) -> None:
    """Манифест сохраняется и читается без потерь."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")
    manifest = build_manifest(root)

    restored = Manifest.from_dict(manifest.to_dict())
    assert restored == manifest
    assert restored.digest() == manifest.digest()


def test_absolute_path_is_not_stored(tmp_path: Path) -> None:
    """В манифесте нет абсолютного корня и диска."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")
    manifest = build_manifest(root)
    assert all(":" not in path and "\\" not in path for path in manifest.entries)


def test_bad_version_rejected(tmp_path: Path) -> None:
    """Версия манифеста проверяется."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")
    data = build_manifest(root).to_dict()
    data["version"] = 2
    with pytest.raises(ManifestError, match="версия"):
        Manifest.from_dict(data)


def test_path_traversal_rejected(tmp_path: Path) -> None:
    """Путь с «..» не принимается из файла манифеста."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "hello")
    data = build_manifest(root).to_dict()
    data["entries"]["../evil.txt"] = {"size": 1, "sha256": "0" * 64}
    with pytest.raises(ManifestError, match="Некорректный путь"):
        Manifest.from_dict(data)


def test_missing_root_rejected(tmp_path: Path) -> None:
    """Отсутствующая папка даёт понятную ошибку."""
    with pytest.raises(ManifestError, match="не найдена"):
        build_manifest(tmp_path / "absent")


def test_root_file_rejected(tmp_path: Path) -> None:
    """Файл вместо папки не принимается."""
    path = tmp_path / "file.txt"
    write_file(path, "x")
    with pytest.raises(ManifestError, match="не является каталогом"):
        build_manifest(path)


def test_file_changed_during_hashing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Изменение файла во время хеширования не даёт тихо неверный манифест."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "one")
    real_hash = manifest_module._hash_file

    def tampering_hash(path: Path) -> str:
        digest = real_hash(path)
        path.write_text("changed content", encoding="utf-8")
        return digest

    monkeypatch.setattr(manifest_module, "_hash_file", tampering_hash)
    with pytest.raises(ManifestError, match="изменился"):
        build_manifest(root)


def test_symlink_is_skipped(tmp_path: Path) -> None:
    """Символические ссылки не хешируются и попадают в skipped."""
    root = tmp_path / "root"
    write_file(root / "target.txt", "data")
    link = root / "link.txt"
    try:
        link.symlink_to(root / "target.txt")
    except (OSError, NotImplementedError):
        pytest.skip("Символические ссылки недоступны")

    manifest = build_manifest(root)
    assert set(manifest.entries) == {"target.txt"}
    assert manifest.skipped == ("link.txt",)


def test_progress_reports_all_files(tmp_path: Path) -> None:
    """Прогресс начинается с нуля и заканчивается общим числом файлов."""
    root = tmp_path / "root"
    write_file(root / "a.txt", "a")
    write_file(root / "b.txt", "b")

    calls: list[tuple[int, int]] = []
    build_manifest(root, progress=lambda done, total: calls.append((done, total)))
    assert calls[0] == (0, 2)
    assert calls[-1] == (2, 2)
    assert len(calls) == 3


def test_cache_path_under_app_home(app_home: Path) -> None:
    """Кэш манифеста лежит в каталоге приложения."""
    assert (
        paths.manifest_cache_path("abc") == app_home.resolve() / "cache" / "manifests" / "abc.json"
    )
