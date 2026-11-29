"""Идентификация узла.

Логин выводится из публичного ключа Ed25519:
``login = SHA-256(public_key)[:16]``. Любой пир может проверить, что логин
принадлежит предъявленному ключу, поэтому подмена личности невозможна.
MAC-адрес не используется: он не нужен для вывода логина и является
лишней утечкой сведений о железе.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from core import paths
from core.errors import IdentityError
from core.i18n import tr
from core.jsonio import read_json, write_json_atomic
from core.security import (
    generate_keypair,
    private_key_from_b64,
    private_key_to_b64,
    public_key_fingerprint,
    public_key_from_b64,
    public_key_to_b64,
    sign_bytes,
    verify_bytes,
)

logger = logging.getLogger(__name__)

LOGIN_SCHEME = "pubkey-sha256-v1"
LOGIN_LENGTH = 16
_LOGIN_PATTERN = re.compile(r"^[0-9a-f]{16}$")
_REQUIRED_FIELDS = ("login", "public_key", "private_key", "created_at", "scheme")


@dataclass(frozen=True)
class Identity:
    """Долговременная идентичность узла."""

    login: str
    public_key: str
    private_key: str = field(repr=False)
    created_at: str
    scheme: str = LOGIN_SCHEME

    def sign(self, payload: bytes) -> str:
        """Подписывает данные приватным ключом узла."""
        return sign_bytes(payload, private_key_from_b64(self.private_key))

    def verify(self, payload: bytes, signature: str) -> bool:
        """Проверяет подпись, сделанную этим узлом."""
        return verify_bytes(payload, signature, public_key_from_b64(self.public_key))

    def public_dict(self) -> dict[str, str]:
        """Публичная часть идентичности для обмена с пирами."""
        return {
            "login": self.login,
            "public_key": self.public_key,
            "created_at": self.created_at,
            "scheme": self.scheme,
        }

    def to_dict(self) -> dict[str, str]:
        """Полное представление для identity.json."""
        return {**self.public_dict(), "private_key": self.private_key}

    def validate(self) -> None:
        """Проверяет схему, формат логина и соответствие ключей."""
        if self.scheme != LOGIN_SCHEME:
            raise IdentityError(
                tr("error.identity.scheme_unknown", scheme=self.scheme, supported=LOGIN_SCHEME)
            )
        if not _LOGIN_PATTERN.fullmatch(self.login):
            raise IdentityError(tr("error.identity.login_invalid"))

        public_key = public_key_from_b64(self.public_key)
        expected_login = public_key_fingerprint(public_key, LOGIN_LENGTH)
        if expected_login != self.login:
            raise IdentityError(tr("error.identity.login_mismatch"))

        private_key = private_key_from_b64(self.private_key)
        if public_key_to_b64(private_key.public_key()) != self.public_key:
            raise IdentityError(tr("error.identity.private_key_mismatch"))

    @classmethod
    def from_dict(cls, data: object) -> Identity:
        """Собирает идентичность из словаря и сразу её проверяет."""
        if not isinstance(data, dict):
            raise IdentityError(tr("error.identity.not_object"))

        missing = [
            name
            for name in _REQUIRED_FIELDS
            if not isinstance(data.get(name), str) or not data.get(name)
        ]
        if missing:
            raise IdentityError(tr("error.identity.missing_fields", fields=", ".join(missing)))

        identity = cls(
            login=data["login"],
            public_key=data["public_key"],
            private_key=data["private_key"],
            created_at=data["created_at"],
            scheme=data["scheme"],
        )
        identity.validate()
        return identity


def generate_identity() -> Identity:
    """Создаёт новую идентичность со случайной парой ключей Ed25519."""
    private_key, public_key = generate_keypair()
    return Identity(
        login=public_key_fingerprint(public_key, LOGIN_LENGTH),
        public_key=public_key_to_b64(public_key),
        private_key=private_key_to_b64(private_key),
        created_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
        scheme=LOGIN_SCHEME,
    )


def login_from_public_key(public_key_b64: str) -> str:
    """Вычисляет логин по публичному ключу в base64url."""
    return public_key_fingerprint(public_key_from_b64(public_key_b64), LOGIN_LENGTH)


def is_valid_login(login: str) -> bool:
    """Проверяет формат логина: 16 строчных шестнадцатеричных символов."""
    return _LOGIN_PATTERN.fullmatch(login) is not None


def load_identity(path: Path | None = None) -> Identity:
    """Читает и проверяет identity.json."""
    target = path or paths.identity_path()
    try:
        data = read_json(target)
    except FileNotFoundError as exc:
        raise IdentityError(tr("error.identity.not_found", path=target)) from exc
    except OSError as exc:
        raise IdentityError(tr("error.identity.read_failed", path=target, error=exc)) from exc
    except json.JSONDecodeError as exc:
        raise IdentityError(tr("error.identity.json_invalid")) from exc
    return Identity.from_dict(data)


def save_identity(identity: Identity, path: Path | None = None) -> Path:
    """Атомарно сохраняет identity.json и возвращает путь к файлу."""
    identity.validate()
    target = path or paths.identity_path()
    try:
        return write_json_atomic(target, identity.to_dict(), private=True)
    except OSError as exc:
        raise IdentityError(tr("error.identity.save_failed", path=target, error=exc)) from exc


def load_or_create(path: Path | None = None) -> Identity:
    """Загружает идентичность или создаёт новую при первом запуске."""
    target = path or paths.identity_path()
    if target.exists():
        return load_identity(target)

    identity = generate_identity()
    save_identity(identity, target)
    logger.info(tr("log.identity.created", login=identity.login))
    return identity


def reset_identity(path: Path | None = None) -> Identity:
    """Заменяет идентичность новой.

    Старый ключ безвозвратно теряется; пиры увидят новый логин и новый ключ.
    """
    identity = generate_identity()
    save_identity(identity, path)
    logger.warning(tr("log.identity.reset", login=identity.login))
    return identity
