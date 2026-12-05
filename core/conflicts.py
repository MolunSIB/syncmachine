"""Поиск и разрешение конфликтных копий Syncthing.

Syncthing создаёт рядом с файлом копию вида
``name.sync-conflict-YYYYMMDD-HHMMSS-XXXXXXX.ext``, если один и тот же файл
изменился на нескольких устройствах. Модуль не знает о плагинах: он работает
с любыми папками и возвращает готовые для интерфейса сведения.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from core.config import FolderConfig
from core.errors import ConflictError
from core.i18n import tr

logger = logging.getLogger(__name__)

_CONFLICT_PATTERN = re.compile(
    r"^(?P<base>.+)\.sync-conflict-"
    r"(?P<date>\d{8})-(?P<time>\d{6})-(?P<device>[A-Za-z0-9]+)"
    r"(?P<ext>\.[^./\\]+)?$"
)
_SKIPPED_DIRS = frozenset({".stversions", ".stfolder"})


class ConflictResolution(StrEnum):
    """Что сделать с конфликтной копией."""

    KEEP_CURRENT = "keep_current"
    KEEP_CONFLICT = "keep_conflict"


@dataclass(frozen=True)
class ConflictFile:
    """Одна конфликтная копия и файл, с которым она конфликтует."""

    folder_id: str
    folder_label: str
    conflict_path: Path
    original_path: Path
    relative_path: str
    original_relative: str
    size: int
    modified: float

    @property
    def name(self) -> str:
        """Имя конфликтной копии без каталога."""
        return self.conflict_path.name

    @property
    def original_name(self) -> str:
        """Имя текущего файла без каталога."""
        return self.original_path.name

    @property
    def original_exists(self) -> bool:
        """Существует ли ещё файл, с которым конфликтует копия."""
        return self.original_path.is_file()


@dataclass(frozen=True)
class ConflictScanReport:
    """Результат поиска по нескольким папкам."""

    conflicts: tuple[ConflictFile, ...] = ()
    failures: tuple[str, ...] = ()
    scanned_folders: int = 0


def conflict_original_name(name: str) -> str | None:
    """Возвращает имя исходного файла для конфликтной копии.

    ``None`` означает, что имя не похоже на копию Syncthing.
    """
    match = _CONFLICT_PATTERN.fullmatch(name)
    if match is None:
        return None
    return match.group("base") + (match.group("ext") or "")


def scan_conflicts(
    folders: Sequence[FolderConfig],
    *,
    folder_id: str | None = None,
) -> ConflictScanReport:
    """Ищет конфликтные копии во всех или в одной выбранной папке.

    Ошибка одной папки не мешает проверить остальные: причины собираются в
    ``failures`` и показываются интерфейсом.
    """
    selected = [folder for folder in folders if folder_id is None or folder.folder_id == folder_id]
    conflicts: list[ConflictFile] = []
    failures: list[str] = []
    scanned = 0
    for folder in selected:
        try:
            found = scan_folder_conflicts(folder)
        except ConflictError as exc:
            failures.append(tr("error.conflict.folder_failed", label=folder.label, error=exc))
            logger.warning(tr("log.conflict.folder_failed", label=folder.label, error=exc))
            continue
        conflicts.extend(found)
        scanned += 1

    conflicts.sort(
        key=lambda item: (
            item.folder_label.casefold(),
            item.relative_path.casefold(),
        )
    )
    return ConflictScanReport(
        conflicts=tuple(conflicts),
        failures=tuple(failures),
        scanned_folders=scanned,
    )


def scan_folder_conflicts(folder: FolderConfig) -> tuple[ConflictFile, ...]:
    """Ищет конфликтные копии внутри одной папки."""
    root = Path(folder.path).expanduser()
    if not root.is_dir():
        raise ConflictError(tr("error.conflict.folder_missing", path=root))

    found: list[ConflictFile] = []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in _SKIPPED_DIRS and not (directory_path / name).is_symlink()
        )
        for name in sorted(filenames):
            original_name = conflict_original_name(name)
            if original_name is None:
                continue
            conflict_path = directory_path / name
            original_path = directory_path / original_name
            try:
                stat_result = conflict_path.stat()
            except OSError as exc:
                logger.warning(tr("log.conflict.file_skipped", path=conflict_path, error=exc))
                continue
            if not conflict_path.is_file():
                continue
            found.append(
                ConflictFile(
                    folder_id=folder.folder_id,
                    folder_label=folder.label,
                    conflict_path=conflict_path,
                    original_path=original_path,
                    relative_path=conflict_path.relative_to(root).as_posix(),
                    original_relative=original_path.relative_to(root).as_posix(),
                    size=stat_result.st_size,
                    modified=stat_result.st_mtime,
                )
            )
    found.sort(key=lambda item: item.relative_path.casefold())
    return tuple(found)


def resolve_conflict(conflict: ConflictFile, resolution: ConflictResolution) -> None:
    """Удаляет копию или заменяет ею текущий файл."""
    try:
        chosen = ConflictResolution(resolution)
    except (TypeError, ValueError) as exc:
        raise ConflictError(tr("error.conflict.resolution_unknown", resolution=resolution)) from exc

    if conflict_original_name(conflict.name) != conflict.original_path.name:
        raise ConflictError(tr("error.conflict.invalid", path=conflict.conflict_path))
    if not conflict.conflict_path.is_file():
        raise ConflictError(tr("error.conflict.file_missing", path=conflict.conflict_path))

    try:
        if chosen is ConflictResolution.KEEP_CURRENT:
            conflict.conflict_path.unlink()
        else:
            target = conflict.original_path
            if target.exists() and target.is_dir():
                raise ConflictError(tr("error.conflict.original_directory", path=target))
            if target.parent != conflict.conflict_path.parent:
                raise ConflictError(tr("error.conflict.invalid", path=conflict.conflict_path))
            os.replace(conflict.conflict_path, target)
    except ConflictError:
        raise
    except OSError as exc:
        raise ConflictError(
            tr("error.conflict.resolve_failed", path=conflict.conflict_path, error=exc)
        ) from exc

    logger.info(
        tr(
            "log.conflict.resolved",
            path=conflict.conflict_path,
            resolution=chosen.value,
        )
    )
