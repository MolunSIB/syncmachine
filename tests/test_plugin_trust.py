"""Тесты доверия издателям плагинов по модели TOFU (шаг 14a-2)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.errors import PluginTrustError
from core.plugin_trust import TRUST_VERSION, PublisherTrustStore
from core.security import generate_keypair, public_key_fingerprint, public_key_to_b64


def make_publisher() -> tuple[str, str]:
    """Пара «публичный ключ, отпечаток»."""
    _private, public_key = generate_keypair()
    return public_key_to_b64(public_key), public_key_fingerprint(public_key)


def test_missing_file_is_empty(tmp_path: Path) -> None:
    """Без файла доверия список издателей пуст."""
    store = PublisherTrustStore(tmp_path / "trust.json")

    assert store.publishers() == ()
    assert store.is_trusted("0" * 16) is False


def test_trust_persists(tmp_path: Path) -> None:
    """Решение о доверии сохраняется и читается новым экземпляром."""
    path = tmp_path / "trust.json"
    public_key, fingerprint = make_publisher()
    store = PublisherTrustStore(path)

    publisher = store.trust(fingerprint, public_key, "Издатель")

    assert publisher.fingerprint == fingerprint
    assert publisher.name == "Издатель"
    assert path.is_file()
    reloaded = PublisherTrustStore(path)
    assert reloaded.is_trusted(fingerprint)
    assert reloaded.get(fingerprint) == publisher
    assert [item.fingerprint for item in reloaded.publishers()] == [fingerprint]


def test_trust_same_key_is_idempotent(tmp_path: Path) -> None:
    """Повторное доверие тому же ключу не меняет запись."""
    public_key, fingerprint = make_publisher()
    store = PublisherTrustStore(tmp_path / "trust.json")
    first = store.trust(fingerprint, public_key, "Первый")
    second = store.trust(fingerprint, public_key, "Второй")

    assert second == first
    assert len(store.publishers()) == 1


def test_trust_conflicting_key_is_rejected(tmp_path: Path) -> None:
    """Тот же отпечаток с другим ключом считается подменой."""
    public_key, fingerprint = make_publisher()
    other_key, _other_fingerprint = make_publisher()
    store = PublisherTrustStore(tmp_path / "trust.json")
    store.trust(fingerprint, public_key, "Издатель")

    with pytest.raises(PluginTrustError):
        store.trust(fingerprint, other_key, "Издатель")


def test_remove_revokes_trust(tmp_path: Path) -> None:
    """Отзыв доверия удаляет запись и сохраняет файл."""
    public_key, fingerprint = make_publisher()
    store = PublisherTrustStore(tmp_path / "trust.json")
    store.trust(fingerprint, public_key, "Издатель")

    assert store.remove(fingerprint) is True
    assert store.remove(fingerprint) is False
    assert store.is_trusted(fingerprint) is False
    assert PublisherTrustStore(store.path).publishers() == ()


def test_invalid_fingerprint_rejected(tmp_path: Path) -> None:
    """Отпечаток должен быть hex-строкой разумной длины."""
    public_key, _fingerprint = make_publisher()
    store = PublisherTrustStore(tmp_path / "trust.json")

    with pytest.raises(PluginTrustError):
        store.trust("not-hex", public_key, "Издатель")


def test_invalid_public_key_rejected(tmp_path: Path) -> None:
    """Повреждённый публичный ключ не попадает в хранилище."""
    _public_key, fingerprint = make_publisher()
    store = PublisherTrustStore(tmp_path / "trust.json")

    with pytest.raises(PluginTrustError):
        store.trust(fingerprint, "abc", "Издатель")


def test_corrupt_file_is_reported(tmp_path: Path) -> None:
    """Повреждённый JSON даёт понятную ошибку."""
    path = tmp_path / "trust.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(PluginTrustError, match="повреждён"):
        PublisherTrustStore(path).load()


def test_unsupported_version_is_reported(tmp_path: Path) -> None:
    """Версия файла доверия проверяется."""
    path = tmp_path / "trust.json"
    path.write_text(
        json.dumps({"version": TRUST_VERSION + 1, "publishers": {}}),
        encoding="utf-8",
    )

    with pytest.raises(PluginTrustError, match="версия"):
        PublisherTrustStore(path).load()


def test_invalid_record_is_reported(tmp_path: Path) -> None:
    """Некорректная запись издателя не игнорируется молча."""
    path = tmp_path / "trust.json"
    path.write_text(
        json.dumps({"version": TRUST_VERSION, "publishers": {"bad": {}}}),
        encoding="utf-8",
    )

    with pytest.raises(PluginTrustError):
        PublisherTrustStore(path).load()


def test_non_object_root_is_reported(tmp_path: Path) -> None:
    """Корень файла должен быть объектом."""
    path = tmp_path / "trust.json"
    path.write_text("[]", encoding="utf-8")

    with pytest.raises(PluginTrustError):
        PublisherTrustStore(path).load()


def test_saved_file_is_stable(tmp_path: Path) -> None:
    """Сохранение сортирует издателей по отпечатку."""
    first_key, first_fingerprint = make_publisher()
    second_key, second_fingerprint = make_publisher()
    store = PublisherTrustStore(tmp_path / "trust.json")
    store.trust(first_fingerprint, first_key, "Первый")
    store.trust(second_fingerprint, second_key, "Второй")

    data = json.loads(store.path.read_text(encoding="utf-8"))

    assert data["version"] == TRUST_VERSION
    assert list(data["publishers"]) == sorted([first_fingerprint, second_fingerprint])
