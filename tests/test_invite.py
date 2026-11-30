"""Тесты кода приглашения (шаг 11)."""

from __future__ import annotations

import base64
import json

import pytest

from core.errors import InviteError
from core.identity import generate_identity
from core.invite import INVITE_PREFIX, Invite, decode_invite, encode_invite
from core.sync_engine import normalize_device_id

DEVICE_ID = "A" * 56


def make_invite(
    *,
    device_id: str = DEVICE_ID,
    login: str | None = None,
    public_key: str | None = None,
    hostname: str = "PC-1",
) -> Invite:
    """Приглашение с корректными значениями по умолчанию."""
    identity = generate_identity()
    return Invite(
        device_id=device_id,
        login=login if login is not None else identity.login,
        public_key=public_key if public_key is not None else identity.public_key,
        hostname=hostname,
    )


def encode_payload(payload: object) -> str:
    """Кодирует произвольный JSON так же, как код приглашения."""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{INVITE_PREFIX}{token}"


def test_roundtrip() -> None:
    """Код кодируется и разбирается без потерь."""
    invite = make_invite(hostname="Компьютер-1")

    decoded = decode_invite(encode_invite(invite))

    assert decoded.login == invite.login
    assert decoded.public_key == invite.public_key
    assert decoded.hostname == "Компьютер-1"
    assert decoded.device_id == normalize_device_id(DEVICE_ID)


def test_surrounding_whitespace_is_ignored() -> None:
    """Код можно вставить с переносами по краям."""
    code = encode_invite(make_invite())

    assert decode_invite(f"\n  {code}  \n").login


def test_empty_code() -> None:
    """Пустой код отвергается."""
    with pytest.raises(InviteError):
        decode_invite("   ")
    with pytest.raises(InviteError):
        decode_invite(INVITE_PREFIX)


def test_wrong_prefix() -> None:
    """Код без ожидаемого префикса отвергается."""
    with pytest.raises(InviteError):
        decode_invite("SM2.abcdef")


def test_broken_base64() -> None:
    """Невалидный base64url отвергается."""
    with pytest.raises(InviteError):
        decode_invite(f"{INVITE_PREFIX}!!!not-base64!!!")


def test_broken_json() -> None:
    """Содержимое кода должно быть корректным JSON."""
    token = base64.urlsafe_b64encode(b"not json").decode("ascii").rstrip("=")

    with pytest.raises(InviteError):
        decode_invite(f"{INVITE_PREFIX}{token}")


def test_payload_must_be_object() -> None:
    """Корень кода обязан быть объектом."""
    with pytest.raises(InviteError):
        decode_invite(encode_payload([]))


def test_missing_field() -> None:
    """Все обязательные поля должны присутствовать."""
    invite = make_invite()
    payload = invite.to_dict()
    del payload["hostname"]

    with pytest.raises(InviteError):
        decode_invite(encode_payload(payload))


def test_login_must_match_key() -> None:
    """Логин обязан соответствовать публичному ключу."""
    other = generate_identity()
    invite = make_invite(login=other.login)

    with pytest.raises(InviteError):
        decode_invite(encode_payload(invite.to_dict()))


def test_invalid_login() -> None:
    """Некорректный формат логина отвергается."""
    invite = make_invite(login="not-a-login")

    with pytest.raises(InviteError):
        encode_invite(invite)


def test_invalid_device_id() -> None:
    """Некорректный device ID отвергается."""
    with pytest.raises(InviteError):
        encode_invite(make_invite(device_id="bad"))


def test_empty_hostname() -> None:
    """Пустое имя компьютера отвергается."""
    with pytest.raises(InviteError):
        encode_invite(make_invite(hostname="   "))


def test_encode_normalizes_device_id() -> None:
    """Компактный device ID приводится к формату Syncthing."""
    decoded = decode_invite(encode_invite(make_invite(device_id=DEVICE_ID.lower())))

    assert decoded.device_id.count("-") == 7
