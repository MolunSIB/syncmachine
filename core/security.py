"""Криптографические примитивы: Ed25519 и канонический JSON.

Ключи хранятся в base64url без шифрования — приватный ключ защищён только
правами файла. Это соответствует требованию ТЗ: ключ не покидает identity.json.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from core.errors import IdentityError
from core.i18n import tr


def canonical_json(data: Any) -> bytes:
    """Возвращает стабильное JSON-представление, пригодное для подписи."""
    return json.dumps(
        data,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def generate_keypair() -> tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    """Генерирует новую пару ключей Ed25519."""
    private_key = Ed25519PrivateKey.generate()
    return private_key, private_key.public_key()


def private_key_to_b64(private_key: Ed25519PrivateKey) -> str:
    """Сериализует приватный ключ в base64url."""
    raw = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    return base64.urlsafe_b64encode(raw).decode("ascii")


def public_key_to_b64(public_key: Ed25519PublicKey) -> str:
    """Сериализует публичный ключ в base64url."""
    raw = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.urlsafe_b64encode(raw).decode("ascii")


def private_key_from_b64(value: str) -> Ed25519PrivateKey:
    """Читает приватный ключ из base64url."""
    raw = _decode_b64(value, "private_key")
    try:
        return Ed25519PrivateKey.from_private_bytes(raw)
    except ValueError as exc:
        raise IdentityError(tr("error.security.private_key_corrupt")) from exc


def public_key_from_b64(value: str) -> Ed25519PublicKey:
    """Читает публичный ключ из base64url."""
    raw = _decode_b64(value, "public_key")
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except ValueError as exc:
        raise IdentityError(tr("error.security.public_key_corrupt")) from exc


def sign_bytes(payload: bytes, private_key: Ed25519PrivateKey) -> str:
    """Подписывает данные и возвращает подпись в base64url."""
    return base64.urlsafe_b64encode(private_key.sign(payload)).decode("ascii")


def verify_bytes(payload: bytes, signature: str, public_key: Ed25519PublicKey) -> bool:
    """Проверяет подпись; любая ошибка формата считается неверной подписью."""
    try:
        raw_signature = base64.urlsafe_b64decode(signature.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    try:
        public_key.verify(raw_signature, payload)
    except InvalidSignature:
        return False
    return True


def public_key_fingerprint(public_key: Ed25519PublicKey, length: int = 16) -> str:
    """Возвращает первые ``length`` hex-символов SHA-256 от сырого ключа."""
    raw = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return hashlib.sha256(raw).hexdigest()[:length]


def _decode_b64(value: str, field_name: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(value.encode("ascii"))
    except ValueError as exc:
        raise IdentityError(tr("error.security.field_invalid", key=field_name)) from exc
