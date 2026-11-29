"""SHA-256 манифесты папок.

Манифест — снимок файлов: относительный путь, размер и SHA-256. Абсолютный
корень не хранится, поэтому манифест переносим между пирами. mtime участвует
только в локальном кэше и не влияет на digest.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from core.errors import ManifestError
from core.i18n import tr
from core.jsonio import read_json, write_json_atomic

logger = logging.getLogger(__name__)

MANIFEST_VERSION = 1
HASH_ALGORITHM = "sha256"
CHUNK_SIZE = 1024 * 1024

DEFAULT_EXCLUDES: tuple[str, ...] = (
    "session.lock",
    "logs/*",
    "crash-reports/*",
)

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
ProgressCallback = Callable[[int, int], None]


@dataclass(frozen=True)
class ManifestEntry:
    """Один файл в манифесте."""

    path: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, object]:
        return {"size": self.size, "sha256": self.sha256}


@dataclass(frozen=True)
class Manifest:
    """Снимок папки."""

    created_at: str
    entries: dict[str, ManifestEntry] = field(default_factory=dict)
    skipped: tuple[str, ...] = ()
    version: int = MANIFEST_VERSION
    algorithm: str = HASH_ALGORITHM

    def digest(self) -> str:
        """Сводный хеш манифеста: зависит только от путей, размеров и содержимого."""
        hasher = hashlib.sha256()
        for path in sorted(self.entries):
            entry = self.entries[path]
            hasher.update(f"{path}\0{entry.size}\0{entry.sha256}\n".encode())
        return hasher.hexdigest()

    def to_dict(self) -> dict[str, object]:
        return {
            "version": self.version,
            "algorithm": self.algorithm,
            "created_at": self.created_at,
            "entries": {path: entry.to_dict() for path, entry in self.entries.items()},
            "skipped": list(self.skipped),
        }

    @classmethod
    def from_dict(cls, data: object) -> Manifest:
        """Читает манифест и проверяет его структуру."""
        if not isinstance(data, Mapping):
            raise ManifestError(tr("error.manifest.not_object"))
        if data.get("version") != MANIFEST_VERSION:
            raise ManifestError(
                tr("error.manifest.version_unsupported", version=data.get("version"))
            )
        algorithm = data.get("algorithm", HASH_ALGORITHM)
        if algorithm != HASH_ALGORITHM:
            raise ManifestError(tr("error.manifest.algorithm_unsupported", algorithm=algorithm))

        created_at = _require_str(data, "created_at")
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, Mapping):
            raise ManifestError(tr("error.manifest.entries_not_object"))

        entries: dict[str, ManifestEntry] = {}
        for path, raw_entry in raw_entries.items():
            if not isinstance(path, str):
                raise ManifestError(tr("error.manifest.key_not_path"))
            _validate_relative_path(path)
            if not isinstance(raw_entry, Mapping):
                raise ManifestError(tr("error.manifest.entry_corrupt", path=path))

            size = raw_entry.get("size")
            digest = raw_entry.get("sha256")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise ManifestError(tr("error.manifest.size_invalid", path=path))
            if not isinstance(digest, str) or not _SHA256_PATTERN.fullmatch(digest):
                raise ManifestError(tr("error.manifest.hash_invalid", path=path))
            entries[path] = ManifestEntry(path=path, size=size, sha256=digest)

        raw_skipped = data.get("skipped", [])
        if not isinstance(raw_skipped, list) or not all(
            isinstance(item, str) for item in raw_skipped
        ):
            raise ManifestError(tr("error.manifest.skipped_not_list"))

        return cls(
            created_at=created_at,
            entries=entries,
            skipped=tuple(raw_skipped),
            version=MANIFEST_VERSION,
            algorithm=HASH_ALGORITHM,
        )


@dataclass(frozen=True)
class ManifestDiff:
    """Различия двух манифестов."""

    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()

    @property
    def is_match(self) -> bool:
        """Манифесты совпадают, если нет ни одного различия."""
        return not (self.added or self.removed or self.changed)


class HashCache:
    """Локальный кэш хешей: путь + размер + mtime → SHA-256.

    Кэш не является источником истины: повреждённый файл кэша игнорируется,
    а файлы хешируются заново.
    """

    CACHE_VERSION = 1

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._entries: dict[str, dict[str, int | str]] = {}
        self._loaded = False

    @property
    def path(self) -> Path:
        """Путь к файлу кэша."""
        return self._path

    def load(self) -> None:
        """Читает кэш; любые проблемы считаются отсутствием кэша."""
        if not self._path.exists():
            self._entries = {}
            self._loaded = True
            return

        try:
            data = read_json(self._path)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning(tr("log.manifest.cache_read_failed", path=self._path, error=exc))
            self._entries = {}
            self._loaded = True
            return

        if not isinstance(data, Mapping) or data.get("version") != self.CACHE_VERSION:
            logger.warning(tr("log.manifest.cache_format_unknown", path=self._path))
            self._entries = {}
            self._loaded = True
            return

        raw_entries = data.get("entries")
        if not isinstance(raw_entries, Mapping):
            self._entries = {}
            self._loaded = True
            return

        entries: dict[str, dict[str, int | str]] = {}
        for relative, value in raw_entries.items():
            if not isinstance(relative, str) or not isinstance(value, Mapping):
                continue
            size = value.get("size")
            mtime_ns = value.get("mtime_ns")
            digest = value.get("sha256")
            if isinstance(size, int) and isinstance(mtime_ns, int) and isinstance(digest, str):
                entries[relative] = {
                    "size": size,
                    "mtime_ns": mtime_ns,
                    "sha256": digest,
                }
        self._entries = entries
        self._loaded = True

    def get(self, relative: str, size: int, mtime_ns: int) -> str | None:
        """Возвращает хеш, если файл не менялся с прошлого раза."""
        self._ensure_loaded()
        entry = self._entries.get(relative)
        if entry is None:
            return None
        if entry["size"] != size or entry["mtime_ns"] != mtime_ns:
            return None
        digest = entry["sha256"]
        return digest if isinstance(digest, str) else None

    def put(self, relative: str, size: int, mtime_ns: int, digest: str) -> None:
        """Запоминает хеш файла."""
        self._ensure_loaded()
        self._entries[relative] = {
            "size": size,
            "mtime_ns": mtime_ns,
            "sha256": digest,
        }

    def prune(self, existing: set[str]) -> None:
        """Удаляет записи о файлах, которых больше нет."""
        self._ensure_loaded()
        self._entries = {
            relative: value for relative, value in self._entries.items() if relative in existing
        }

    def save(self) -> None:
        """Сохраняет кэш; ошибка записи не прерывает построение манифеста."""
        payload = {"version": self.CACHE_VERSION, "entries": self._entries}
        try:
            write_json_atomic(self._path, payload)
        except OSError as exc:
            logger.warning(tr("log.manifest.cache_save_failed", path=self._path, error=exc))

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()


def build_manifest(
    root: Path,
    *,
    excludes: Iterable[str] = DEFAULT_EXCLUDES,
    cache: HashCache | None = None,
    progress: ProgressCallback | None = None,
) -> Manifest:
    """Строит манифест папки, пропуская исключённые и символические ссылки."""
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ManifestError(tr("error.manifest.folder_missing", path=root))

    patterns = tuple(excludes)
    files, skipped = _collect_files(root, patterns)
    total = len(files)
    if progress is not None:
        progress(0, total)

    entries: dict[str, ManifestEntry] = {}
    for index, (absolute, relative, stat_result) in enumerate(files, start=1):
        digest = _digest_for(absolute, relative, stat_result, cache)
        entries[relative] = ManifestEntry(
            path=relative,
            size=stat_result.st_size,
            sha256=digest,
        )
        if progress is not None:
            progress(index, total)

    if cache is not None:
        cache.prune(set(entries))
        cache.save()

    return Manifest(created_at=_utc_now(), entries=entries, skipped=tuple(skipped))


def compare_manifests(reference: Manifest, current: Manifest) -> ManifestDiff:
    """Сравнивает эталонный и текущий манифесты по SHA-256."""
    reference_paths = set(reference.entries)
    current_paths = set(current.entries)
    added = tuple(sorted(current_paths - reference_paths))
    removed = tuple(sorted(reference_paths - current_paths))
    changed = tuple(
        sorted(
            path
            for path in reference_paths & current_paths
            if reference.entries[path].sha256 != current.entries[path].sha256
        )
    )
    return ManifestDiff(added=added, removed=removed, changed=changed)


def _collect_files(
    root: Path,
    patterns: tuple[str, ...],
) -> tuple[list[tuple[Path, str, os.stat_result]], list[str]]:
    files: list[tuple[Path, str, os.stat_result]] = []
    skipped: list[str] = []

    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        relative_dir = directory_path.relative_to(root).as_posix()

        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            relative = name if relative_dir == "." else f"{relative_dir}/{name}"
            if _is_excluded(relative, patterns):
                continue
            if (directory_path / name).is_symlink():
                skipped.append(relative)
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for name in sorted(filenames):
            absolute = directory_path / name
            relative = name if relative_dir == "." else f"{relative_dir}/{name}"
            if _is_excluded(relative, patterns):
                continue
            if absolute.is_symlink():
                skipped.append(relative)
                continue
            if not absolute.is_file():
                continue
            try:
                stat_result = absolute.stat()
            except OSError as exc:
                raise ManifestError(
                    tr("error.manifest.file_read", path=absolute, error=exc)
                ) from exc
            files.append((absolute, relative, stat_result))

    return files, skipped


def _is_excluded(relative: str, patterns: tuple[str, ...]) -> bool:
    name = relative.rsplit("/", 1)[-1]
    for pattern in patterns:
        if fnmatch.fnmatchcase(relative, pattern):
            return True
        if "/" not in pattern and fnmatch.fnmatchcase(name, pattern):
            return True
    return False


def _digest_for(
    absolute: Path,
    relative: str,
    stat_result: os.stat_result,
    cache: HashCache | None,
) -> str:
    if cache is not None:
        cached = cache.get(relative, stat_result.st_size, stat_result.st_mtime_ns)
        if cached is not None:
            return cached

    digest = _hash_file(absolute)
    try:
        after = absolute.stat()
    except OSError as exc:
        raise ManifestError(tr("error.manifest.file_disappeared", path=relative)) from exc
    if after.st_size != stat_result.st_size or after.st_mtime_ns != stat_result.st_mtime_ns:
        raise ManifestError(tr("error.manifest.file_changed", path=relative))

    if cache is not None:
        cache.put(relative, stat_result.st_size, stat_result.st_mtime_ns, digest)
    return digest


def _hash_file(path: Path) -> str:
    hasher = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
                hasher.update(chunk)
    except OSError as exc:
        raise ManifestError(tr("error.manifest.file_read", path=path, error=exc)) from exc
    return hasher.hexdigest()


def _validate_relative_path(path: str) -> None:
    if not path or path.startswith("/") or "\\" in path:
        raise ManifestError(tr("error.manifest.path_invalid", path=path))
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ManifestError(tr("error.manifest.path_invalid", path=path))


def _require_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ManifestError(tr("error.manifest.field_missing", key=key))
    return value


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()
