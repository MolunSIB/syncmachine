"""Тесты идентификации и криптографических примитивов (шаг 2)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.errors import IdentityError
from core.identity import (
    LOGIN_LENGTH,
    Identity,
    generate_identity,
    is_valid_login,
    load_identity,
    load_or_create,
    login_from_public_key,
    reset_identity,
    save_identity,
)
from core.security import canonical_json, generate_keypair, public_key_to_b64


def test_generated_login_matches_public_key() -> None:
    """Логин детерминированно выводится из публичного ключа."""
    identity = generate_identity()
    assert identity.login == login_from_public_key(identity.public_key)
    assert len(identity.login) == LOGIN_LENGTH
    int(identity.login, 16)


def test_login_is_stable_for_same_key() -> None:
    """Один и тот же ключ всегда даёт один и тот же логин."""
    _, public_key = generate_keypair()
    encoded = public_key_to_b64(public_key)
    assert login_from_public_key(encoded) == login_from_public_key(encoded)


def test_login_rejects_garbage_key() -> None:
    """Нечитаемый ключ даёт понятную ошибку, а не трейсбек."""
    with pytest.raises(IdentityError):
        login_from_public_key("это не ключ")


def test_login_format_helper() -> None:
    """Проверка формата логина согласована с генерацией."""
    identity = generate_identity()
    assert is_valid_login(identity.login)
    assert not is_valid_login("XYZ")
    assert not is_valid_login(identity.login.upper())


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    """Сохранённая идентичность читается без потерь."""
    identity = generate_identity()
    path = save_identity(identity, tmp_path / "identity.json")
    assert load_identity(path) == identity


def test_saved_file_contains_schema(tmp_path: Path) -> None:
    """В файле есть все поля схемы и нет ничего лишнего."""
    path = save_identity(generate_identity(), tmp_path / "identity.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"login", "public_key", "private_key", "created_at", "scheme"}
    assert data["scheme"] == "pubkey-sha256-v1"


def test_save_creates_parent_directories(tmp_path: Path) -> None:
    """Сохранение создаёт недостающие каталоги."""
    target = tmp_path / "nested" / "dir" / "identity.json"
    save_identity(generate_identity(), target)
    assert target.is_file()


def test_private_key_file_permissions(tmp_path: Path) -> None:
    """На POSIX приватный ключ доступен только владельцу."""
    if os.name != "posix":
        pytest.skip("Права 0600 проверяются только на POSIX")
    path = save_identity(generate_identity(), tmp_path / "identity.json")
    assert path.stat().st_mode & 0o777 == 0o600


def test_load_or_create_reuses_existing_identity(tmp_path: Path) -> None:
    """Повторный запуск не перегенерирует логин."""
    path = tmp_path / "identity.json"
    first = load_or_create(path)
    second = load_or_create(path)
    assert first == second


def test_load_or_create_uses_default_path(app_home: Path) -> None:
    """Без явного пути используется каталог приложения из окружения."""
    identity = load_or_create()
    assert (app_home / "identity.json").is_file()
    assert load_identity(app_home / "identity.json") == identity


def test_login_mismatch_rejected(tmp_path: Path) -> None:
    """Подменённый логин не проходит проверку."""
    data = generate_identity().to_dict()
    data["login"] = "0" * LOGIN_LENGTH
    path = tmp_path / "identity.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(IdentityError, match="не соответствует публичному ключу"):
        load_identity(path)


def test_private_key_mismatch_rejected(tmp_path: Path) -> None:
    """Чужой приватный ключ не принимается."""
    owner = generate_identity()
    stranger = generate_identity()
    data = owner.to_dict()
    data["private_key"] = stranger.private_key
    path = tmp_path / "identity.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(IdentityError, match="Приватный ключ"):
        load_identity(path)


def test_unknown_scheme_rejected() -> None:
    """Схема из будущего или прошлого не поддерживается."""
    data = generate_identity().to_dict()
    data["scheme"] = "mac-v0"
    with pytest.raises(IdentityError, match="Неизвестная схема"):
        Identity.from_dict(data)


def test_missing_fields_rejected() -> None:
    """Неполный файл отклоняется с перечнем полей."""
    with pytest.raises(IdentityError, match="нет обязательных полей"):
        Identity.from_dict({"login": "0" * LOGIN_LENGTH})


def test_corrupted_json_rejected(tmp_path: Path) -> None:
    """Битый JSON не роняет приложение."""
    path = tmp_path / "identity.json"
    path.write_text("{это не json", encoding="utf-8")
    with pytest.raises(IdentityError, match="JSON"):
        load_identity(path)


def test_missing_file_rejected(tmp_path: Path) -> None:
    """Отсутствующий файл даёт понятную ошибку."""
    with pytest.raises(IdentityError, match="не найден"):
        load_identity(tmp_path / "absent.json")


def test_reset_changes_login_and_keys(tmp_path: Path) -> None:
    """Сброс создаёт новую личность и сразу её сохраняет."""
    path = tmp_path / "identity.json"
    old = load_or_create(path)
    new = reset_identity(path)
    assert new.login != old.login
    assert new.public_key != old.public_key
    assert load_identity(path) == new


def test_repr_hides_private_key() -> None:
    """Приватный ключ не попадает в логи через repr."""
    identity = generate_identity()
    assert identity.private_key not in repr(identity)


def test_public_dict_has_no_private_key() -> None:
    """Публичная часть не содержит секрета."""
    identity = generate_identity()
    public = identity.public_dict()
    assert "private_key" not in public
    assert public["login"] == identity.login


def test_sign_and_verify() -> None:
    """Подпись проверяется, а изменение данных — нет."""
    identity = generate_identity()
    payload = canonical_json({"folder_id": "f1", "revision": 2})
    signature = identity.sign(payload)
    assert identity.verify(payload, signature)
    assert not identity.verify(payload + b" ", signature)


def test_foreign_signature_rejected() -> None:
    """Подпись другого узла не принимается."""
    first = generate_identity()
    second = generate_identity()
    payload = b"metadata"
    assert not second.verify(payload, first.sign(payload))
