"""Просмотр, восстановление и удаление прежних версий файлов Syncthing.

Syncthing хранит версии в каталоге ``.stversions`` внутри папки. Политики
``simple`` и ``staggered`` добавляют к имени метку ``~YYYYMMDD-HHMMSS``, а
``trashcan`` оставляет имя без метки и использует время изменения файла.
Модуль не знает о плагинах: он работает с любыми папками и возвращает
готовые для интерфейса сведения.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import shutil
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from core.config import FolderConfig
from core.errors import VersionError
from core.i18n import tr

logger = logging.getLogger(__name__)

VERSIONS_DIR = ".stversions"
TAG_FORMAT = "%Y%m%d-%H%M%S"
_TEMP_PREFIX = ".syncthing."
_VERSION_PATTERN = re.compile(r"^(?P<base>.*)~(?P<tag>\d{8}-\d{6})(?P<ext>\.[^./\\]+)?$")


@dataclass(frozen=True)
class FileVersion:
    """Одна сохранённая версия файла."""

    folder_id: str
    folder_label: str
    folder_path: Path
    original_path: Path
    version_path: Path
    original_relative: str
    version_relative: str
    size: int
    modified: float
    version_time: float
    tagged: bool

    @property
    def name(self) -> str:
        """Имя файла версии без каталога."""
        return self.version_path.name

    @property
    def original_name(self) -> str:
        """Имя текущего файла без каталога."""
        return self.original_path.name

    @property
    def original_exists(self) -> bool:
        """Существует ли текущий файл, который заменит восстановление."""
        return self.original_path.is_file()


@dataclass(frozen=True)
class VersionScanReport:
    """Результат поиска версий по нескольким папкам."""

    versions: tuple[FileVersion, ...] = ()
    failures: tuple[str, ...] = ()
    scanned_folders: int = 0


def parse_version_name(name: str) -> tuple[str, float | None]:
    """Возвращает исходное имя и время из имени файла версии.

    ``None`` вместо времени означает, что метки нет (версия корзины) или она
    некорректна. В этом случае вызывающий код берёт время изменения файла.
    """
    match = _VERSION_PATTERN.fullmatch(name)
    if match is None:
        return name, None
    try:
        timestamp = datetime.strptime(match.group("tag"), TAG_FORMAT).timestamp()
    except ValueError:
        return name, None
    return match.group("base") + (match.group("ext") or ""), timestamp


def scan_versions(
    folders: Sequence[FolderConfig],
    *,
    folder_id: str | None = None,
) -> VersionScanReport:
    """Ищет прежние версии во всех или в одной выбранной папке.

    Ошибка одной папки не мешает проверить остальные: причины собираются в
    ``failures`` и показываются интерфейсом.
    """
    selected = [folder for folder in folders if folder_id is None or folder.folder_id == folder_id]
    versions: list[FileVersion] = []
    failures: list[str] = []
    scanned = 0
    for folder in selected:
        try:
            found = scan_folder_versions(folder)
        except VersionError as exc:
            failures.append(tr("error.version.folder_failed", label=folder.label, error=exc))
            logger.warning(tr("log.version.folder_failed", label=folder.label, error=exc))
            continue
        versions.extend(found)
        scanned += 1

    versions.sort(
        key=lambda item: (
            item.folder_label.casefold(),
            item.original_relative.casefold(),
            -item.version_time,
            item.version_relative.casefold(),
        )
    )
    return VersionScanReport(
        versions=tuple(versions),
        failures=tuple(failures),
        scanned_folders=scanned,
    )


def scan_folder_versions(folder: FolderConfig) -> tuple[FileVersion, ...]:
    """Ищет прежние версии внутри ``.stversions`` одной папки."""
    root = Path(folder.path).expanduser()
    if not root.is_dir():
        raise VersionError(tr("error.version.folder_missing", path=root))

    versions_root = root / VERSIONS_DIR
    if not versions_root.exists():
        return ()
    if not versions_root.is_dir():
        raise VersionError(tr("error.version.versions_not_dir", path=versions_root))

    found: list[FileVersion] = []
    for directory, dirnames, filenames in os.walk(versions_root, followlinks=False):
        directory_path = Path(directory)
        dirnames[:] = sorted(name for name in dirnames if not (directory_path / name).is_symlink())
        for name in sorted(filenames):
            if name.startswith(_TEMP_PREFIX):
                continue
            version_path = directory_path / name
            try:
                if version_path.is_symlink():
                    continue
                stat_result = version_path.stat()
            except OSError as exc:
                logger.warning(tr("log.version.file_skipped", path=version_path, error=exc))
                continue
            if not version_path.is_file():
                continue

            match = _VERSION_PATTERN.fullmatch(name)
            if match is not None:
                try:
                    version_time = datetime.strptime(match.group("tag"), TAG_FORMAT).timestamp()
                except ValueError:
                    logger.warning(
                        tr("log.version.tag_invalid", path=version_path, tag=match.group("tag"))
                    )
                    continue
                original_name = match.group("base") + (match.group("ext") or "")
                tagged = True
            else:
                original_name = name
                version_time = stat_result.st_mtime
                tagged = False
            if not original_name:
                logger.warning(tr("log.version.name_empty", path=version_path))
                continue

            relative = version_path.relative_to(versions_root)
            original_relative = (relative.parent / original_name).as_posix()
            found.append(
                FileVersion(
                    folder_id=folder.folder_id,
                    folder_label=folder.label,
                    folder_path=root,
                    original_path=root / relative.parent / original_name,
                    version_path=version_path,
                    original_relative=original_relative,
                    version_relative=relative.as_posix(),
                    size=stat_result.st_size,
                    modified=stat_result.st_mtime,
                    version_time=version_time,
                    tagged=tagged,
                )
            )

    found.sort(
        key=lambda item: (
            item.original_relative.casefold(),
            -item.version_time,
            item.version_relative.casefold(),
        )
    )
    return tuple(found)


def restore_version(version: FileVersion) -> None:
    """Восстанавливает версию, сохраняя текущий файл как новую версию."""
    _root, versions_root, target = _validated_paths(version)
    source = version.version_path
    temp_path: Path | None = None
    try:
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            raise VersionError(tr("error.version.original_directory", path=target))
        elif target.is_file():
            if version.tagged:
                archive = _tagged_archive_path(
                    versions_root,
                    version.original_relative,
                    version.original_name,
                )
                archive.parent.mkdir(parents=True, exist_ok=True)
                _move(target, archive)
            else:
                # Версия корзины лежит без метки. Освобождаем её имя, чтобы
                # текущий файл занял привычное место в архиве.
                temp_path = versions_root / f"{_TEMP_PREFIX}restore-{uuid.uuid4().hex}"
                _move(source, temp_path)
                try:
                    _move(target, source)
                except OSError:
                    _move(temp_path, source)
                    temp_path = None
                    raise
                source = temp_path

        target.parent.mkdir(parents=True, exist_ok=True)
        _move(source, target)
    except VersionError:
        raise
    except OSError as exc:
        raise VersionError(
            tr("error.version.restore_failed", path=version.version_path, error=exc)
        ) from exc
    finally:
        if temp_path is not None and temp_path.exists():
            logger.warning(tr("log.version.temp_left", path=temp_path))

    _prune_empty_dirs(version.version_path.parent, versions_root)
    logger.info(tr("log.version.restored", path=target))


def delete_version(version: FileVersion) -> None:
    """Удаляет одну сохранённую версию и пустые каталоги после неё."""
    _root, versions_root, _target = _validated_paths(version)
    source = version.version_path
    try:
        source.unlink()
    except FileNotFoundError as exc:
        raise VersionError(tr("error.version.file_missing", path=source)) from exc
    except OSError as exc:
        raise VersionError(tr("error.version.delete_failed", path=source, error=exc)) from exc

    _prune_empty_dirs(source.parent, versions_root)
    logger.info(tr("log.version.deleted", path=source))


def _validated_paths(version: FileVersion) -> tuple[Path, Path, Path]:
    """Проверяет, что версия и цель находятся внутри ожидаемой папки."""
    root = Path(version.folder_path).expanduser()
    if not root.is_dir():
        raise VersionError(tr("error.version.folder_missing", path=root))

    original_relative = PurePosixPath(version.original_relative)
    version_relative = PurePosixPath(version.version_relative)
    for relative in (original_relative, version_relative):
        if not relative.parts or relative.is_absolute() or ".." in relative.parts:
            raise VersionError(tr("error.version.invalid", path=version.version_path))

    versions_root = root / VERSIONS_DIR
    if not versions_root.is_dir():
        raise VersionError(tr("error.version.versions_not_dir", path=versions_root))

    expected_original = root.joinpath(*original_relative.parts)
    expected_version = versions_root.joinpath(*version_relative.parts)
    if not _same_path(expected_original, version.original_path):
        raise VersionError(tr("error.version.invalid", path=version.version_path))
    if not _same_path(expected_version, version.version_path):
        raise VersionError(tr("error.version.invalid", path=version.version_path))

    parsed_name, _timestamp = parse_version_name(version.version_path.name)
    if parsed_name != expected_original.name:
        raise VersionError(tr("error.version.invalid", path=version.version_path))
    if version.version_path.is_symlink() or not version.version_path.is_file():
        raise VersionError(tr("error.version.file_missing", path=version.version_path))
    return root, versions_root, expected_original


def _tag_filename(name: str, tag: str) -> str:
    """Вставляет метку перед последним расширением, как Syncthing."""
    index = name.rfind(".")
    if index < 0:
        return f"{name}~{tag}"
    return f"{name[:index]}~{tag}{name[index:]}"


def _tagged_archive_path(
    versions_root: Path,
    original_relative: str,
    original_name: str,
) -> Path:
    """Подбирает свободное имя для архива текущего файла."""
    relative = PurePosixPath(original_relative)
    parent = (
        versions_root.joinpath(*relative.parent.parts) if relative.parent.parts else versions_root
    )
    base = datetime.now().replace(microsecond=0)
    for offset in range(86400):
        tag = (base + timedelta(seconds=offset)).strftime(TAG_FORMAT)
        candidate = parent / _tag_filename(original_name, tag)
        if not candidate.exists() and not candidate.is_symlink():
            return candidate
    raise VersionError(tr("error.version.tag_collision", path=parent / original_name))


def _move(source: Path, target: Path) -> None:
    """Переносит файл, работая и через границу файловых систем."""
    try:
        os.replace(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copy2(source, target)
        source.unlink()


def _same_path(first: Path, second: Path) -> bool:
    """Сравнивает пути без учёта регистра на Windows."""
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def _prune_empty_dirs(start: Path, stop: Path) -> None:
    """Удаляет пустые каталоги версий до корня ``.stversions``."""
    stop_key = os.path.normcase(os.path.abspath(stop))
    current = start
    while True:
        current_key = os.path.normcase(os.path.abspath(current))
        if current_key == stop_key or not current.is_dir():
            return
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent
