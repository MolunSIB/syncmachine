"""Загрузка и установка двоичного файла Syncthing.

Приложение по умолчанию поставляет Syncthing вместе с собой. Если встроенной
копии нет или пользователь выбрал другой вариант, двоичный файл можно взять
из существующей установки либо скачать с GitHub. Загрузка проверяется по
SHA-256 из подписанного файла контрольных сумм релиза.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from core.errors import SyncthingInstallError
from core.i18n import tr

GITHUB_API_LATEST = "https://api.github.com/repos/syncthing/syncthing/releases/latest"
CHECKSUM_ASSET_NAME = "sha256sum.txt.asc"
MAX_ARCHIVE_FILES = 5000
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_BYTES = 400 * 1024 * 1024
DOWNLOAD_TIMEOUT = 60
DOWNLOAD_CHUNK = 256 * 1024

ProgressCallback = Callable[[int, int], None]

# Имена архивов Syncthing для поддерживаемых пар "платформа/архитектура".
SUPPORTED_TARGETS: dict[tuple[str, str], str] = {
    ("win32", "amd64"): "windows-amd64",
    ("win32", "x86_64"): "windows-amd64",
    ("win32", "arm64"): "windows-arm64",
    ("win32", "aarch64"): "windows-arm64",
    ("linux", "amd64"): "linux-amd64",
    ("linux", "x86_64"): "linux-amd64",
    ("linux", "arm64"): "linux-arm64",
    ("linux", "aarch64"): "linux-arm64",
}


@dataclass(frozen=True)
class SyncthingRelease:
    """Найденные в релизе GitHub файлы для текущей платформы."""

    version: str
    archive_name: str
    archive_url: str
    checksum_url: str


def syncthing_binary_name() -> str:
    """Имя исполняемого файла Syncthing на текущей платформе."""
    return "syncthing.exe" if os.name == "nt" else "syncthing"


def managed_syncthing_path(directory: Path) -> Path:
    """Путь к управляемой копии Syncthing."""
    return Path(directory) / syncthing_binary_name()


def bundled_syncthing_path() -> Path:
    """Встроенная копия внутри собранного приложения или репозитория."""
    frozen_dir = getattr(sys, "_MEIPASS", None)
    if frozen_dir:
        return Path(frozen_dir) / "syncthing" / syncthing_binary_name()
    return Path(__file__).resolve().parents[1] / "vendor" / "syncthing" / syncthing_binary_name()


def release_platform(platform_name: str | None = None, machine: str | None = None) -> str:
    """Возвращает суффикс имени архива Syncthing для платформы и архитектуры."""
    platform_key = platform_name or sys.platform
    machine_key = (machine or platform.machine()).lower()
    target = SUPPORTED_TARGETS.get((platform_key, machine_key))
    if target is None:
        raise SyncthingInstallError(
            tr(
                "error.syncthing_install.platform_unsupported",
                platform=f"{platform_key}/{machine_key}",
            )
        )
    return target


def release_archive_name(
    version: str,
    *,
    platform_name: str | None = None,
    machine: str | None = None,
) -> str:
    """Имя архива Syncthing нужной версии для текущей или заданной платформы."""
    target = release_platform(platform_name, machine)
    extension = ".zip" if target.startswith("windows-") else ".tar.gz"
    return f"syncthing-{target}-v{version}{extension}"


def latest_release(
    session: requests.Session | None = None,
    *,
    platform_name: str | None = None,
    machine: str | None = None,
) -> SyncthingRelease:
    """Возвращает ссылки на архив и контрольные суммы последнего релиза."""
    target = release_platform(platform_name, machine)
    extension = ".zip" if target.startswith("windows-") else ".tar.gz"

    client = session or requests.Session()
    try:
        response = client.get(GITHUB_API_LATEST, timeout=DOWNLOAD_TIMEOUT)
        response.raise_for_status()
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise SyncthingInstallError(
            tr("error.syncthing_install.release_failed", error=exc)
        ) from exc

    if not isinstance(data, dict):
        raise SyncthingInstallError(tr("error.syncthing_install.release_invalid"))
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag:
        raise SyncthingInstallError(tr("error.syncthing_install.release_invalid"))
    version = tag[1:] if tag.startswith("v") else tag
    prefix = f"syncthing-{target}-v{version}{extension}"
    checksum_url: str | None = None
    archive_url: str | None = None
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise SyncthingInstallError(tr("error.syncthing_install.release_invalid"))
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        if name == prefix:
            archive_url = url
        elif name == CHECKSUM_ASSET_NAME:
            checksum_url = url
    if archive_url is None or checksum_url is None:
        raise SyncthingInstallError(tr("error.syncthing_install.asset_missing", version=version))
    return SyncthingRelease(
        version=version,
        archive_name=prefix,
        archive_url=archive_url,
        checksum_url=checksum_url,
    )


def parse_sha256sums(text: str, asset_name: str) -> str | None:
    """Ищет SHA-256 нужного файла в файле контрольных сумм Syncthing."""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("-----", "Hash:")):
            continue
        parts = stripped.split()
        if len(parts) < 2:
            continue
        digest = parts[0].lower()
        name = parts[-1].lstrip("*")
        if name == asset_name and len(digest) == 64:
            return digest
    return None


def download_file(
    url: str,
    destination: Path,
    *,
    session: requests.Session | None = None,
    progress: ProgressCallback | None = None,
) -> Path:
    """Скачивает файл потоком, не держа его целиком в памяти."""
    client = session or requests.Session()
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.part")
    try:
        response = client.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT)
        response.raise_for_status()
        total = _content_length(response)
        downloaded = 0
        with temporary.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK):
                if not chunk:
                    continue
                downloaded += len(chunk)
                if downloaded > MAX_ARCHIVE_BYTES:
                    raise SyncthingInstallError(
                        tr("error.syncthing_install.too_large", limit=MAX_ARCHIVE_BYTES)
                    )
                handle.write(chunk)
                if progress is not None:
                    progress(downloaded, total)
        if total and downloaded != total:
            raise SyncthingInstallError(
                tr("error.syncthing_install.download_incomplete", expected=total, actual=downloaded)
            )
        os.replace(temporary, target)
    except SyncthingInstallError:
        temporary.unlink(missing_ok=True)
        raise
    except (requests.RequestException, OSError, ValueError) as exc:
        temporary.unlink(missing_ok=True)
        raise SyncthingInstallError(
            tr("error.syncthing_install.download_failed", error=exc)
        ) from exc
    return target


def install_from_archive(
    archive_path: Path,
    destination_dir: Path,
    *,
    expected_sha256: str | None = None,
) -> Path:
    """Проверяет архив Syncthing и устанавливает бинарник по расширению."""
    path = Path(archive_path)
    name = path.name.lower()
    if name.endswith(".zip"):
        return install_from_zip(path, destination_dir, expected_sha256=expected_sha256)
    if name.endswith((".tar.gz", ".tgz")):
        return _install_from_tar(path, destination_dir, expected_sha256=expected_sha256)
    raise SyncthingInstallError(tr("error.syncthing_install.unsupported_archive", path=path))


def install_from_zip(
    zip_path: Path,
    destination_dir: Path,
    *,
    expected_sha256: str | None = None,
) -> Path:
    """Проверяет zip, безопасно распаковывает и копирует бинарник Windows."""
    return _install_from_zip(zip_path, destination_dir, expected_sha256=expected_sha256)


def _install_from_zip(
    zip_path: Path,
    destination_dir: Path,
    *,
    expected_sha256: str | None,
) -> Path:
    archive_path = Path(zip_path)
    _verify_archive(archive_path, expected_sha256)

    target_dir = Path(destination_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="syncmachine-syncthing-") as temporary:
        extracted = Path(temporary)
        _safe_extract_zip(archive_path, extracted)
        source = _find_binary(extracted, "syncthing.exe")
        target = managed_syncthing_path(target_dir)
        shutil.copy2(source, target)
    _make_executable(target)
    return target


def _install_from_tar(
    tar_path: Path,
    destination_dir: Path,
    *,
    expected_sha256: str | None,
) -> Path:
    archive_path = Path(tar_path)
    _verify_archive(archive_path, expected_sha256)

    target_dir = Path(destination_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="syncmachine-syncthing-") as temporary:
        extracted = Path(temporary)
        _safe_extract_tar(archive_path, extracted)
        source = _find_binary(extracted, "syncthing")
        target = managed_syncthing_path(target_dir)
        shutil.copy2(source, target)
    _make_executable(target)
    return target


def _verify_archive(archive_path: Path, expected_sha256: str | None) -> None:
    if not archive_path.is_file():
        raise SyncthingInstallError(
            tr("error.syncthing_install.archive_missing", path=archive_path)
        )
    if expected_sha256 is None:
        return
    actual = sha256_file(archive_path)
    if actual.lower() != expected_sha256.lower():
        raise SyncthingInstallError(
            tr(
                "error.syncthing_install.checksum_mismatch",
                expected=expected_sha256,
                actual=actual,
            )
        )


def _make_executable(target: Path) -> None:
    if os.name == "posix":
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def install_bundled_syncthing(
    destination_dir: Path,
    *,
    bundled: Path | None = None,
) -> Path:
    """Копирует встроенный бинарник в управляемый каталог."""
    source = Path(bundled) if bundled is not None else bundled_syncthing_path()
    if not source.is_file():
        raise SyncthingInstallError(tr("error.syncthing_install.bundled_missing", path=source))
    return _copy_binary(source, Path(destination_dir))


def install_external_syncthing(source: Path, destination_dir: Path) -> Path:
    """Копирует выбранный пользователем исполняемый файл в управляемый каталог."""
    selected = Path(source).expanduser()
    if not selected.is_file():
        raise SyncthingInstallError(tr("error.syncthing_install.external_missing", path=selected))
    if selected.name.lower() not in {"syncthing.exe", "syncthing"}:
        raise SyncthingInstallError(tr("error.syncthing_install.external_name", path=selected))
    return _copy_binary(selected, Path(destination_dir))


def download_latest_syncthing(
    destination_dir: Path,
    *,
    session: requests.Session | None = None,
    progress: ProgressCallback | None = None,
    platform_name: str | None = None,
    machine: str | None = None,
) -> Path:
    """Скачивает последний релиз Syncthing с проверкой SHA-256."""
    client = session or requests.Session()
    release = latest_release(client, platform_name=platform_name, machine=machine)
    try:
        response = client.get(release.checksum_url, timeout=DOWNLOAD_TIMEOUT)
        response.raise_for_status()
        checksum_text = response.text
    except requests.RequestException as exc:
        raise SyncthingInstallError(
            tr("error.syncthing_install.checksum_failed", error=exc)
        ) from exc

    expected = parse_sha256sums(checksum_text, release.archive_name)
    if expected is None:
        raise SyncthingInstallError(
            tr("error.syncthing_install.checksum_missing", asset=release.archive_name)
        )

    with tempfile.TemporaryDirectory(prefix="syncmachine-download-") as temporary:
        archive = Path(temporary) / release.archive_name
        download_file(release.archive_url, archive, session=client, progress=progress)
        return install_from_archive(archive, destination_dir, expected_sha256=expected)


def sha256_file(path: Path) -> str:
    """SHA-256 файла в hex."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(DOWNLOAD_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_binary(source: Path, destination_dir: Path) -> Path:
    target_dir = Path(destination_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = managed_syncthing_path(target_dir)
    try:
        if source.resolve() != target.resolve():
            shutil.copy2(source, target)
    except OSError as exc:
        raise SyncthingInstallError(
            tr("error.syncthing_install.copy_failed", source=source, error=exc)
        ) from exc
    _make_executable(target)
    return target


def _safe_extract_zip(archive_path: Path, destination: Path) -> None:
    try:
        archive = zipfile.ZipFile(archive_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise SyncthingInstallError(
            tr("error.syncthing_install.archive_corrupt", error=exc)
        ) from exc

    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > MAX_ARCHIVE_FILES:
            raise SyncthingInstallError(
                tr("error.syncthing_install.too_many_files", limit=MAX_ARCHIVE_FILES)
            )
        total = sum(info.file_size for info in infos)
        if total > MAX_ARCHIVE_BYTES:
            raise SyncthingInstallError(
                tr("error.syncthing_install.too_large", limit=MAX_ARCHIVE_BYTES)
            )
        root = destination.resolve()
        for info in infos:
            if info.flag_bits & 0x1:
                raise SyncthingInstallError(tr("error.syncthing_install.encrypted"))
            mode = info.external_attr >> 16
            if stat.S_IFMT(mode) and stat.S_ISLNK(mode):
                raise SyncthingInstallError(
                    tr("error.syncthing_install.symlink", path=info.filename)
                )
            relative = _safe_relative_name(info.filename)
            target = destination.joinpath(*relative.split("/"))
            if not target.resolve().is_relative_to(root):
                raise SyncthingInstallError(
                    tr("error.syncthing_install.unsafe_path", path=info.filename)
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            try:
                with archive.open(info) as source, target.open("wb") as sink:
                    while chunk := source.read(DOWNLOAD_CHUNK):
                        written += len(chunk)
                        if written > MAX_FILE_BYTES:
                            raise SyncthingInstallError(
                                tr(
                                    "error.syncthing_install.file_too_large",
                                    path=info.filename,
                                )
                            )
                        sink.write(chunk)
            except SyncthingInstallError:
                raise
            except (OSError, RuntimeError) as exc:
                raise SyncthingInstallError(
                    tr("error.syncthing_install.extract_failed", path=info.filename, error=exc)
                ) from exc


def _safe_extract_tar(archive_path: Path, destination: Path) -> None:
    try:
        archive = tarfile.open(archive_path, "r:*")
    except (tarfile.TarError, OSError) as exc:
        raise SyncthingInstallError(
            tr("error.syncthing_install.archive_corrupt", error=exc)
        ) from exc

    with archive:
        members = archive.getmembers()
        files = [member for member in members if member.isreg()]
        if len(files) > MAX_ARCHIVE_FILES:
            raise SyncthingInstallError(
                tr("error.syncthing_install.too_many_files", limit=MAX_ARCHIVE_FILES)
            )
        total = sum(max(member.size, 0) for member in files)
        if total > MAX_ARCHIVE_BYTES:
            raise SyncthingInstallError(
                tr("error.syncthing_install.too_large", limit=MAX_ARCHIVE_BYTES)
            )
        root = destination.resolve()
        for member in members:
            if member.isdir():
                continue
            if member.issym():
                raise SyncthingInstallError(tr("error.syncthing_install.symlink", path=member.name))
            if not member.isreg():
                raise SyncthingInstallError(
                    tr("error.syncthing_install.special_file", path=member.name)
                )
            relative = _safe_relative_name(member.name)
            target = destination.joinpath(*relative.split("/"))
            if not target.resolve().is_relative_to(root):
                raise SyncthingInstallError(
                    tr("error.syncthing_install.unsafe_path", path=member.name)
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            try:
                source = archive.extractfile(member)
                if source is None:
                    raise SyncthingInstallError(
                        tr("error.syncthing_install.extract_failed", path=member.name, error="")
                    )
                with source, target.open("wb") as sink:
                    while chunk := source.read(DOWNLOAD_CHUNK):
                        written += len(chunk)
                        if written > MAX_FILE_BYTES:
                            raise SyncthingInstallError(
                                tr(
                                    "error.syncthing_install.file_too_large",
                                    path=member.name,
                                )
                            )
                        sink.write(chunk)
            except SyncthingInstallError:
                raise
            except (OSError, RuntimeError) as exc:
                raise SyncthingInstallError(
                    tr("error.syncthing_install.extract_failed", path=member.name, error=exc)
                ) from exc


def _find_binary(root: Path, name: str) -> Path:
    candidates = [path for path in root.rglob(name) if path.is_file() and not path.is_symlink()]
    if not candidates:
        raise SyncthingInstallError(tr("error.syncthing_install.binary_missing"))
    candidates.sort(key=lambda path: (len(path.relative_to(root).parts), str(path)))
    return candidates[0]


def _safe_relative_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or normalized.startswith("/") or ":" in normalized.split("/", 1)[0]:
        raise SyncthingInstallError(tr("error.syncthing_install.unsafe_path", path=name))
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SyncthingInstallError(tr("error.syncthing_install.unsafe_path", path=name))
    return normalized


def _content_length(response: Any) -> int:
    headers = getattr(response, "headers", {})
    try:
        value = int(headers.get("Content-Length", 0))
    except (TypeError, ValueError):
        return 0
    return max(value, 0)


__all__ = [
    "CHECKSUM_ASSET_NAME",
    "GITHUB_API_LATEST",
    "SUPPORTED_TARGETS",
    "SyncthingRelease",
    "bundled_syncthing_path",
    "download_file",
    "download_latest_syncthing",
    "install_bundled_syncthing",
    "install_external_syncthing",
    "install_from_archive",
    "install_from_zip",
    "latest_release",
    "managed_syncthing_path",
    "parse_sha256sums",
    "release_archive_name",
    "release_platform",
    "sha256_file",
    "syncthing_binary_name",
]
