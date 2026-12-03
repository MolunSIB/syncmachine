"""Тесты загрузки и установки Syncthing."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest
import requests

from core import syncthing_install as install
from core.errors import SyncthingInstallError


class FakeResponse:
    """Минимальный ответ HTTP-клиента."""

    def __init__(
        self,
        *,
        payload: object = None,
        text: str = "",
        content: bytes = b"",
        headers: dict[str, str] | None = None,
        status: int = 200,
    ) -> None:
        self._payload = payload
        self.text = text
        self._content = content
        self.headers = headers if headers is not None else {}
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"status {self.status_code}")

    def json(self) -> object:
        return self._payload

    def iter_content(self, chunk_size: int = 1) -> object:
        for index in range(0, len(self._content), chunk_size):
            yield self._content[index : index + chunk_size]


class FakeSession:
    """Сессия, отдающая ответы по URL."""

    def __init__(self, responses: dict[str, FakeResponse]) -> None:
        self.responses = responses
        self.requested: list[str] = []

    def get(self, url: str, **kwargs: object) -> FakeResponse:
        self.requested.append(url)
        response = self.responses.get(url)
        if response is None:
            raise requests.ConnectionError(url)
        return response


def make_release_payload(
    version: str = "2.1.7",
    archive_name: str | None = None,
) -> dict[str, object]:
    """Ответ GitHub API с нужными файлами релиза."""
    archive = archive_name or f"syncthing-windows-amd64-v{version}.zip"
    return {
        "tag_name": f"v{version}",
        "assets": [
            {
                "name": archive,
                "browser_download_url": f"https://example/{archive}",
            },
            {
                "name": install.CHECKSUM_ASSET_NAME,
                "browser_download_url": "https://example/checksums",
            },
        ],
    }


def write_zip(path: Path, files: dict[str, bytes]) -> Path:
    """Создаёт zip-архив из словаря путей и содержимого."""
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def binary_zip_bytes(data: bytes = b"binary") -> bytes:
    """Архив Syncthing с вложенным бинарником."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("syncthing-windows-amd64-v2.1.7/syncthing.exe", data)
    return buffer.getvalue()


def write_tar(path: Path, files: dict[str, bytes], *, mode: int = 0o755) -> Path:
    """Создаёт tar.gz из словаря путей и содержимого."""
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            archive.addfile(info, io.BytesIO(data))
    return path


def binary_tar_bytes(data: bytes = b"binary") -> bytes:
    """Linux-архив Syncthing с вложенным бинарником."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("syncthing-linux-amd64-v2.1.7/syncthing")
        info.size = len(data)
        info.mode = 0o755
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_latest_release_finds_windows_assets() -> None:
    """Версия и ссылки берутся из последнего релиза."""
    session = FakeSession({install.GITHUB_API_LATEST: FakeResponse(payload=make_release_payload())})

    release = install.latest_release(
        session,  # type: ignore[arg-type]
        platform_name="win32",
        machine="amd64",
    )

    assert release.version == "2.1.7"
    assert release.archive_name == "syncthing-windows-amd64-v2.1.7.zip"
    assert release.archive_url.endswith(".zip")
    assert release.checksum_url == "https://example/checksums"


def test_latest_release_finds_linux_amd64_assets() -> None:
    """Для Linux выбирается tar.gz нужной архитектуры."""
    archive = "syncthing-linux-amd64-v2.1.7.tar.gz"
    payload = make_release_payload(archive_name=archive)
    session = FakeSession({install.GITHUB_API_LATEST: FakeResponse(payload=payload)})

    release = install.latest_release(
        session,  # type: ignore[arg-type]
        platform_name="linux",
        machine="x86_64",
    )

    assert release.archive_name == archive
    assert release.archive_url.endswith(".tar.gz")


def test_latest_release_finds_linux_arm64_assets() -> None:
    """Архитектура aarch64 отображается на linux-arm64."""
    archive = "syncthing-linux-arm64-v2.1.7.tar.gz"
    payload = make_release_payload(archive_name=archive)
    session = FakeSession({install.GITHUB_API_LATEST: FakeResponse(payload=payload)})

    release = install.latest_release(
        session,  # type: ignore[arg-type]
        platform_name="linux",
        machine="aarch64",
    )

    assert release.archive_name == archive


def test_latest_release_requires_supported_platform() -> None:
    """На неподдерживаемой платформе автоматическая загрузка не обещается."""
    with pytest.raises(SyncthingInstallError):
        install.latest_release(platform_name="darwin", machine="arm64")


def test_latest_release_reports_network_error() -> None:
    """Сетевая ошибка превращается в доменную."""
    with pytest.raises(SyncthingInstallError):
        install.latest_release(FakeSession({}))  # type: ignore[arg-type]


def test_latest_release_rejects_unexpected_payload() -> None:
    """Неожиданный JSON не приводит к падению с KeyError."""
    session = FakeSession({install.GITHUB_API_LATEST: FakeResponse(payload={"tag_name": "v1.0.0"})})

    with pytest.raises(SyncthingInstallError):
        install.latest_release(session)  # type: ignore[arg-type]


def test_latest_release_requires_checksum_asset() -> None:
    """Без файла контрольных сумм релиз не принимается."""
    payload = make_release_payload()
    payload["assets"] = [{"name": "syncthing-windows-amd64-v2.1.7.zip", "url": "x"}]
    session = FakeSession({install.GITHUB_API_LATEST: FakeResponse(payload=payload)})

    with pytest.raises(SyncthingInstallError):
        install.latest_release(session)  # type: ignore[arg-type]


def test_parse_sha256sums_ignores_signature_header() -> None:
    """Подпись и заголовок не мешают найти хеш."""
    name = "syncthing-windows-amd64-v2.1.7.zip"
    digest = "a" * 64
    text = (
        "-----BEGIN PGP SIGNED MESSAGE-----\n"
        "Hash: SHA256\n\n"
        f"{digest}  {name}\n"
        "-----BEGIN PGP SIGNATURE-----\n"
    )

    assert install.parse_sha256sums(text, name) == digest
    assert install.parse_sha256sums(text, "other.zip") is None


def test_parse_sha256sums_supports_binary_marker() -> None:
    """Звёздочка перед именем файла допускается."""
    name = "archive.zip"
    digest = "b" * 64

    assert install.parse_sha256sums(f"{digest} *{name}\n", name) == digest


def test_download_file_reports_progress(tmp_path: Path) -> None:
    """Файл скачивается потоком, прогресс отдаётся наружу."""
    content = b"payload"
    session = FakeSession(
        {"https://example/file": FakeResponse(content=content, headers={"Content-Length": "7"})}
    )
    progress: list[tuple[int, int]] = []

    target = install.download_file(
        "https://example/file",
        tmp_path / "file.bin",
        session=session,  # type: ignore[arg-type]
        progress=lambda done, total: progress.append((done, total)),
    )

    assert target.read_bytes() == content
    assert progress == [(7, 7)]


def test_download_file_detects_incomplete_transfer(tmp_path: Path) -> None:
    """Обрыв загрузки не оставляет частичный файл под рабочим именем."""
    session = FakeSession(
        {"https://example/file": FakeResponse(content=b"abc", headers={"Content-Length": "9"})}
    )

    with pytest.raises(SyncthingInstallError):
        install.download_file(
            "https://example/file",
            tmp_path / "file.bin",
            session=session,  # type: ignore[arg-type]
        )

    assert not (tmp_path / "file.bin").exists()


def test_download_file_enforces_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Слишком большой ответ обрывается до записи на диск."""
    monkeypatch.setattr(install, "MAX_ARCHIVE_BYTES", 2)
    session = FakeSession(
        {"https://example/file": FakeResponse(content=b"abc", headers={"Content-Length": "3"})}
    )

    with pytest.raises(SyncthingInstallError):
        install.download_file(
            "https://example/file",
            tmp_path / "file.bin",
            session=session,  # type: ignore[arg-type]
        )


def test_install_from_zip_copies_binary(tmp_path: Path) -> None:
    """Бинарник из вложенного каталога оказывается в управляемом каталоге."""
    archive = write_zip(tmp_path / "release.zip", {"nested/syncthing.exe": b"binary"})

    target = install.install_from_zip(
        archive,
        tmp_path / "managed",
        expected_sha256=install.sha256_file(archive),
    )

    assert target.read_bytes() == b"binary"
    assert target.name == install.syncthing_binary_name()


def test_install_from_zip_checks_sha256(tmp_path: Path) -> None:
    """Несовпадение контрольной суммы блокирует установку."""
    archive = write_zip(tmp_path / "release.zip", {"syncthing.exe": b"binary"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed", expected_sha256="0" * 64)

    assert not (tmp_path / "managed" / install.syncthing_binary_name()).exists()


def test_install_from_archive_copies_linux_binary(tmp_path: Path) -> None:
    """tar.gz с Linux-бинарником устанавливается и получает права запуска."""
    archive = write_tar(
        tmp_path / "release.tar.gz",
        {"syncthing-linux-amd64-v2.1.7/syncthing": b"linux-binary"},
    )

    target = install.install_from_archive(
        archive,
        tmp_path / "managed",
        expected_sha256=install.sha256_file(archive),
    )

    assert target.read_bytes() == b"linux-binary"
    assert target.name == install.syncthing_binary_name()
    if os.name == "posix":
        assert target.stat().st_mode & stat.S_IXUSR


def test_install_from_archive_dispatches_zip(tmp_path: Path) -> None:
    """zip-архив Windows устанавливается через прежний путь."""
    archive = write_zip(tmp_path / "release.zip", {"nested/syncthing.exe": b"windows-binary"})

    target = install.install_from_archive(archive, tmp_path / "managed")

    assert target.read_bytes() == b"windows-binary"


def test_install_from_archive_rejects_unknown_format(tmp_path: Path) -> None:
    """Неподдерживаемое расширение не пытаются распаковать."""
    archive = tmp_path / "release.rar"
    archive.write_bytes(b"not an archive")

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive, tmp_path / "managed")


def test_install_from_tar_requires_linux_binary(tmp_path: Path) -> None:
    """tar.gz без файла syncthing отклоняется."""
    archive = write_tar(tmp_path / "release.tar.gz", {"readme.txt": b"text"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive, tmp_path / "managed")


def test_install_from_tar_rejects_traversal(tmp_path: Path) -> None:
    """Выход за пределы каталога распаковки запрещён и в tar."""
    archive = write_tar(tmp_path / "release.tar.gz", {"../escape": b"bad"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive, tmp_path / "managed")

    assert not (tmp_path / "escape").exists()


def test_install_from_tar_rejects_symlink(tmp_path: Path) -> None:
    """Символические ссылки в tar отклоняются."""
    archive_path = tmp_path / "release.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        info = tarfile.TarInfo("syncthing")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        archive.addfile(info)

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive_path, tmp_path / "managed")


def test_install_from_tar_rejects_special_file(tmp_path: Path) -> None:
    """Устройства и другие специальные файлы не поддерживаются."""
    archive_path = tmp_path / "release.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        info = tarfile.TarInfo("syncthing")
        info.type = tarfile.CHRTYPE
        archive.addfile(info)

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive_path, tmp_path / "managed")


def test_install_from_tar_limits_file_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ограничение на число файлов действует и для tar."""
    monkeypatch.setattr(install, "MAX_ARCHIVE_FILES", 1)
    archive = write_tar(
        tmp_path / "release.tar.gz",
        {"a/syncthing": b"binary", "a/readme.txt": b"text"},
    )

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive, tmp_path / "managed")


def test_install_from_tar_limits_total_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Суммарный размер tar-архива ограничен."""
    monkeypatch.setattr(install, "MAX_ARCHIVE_BYTES", 2)
    archive = write_tar(tmp_path / "release.tar.gz", {"syncthing": b"binary"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_archive(archive, tmp_path / "managed")


def test_install_from_zip_requires_existing_archive(tmp_path: Path) -> None:
    """Отсутствующий архив — доменная ошибка."""
    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(tmp_path / "missing.zip", tmp_path / "managed")


def test_install_from_zip_rejects_corrupt_archive(tmp_path: Path) -> None:
    """Повреждённый zip не распаковывается частично."""
    archive = tmp_path / "bad.zip"
    archive.write_bytes(b"not a zip")

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed")


def test_install_from_zip_requires_binary(tmp_path: Path) -> None:
    """Архив без Syncthing бесполезен."""
    archive = write_zip(tmp_path / "release.zip", {"readme.txt": b"text"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed")


def test_install_from_zip_rejects_traversal(tmp_path: Path) -> None:
    """Выход за пределы каталога распаковки запрещён."""
    archive = write_zip(tmp_path / "release.zip", {"../escape.exe": b"bad"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed")

    assert not (tmp_path / "escape.exe").exists()


def test_install_from_zip_rejects_symlink(tmp_path: Path) -> None:
    """Символические ссылки в архиве не поддерживаются."""
    archive_path = tmp_path / "release.zip"
    info = zipfile.ZipInfo("link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(info, "target")

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive_path, tmp_path / "managed")


def test_install_from_zip_limits_file_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ограничение на число файлов защищает от архивных бомб."""
    monkeypatch.setattr(install, "MAX_ARCHIVE_FILES", 1)
    archive = write_zip(
        tmp_path / "release.zip",
        {"syncthing.exe": b"binary", "readme.txt": b"text"},
    )

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed")


def test_install_from_zip_limits_single_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отдельный файл тоже ограничен по размеру."""
    monkeypatch.setattr(install, "MAX_FILE_BYTES", 2)
    archive = write_zip(tmp_path / "release.zip", {"syncthing.exe": b"binary"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed")


def test_install_from_zip_limits_total_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Суммарный размер архива ограничен."""
    monkeypatch.setattr(install, "MAX_ARCHIVE_BYTES", 2)
    archive = write_zip(tmp_path / "release.zip", {"syncthing.exe": b"binary"})

    with pytest.raises(SyncthingInstallError):
        install.install_from_zip(archive, tmp_path / "managed")


def test_install_bundled_copies_file(tmp_path: Path) -> None:
    """Встроенная копия копируется в управляемый каталог."""
    bundled = tmp_path / "vendor" / install.syncthing_binary_name()
    bundled.parent.mkdir()
    bundled.write_bytes(b"bundled")

    target = install.install_bundled_syncthing(tmp_path / "managed", bundled=bundled)

    assert target.read_bytes() == b"bundled"


def test_install_bundled_requires_source(tmp_path: Path) -> None:
    """Без встроенного файла установка не притворяется успешной."""
    with pytest.raises(SyncthingInstallError):
        install.install_bundled_syncthing(
            tmp_path / "managed",
            bundled=tmp_path / "missing" / install.syncthing_binary_name(),
        )


def test_install_external_copies_named_binary(tmp_path: Path) -> None:
    """Выбранный пользователем syncthing.exe копируется как есть."""
    source = tmp_path / "downloads" / "syncthing.exe"
    source.parent.mkdir()
    source.write_bytes(b"external")

    target = install.install_external_syncthing(source, tmp_path / "managed")

    assert target.read_bytes() == b"external"


def test_install_external_requires_expected_name(tmp_path: Path) -> None:
    """Случайный exe не принимается вместо Syncthing."""
    source = tmp_path / "other.exe"
    source.write_bytes(b"x")

    with pytest.raises(SyncthingInstallError):
        install.install_external_syncthing(source, tmp_path / "managed")


def test_install_external_requires_existing_file(tmp_path: Path) -> None:
    """Отсутствующий файл даёт понятную ошибку."""
    with pytest.raises(SyncthingInstallError):
        install.install_external_syncthing(
            tmp_path / "missing" / "syncthing.exe",
            tmp_path / "managed",
        )


def test_download_latest_verifies_and_installs(tmp_path: Path) -> None:
    """Загрузка с GitHub завершается установкой после проверки хеша."""
    archive = binary_zip_bytes(b"downloaded")
    payload = make_release_payload()
    checksum_text = f"{hashlib.sha256(archive).hexdigest()}  syncthing-windows-amd64-v2.1.7.zip\n"
    session = FakeSession(
        {
            install.GITHUB_API_LATEST: FakeResponse(payload=payload),
            "https://example/checksums": FakeResponse(text=checksum_text),
            "https://example/syncthing-windows-amd64-v2.1.7.zip": FakeResponse(
                content=archive,
                headers={"Content-Length": str(len(archive))},
            ),
        }
    )

    target = install.download_latest_syncthing(
        tmp_path / "managed",
        session=session,  # type: ignore[arg-type]
        platform_name="win32",
        machine="amd64",
    )

    assert target.read_bytes() == b"downloaded"


def test_download_latest_installs_linux_tar(tmp_path: Path) -> None:
    """Для Linux скачивается tar.gz и распаковывается с проверкой хеша."""
    archive = binary_tar_bytes(b"downloaded-linux")
    archive_name = "syncthing-linux-amd64-v2.1.7.tar.gz"
    payload = make_release_payload(archive_name=archive_name)
    checksum_text = f"{hashlib.sha256(archive).hexdigest()}  {archive_name}\n"
    session = FakeSession(
        {
            install.GITHUB_API_LATEST: FakeResponse(payload=payload),
            "https://example/checksums": FakeResponse(text=checksum_text),
            f"https://example/{archive_name}": FakeResponse(
                content=archive,
                headers={"Content-Length": str(len(archive))},
            ),
        }
    )

    target = install.download_latest_syncthing(
        tmp_path / "managed",
        session=session,  # type: ignore[arg-type]
        platform_name="linux",
        machine="x86_64",
    )

    assert target.read_bytes() == b"downloaded-linux"


def test_download_latest_requires_checksum_entry(tmp_path: Path) -> None:
    """Без записи в списке контрольных сумм архив не принимается."""
    payload = make_release_payload()
    session = FakeSession(
        {
            install.GITHUB_API_LATEST: FakeResponse(payload=payload),
            "https://example/checksums": FakeResponse(text=""),
        }
    )

    with pytest.raises(SyncthingInstallError):
        install.download_latest_syncthing(
            tmp_path / "managed",
            session=session,  # type: ignore[arg-type]
        )


def test_download_latest_reports_checksum_download_error(tmp_path: Path) -> None:
    """Недоступный файл контрольных сумм останавливает установку."""
    payload = make_release_payload()
    session = FakeSession({install.GITHUB_API_LATEST: FakeResponse(payload=payload)})

    with pytest.raises(SyncthingInstallError):
        install.download_latest_syncthing(
            tmp_path / "managed",
            session=session,  # type: ignore[arg-type]
        )


def test_bundled_path_points_to_repository_vendor() -> None:
    """В исходниках встроенная копия ищется в vendor/syncthing."""
    path = install.bundled_syncthing_path()

    assert path.parent.name == "syncthing"
    assert path.name == install.syncthing_binary_name()
