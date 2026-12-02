"""Тесты безопасной установки плагинов из zip (шаг 14a-2)."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from core import plugin_package
from core.errors import PluginPackageError
from core.plugin_package import (
    QUARANTINE_DIR_NAME,
    QuarantinedPackage,
    activate_package,
    discard_package,
    inspect_plugin_zip,
    install_plugin_zip,
    list_quarantined,
    sign_manifest,
)
from core.plugin_trust import PublisherTrustStore
from core.security import (
    canonical_json,
    generate_keypair,
    public_key_fingerprint,
    public_key_to_b64,
    verify_bytes,
)
from tests.fakes.plugin_package import DEFAULT_SOURCE, add_symlink_member, make_plugin_zip


def make_trust_store(tmp_path: Path) -> PublisherTrustStore:
    """Пустое хранилище доверия в изолированном файле."""
    return PublisherTrustStore(tmp_path / "trust.json")


def test_inspect_unsigned_package(tmp_path: Path) -> None:
    """Корректный неподписанный архив проходит проверку."""
    spec = make_plugin_zip(tmp_path)
    result = inspect_plugin_zip(spec.path)

    assert result.manifest.plugin_id == "demo"
    assert result.manifest.title == "Демо"
    assert result.manifest.version == "1.0.0"
    assert result.signed is False
    assert result.signature_valid is False
    assert result.fingerprint is None


def test_inspect_signed_package(tmp_path: Path) -> None:
    """Подпись Ed25519 проверяется, отпечаток совпадает с ключом."""
    spec = make_plugin_zip(tmp_path, sign=True)
    result = inspect_plugin_zip(spec.path)

    assert result.signed is True
    assert result.signature_valid is True
    assert result.fingerprint == spec.fingerprint
    assert result.manifest.public_key == spec.public_key


def test_single_top_level_folder(tmp_path: Path) -> None:
    """Архив с единственным каталогом верхнего уровня тоже принимается."""
    spec = make_plugin_zip(tmp_path, prefix="demo/")
    result = inspect_plugin_zip(spec.path)

    assert result.manifest.plugin_id == "demo"


def test_manifest_missing(tmp_path: Path) -> None:
    """Без plugin.json архив отклоняется."""
    spec = make_plugin_zip(tmp_path, omit_manifest=True)
    with pytest.raises(PluginPackageError, match="plugin.json"):
        inspect_plugin_zip(spec.path)


def test_manifest_is_not_object() -> None:
    """Манифест должен быть JSON-объектом."""
    with pytest.raises(PluginPackageError):
        plugin_package.PluginManifest.from_dict(["не объект"])


def test_unsupported_schema(tmp_path: Path) -> None:
    """Версия формата пакета проверяется."""
    spec = make_plugin_zip(tmp_path, manifest={"schema": 99})
    with pytest.raises(PluginPackageError, match="пакета"):
        inspect_plugin_zip(spec.path)


def test_unsupported_api_version(tmp_path: Path) -> None:
    """Версия API плагина должна поддерживаться приложением."""
    spec = make_plugin_zip(tmp_path, manifest={"api_version": 99})
    with pytest.raises(PluginPackageError, match="API"):
        inspect_plugin_zip(spec.path)


@pytest.mark.parametrize("plugin_id", ["Bad", "1demo", "demo-plugin", ""])
def test_invalid_plugin_id(tmp_path: Path, plugin_id: str) -> None:
    """Идентификатор плагина проверяется по формату."""
    spec = make_plugin_zip(tmp_path, plugin_id=plugin_id)
    with pytest.raises(PluginPackageError):
        inspect_plugin_zip(spec.path)


@pytest.mark.parametrize("version", ["", "v1", "1.0 beta", "1..2"])
def test_invalid_version(tmp_path: Path, version: str) -> None:
    """Версия должна состоять из чисел и разделителей."""
    spec = make_plugin_zip(tmp_path, version=version)
    with pytest.raises(PluginPackageError):
        inspect_plugin_zip(spec.path)


def test_entry_must_be_safe_python_file(tmp_path: Path) -> None:
    """Точка входа не может выходить за пределы пакета."""
    spec = make_plugin_zip(tmp_path, manifest={"entry": "../evil.py"})
    with pytest.raises(PluginPackageError):
        inspect_plugin_zip(spec.path)


def test_entry_must_be_in_manifest(tmp_path: Path) -> None:
    """Точка входа обязана присутствовать в списке файлов."""
    spec = make_plugin_zip(tmp_path, manifest={"entry": "main.py"})
    with pytest.raises(PluginPackageError, match="Точка входа"):
        inspect_plugin_zip(spec.path)


def test_files_list_is_required(tmp_path: Path) -> None:
    """Манифест без файлов отклоняется."""
    spec = make_plugin_zip(tmp_path, manifest={"files": {}})
    with pytest.raises(PluginPackageError):
        inspect_plugin_zip(spec.path)


def test_invalid_hash(tmp_path: Path) -> None:
    """Хэш файла должен быть SHA-256 в hex."""
    spec = make_plugin_zip(tmp_path, manifest={"files": {"plugin.py": "xyz"}})
    with pytest.raises(PluginPackageError, match="хэш"):
        inspect_plugin_zip(spec.path)


def test_missing_manifest_file(tmp_path: Path) -> None:
    """Файл из манифеста обязан быть в архиве."""
    spec = make_plugin_zip(
        tmp_path,
        manifest={
            "files": {
                "plugin.py": hashlib.sha256(DEFAULT_SOURCE).hexdigest(),
                "helper.py": "1" * 64,
            }
        },
    )
    with pytest.raises(PluginPackageError, match="отсутствует"):
        inspect_plugin_zip(spec.path)


def test_hash_mismatch(tmp_path: Path) -> None:
    """Подмена содержимого файла обнаруживается по хэшу."""
    spec = make_plugin_zip(tmp_path, tamper={"plugin.py": b"PLUGIN = None\n# tampered\n"})
    with pytest.raises(PluginPackageError, match="Хэш"):
        inspect_plugin_zip(spec.path)


def test_extra_file_is_rejected(tmp_path: Path) -> None:
    """Файлы вне манифеста не допускаются."""
    spec = make_plugin_zip(tmp_path, extra={"secret.py": b"print('x')\n"})
    with pytest.raises(PluginPackageError, match="вне манифеста"):
        inspect_plugin_zip(spec.path)


@pytest.mark.parametrize("member", ["../evil.txt", "/evil.txt", "demo/../../evil.txt"])
def test_unsafe_paths_are_rejected(tmp_path: Path, member: str) -> None:
    """Обход каталога и абсолютные пути запрещены."""
    spec = make_plugin_zip(tmp_path, raw={member: b"x"})
    with pytest.raises(PluginPackageError, match="Небезопасный путь"):
        inspect_plugin_zip(spec.path)


def test_symlink_is_rejected(tmp_path: Path) -> None:
    """Символические ссылки внутри архива запрещены."""
    spec = make_plugin_zip(tmp_path)
    add_symlink_member(spec.path, "link.py")
    with pytest.raises(PluginPackageError, match="Символические ссылки"):
        inspect_plugin_zip(spec.path)


def test_duplicate_names_are_rejected(tmp_path: Path) -> None:
    """Имена файлов сравниваются без учёта регистра."""
    spec = make_plugin_zip(tmp_path, raw={"PLUGIN.PY": b"x"})
    with pytest.raises(PluginPackageError, match="несколько раз"):
        inspect_plugin_zip(spec.path)


def test_too_many_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Количество файлов в архиве ограничено."""
    monkeypatch.setattr(plugin_package, "MAX_ARCHIVE_FILES", 1)
    spec = make_plugin_zip(tmp_path)
    with pytest.raises(PluginPackageError, match="Слишком много файлов"):
        inspect_plugin_zip(spec.path)


def test_file_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Размер отдельного файла ограничен."""
    monkeypatch.setattr(plugin_package, "MAX_FILE_BYTES", 4)
    spec = make_plugin_zip(tmp_path)
    with pytest.raises(PluginPackageError, match="слишком большой"):
        inspect_plugin_zip(spec.path)


def test_archive_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Суммарный размер архива ограничен."""
    monkeypatch.setattr(plugin_package, "MAX_ARCHIVE_BYTES", 4)
    spec = make_plugin_zip(tmp_path)
    with pytest.raises(PluginPackageError, match="Архив слишком большой"):
        inspect_plugin_zip(spec.path)


def test_incomplete_signature(tmp_path: Path) -> None:
    """Публичный ключ без подписи считается ошибкой."""
    _private, public_key = generate_keypair()
    spec = make_plugin_zip(
        tmp_path,
        manifest={"public_key": public_key_to_b64(public_key)},
    )
    with pytest.raises(PluginPackageError, match="public_key/signature"):
        inspect_plugin_zip(spec.path)


def test_invalid_signature(tmp_path: Path) -> None:
    """Неверная подпись отклоняется."""
    wrong = base64.urlsafe_b64encode(b"\x00" * 64).decode("ascii")
    spec = make_plugin_zip(tmp_path, sign=True, signature_override=wrong)
    with pytest.raises(PluginPackageError, match="Подпись"):
        inspect_plugin_zip(spec.path)


def test_sign_manifest_roundtrip() -> None:
    """sign_manifest подписывает канонический JSON без поля signature."""
    private_key, public_key = generate_keypair()
    manifest = {"plugin_id": "demo", "version": "1.0.0"}
    signed = sign_manifest(manifest, private_key, public_key_to_b64(public_key))
    payload = {key: value for key, value in signed.items() if key != "signature"}

    assert signed["public_key"] == public_key_to_b64(public_key)
    assert verify_bytes(canonical_json(payload), str(signed["signature"]), public_key)
    assert len(public_key_fingerprint(public_key)) == 16


def test_install_unsigned_requires_permission(tmp_path: Path) -> None:
    """Без разрешения неподписанный пакет не устанавливается."""
    spec = make_plugin_zip(tmp_path)
    trust = make_trust_store(tmp_path)
    plugins_dir = tmp_path / "plugins"

    with pytest.raises(PluginPackageError, match="не подписан"):
        install_plugin_zip(spec.path, plugins_dir, trust)


def test_install_unsigned_and_activate(tmp_path: Path) -> None:
    """Разрешённый пакет попадает в карантин и активируется вручную."""
    spec = make_plugin_zip(tmp_path)
    trust = make_trust_store(tmp_path)
    plugins_dir = tmp_path / "plugins"

    package = install_plugin_zip(spec.path, plugins_dir, trust, allow_unsigned=True)

    assert package.signed is False
    assert package.fingerprint is None
    assert package.path.parent == plugins_dir / QUARANTINE_DIR_NAME
    assert (package.path / "plugin.py").is_file()
    assert (package.path / "_package.json").is_file()
    assert [item.plugin_id for item in list_quarantined(plugins_dir)] == ["demo"]

    target = activate_package(package, plugins_dir)

    assert target == plugins_dir / "demo"
    assert (target / "plugin.py").is_file()
    assert not (target / "_package.json").exists()
    assert list_quarantined(plugins_dir) == ()


def test_install_signed_unknown_publisher_denied(tmp_path: Path) -> None:
    """Подписанный пакет неизвестного издателя требует явного доверия."""
    spec = make_plugin_zip(tmp_path, sign=True)
    trust = make_trust_store(tmp_path)

    with pytest.raises(PluginPackageError, match="не является доверенным"):
        install_plugin_zip(spec.path, tmp_path / "plugins", trust)


def test_install_signed_trusts_publisher(tmp_path: Path) -> None:
    """Решение о доверии сохраняется вместе с пакетом."""
    spec = make_plugin_zip(tmp_path, sign=True)
    trust = make_trust_store(tmp_path)
    plugins_dir = tmp_path / "plugins"

    package = install_plugin_zip(
        spec.path,
        plugins_dir,
        trust,
        trust_publisher=True,
    )

    assert package.signed is True
    assert package.fingerprint == spec.fingerprint
    assert spec.fingerprint is not None
    assert spec.public_key is not None
    assert trust.is_trusted(spec.fingerprint)
    publisher = trust.get(spec.fingerprint)
    assert publisher is not None
    assert publisher.public_key == spec.public_key


def test_install_signed_already_trusted(tmp_path: Path) -> None:
    """Повторная установка от доверенного издателя не спрашивает ключ."""
    spec = make_plugin_zip(tmp_path, sign=True)
    trust = make_trust_store(tmp_path)
    assert spec.fingerprint is not None
    assert spec.public_key is not None
    trust.trust(spec.fingerprint, spec.public_key, "Tester")

    package = install_plugin_zip(spec.path, tmp_path / "plugins", trust)

    assert package.fingerprint == spec.fingerprint


def test_discard_package(tmp_path: Path) -> None:
    """Пакет удаляется из карантина, повторное удаление безопасно."""
    spec = make_plugin_zip(tmp_path)
    trust = make_trust_store(tmp_path)
    plugins_dir = tmp_path / "plugins"
    package = install_plugin_zip(spec.path, plugins_dir, trust, allow_unsigned=True)

    assert discard_package(package) is True
    assert not package.path.exists()
    assert discard_package(package) is False


def test_activate_rejects_package_outside_quarantine(tmp_path: Path) -> None:
    """Активировать можно только каталог внутри карантина."""
    outside = tmp_path / "outside"
    outside.mkdir()
    package = QuarantinedPackage(
        plugin_id="demo",
        title="Демо",
        version="1.0.0",
        path=outside,
        fingerprint=None,
        signed=False,
        source_name="demo.zip",
        installed_at="2026-01-01T00:00:00+00:00",
    )

    with pytest.raises(PluginPackageError, match="вне карантина"):
        activate_package(package, tmp_path / "plugins")


def test_activate_backs_up_previous_version(tmp_path: Path) -> None:
    """Старая версия плагина сохраняется в _backup."""
    spec = make_plugin_zip(tmp_path)
    trust = make_trust_store(tmp_path)
    plugins_dir = tmp_path / "plugins"
    previous = plugins_dir / "demo"
    previous.mkdir(parents=True)
    (previous / "old.txt").write_text("старое", encoding="utf-8")

    package = install_plugin_zip(spec.path, plugins_dir, trust, allow_unsigned=True)
    target = activate_package(package, plugins_dir)

    assert (target / "plugin.py").is_file()
    assert not (target / "old.txt").exists()
    backups = list((plugins_dir / "_backup").glob("demo-*/old.txt"))
    assert len(backups) == 1


def test_list_quarantined_skips_corrupt_entry(tmp_path: Path) -> None:
    """Повреждённая запись карантина не ломает список."""
    plugins_dir = tmp_path / "plugins"
    broken = plugins_dir / QUARANTINE_DIR_NAME / "broken"
    broken.mkdir(parents=True)
    (broken / "_package.json").write_text("{not json", encoding="utf-8")

    assert list_quarantined(plugins_dir) == ()


def test_list_quarantined_requires_metadata(tmp_path: Path) -> None:
    """Каталог без _package.json пропускается."""
    plugins_dir = tmp_path / "plugins"
    (plugins_dir / QUARANTINE_DIR_NAME / "empty").mkdir(parents=True)

    assert list_quarantined(plugins_dir) == ()


def test_quarantined_metadata_roundtrip(tmp_path: Path) -> None:
    """Метаданные карантина читаются обратно без потерь."""
    spec = make_plugin_zip(tmp_path)
    trust = make_trust_store(tmp_path)
    package = install_plugin_zip(
        spec.path,
        tmp_path / "plugins",
        trust,
        allow_unsigned=True,
    )

    stored = list_quarantined(tmp_path / "plugins")[0]

    assert stored.plugin_id == package.plugin_id
    assert stored.title == package.title
    assert stored.version == package.version
    assert stored.source_name == package.source_name
    assert stored.signed is False
    assert (
        json.loads((stored.path / "_package.json").read_text(encoding="utf-8"))["plugin_id"]
        == "demo"
    )
