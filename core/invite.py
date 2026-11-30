"""Код приглашения для сопряжения пиров.

Код — это компактный JSON в base64url с префиксом ``SM1.``. В нём лежат
device ID, логин, публичный ключ и имя компьютера. Логин проверяется по
ключу при разборе, поэтому подменить личность в коде нельзя.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from dataclasses import dataclass

from core.errors import IdentityError, InviteError, SyncEngineError
from core.i18n import tr
from core.identity import is_valid_login, login_from_public_key
from core.sync_engine import normalize_device_id

INVITE_PREFIX = "SM1."


@dataclass(frozen=True)
class Invite:
    """Данные приглашения, которые передаются другому компьютеру."""

    device_id: str
    login: str
    public_key: str
    hostname: str

    def to_dict(self) -> dict[str, str]:
        """Представление для JSON внутри кода."""
        return {
            "device_id": self.device_id,
            "login": self.login,
            "public_key": self.public_key,
            "hostname": self.hostname,
        }

    def validate(self) -> None:
        """Проверяет device ID, логин, ключ и имя компьютера."""
        try:
            normalize_device_id(self.device_id)
        except SyncEngineError as exc:
            raise InviteError(tr("error.invite.device_invalid", error=exc)) from exc
        if not is_valid_login(self.login):
            raise InviteError(tr("error.invite.login_invalid", login=self.login))
        try:
            expected = login_from_public_key(self.public_key)
        except IdentityError as exc:
            raise InviteError(tr("error.invite.key_invalid", error=exc)) from exc
        if expected != self.login:
            raise InviteError(tr("error.invite.key_mismatch"))
        if not isinstance(self.hostname, str) or not self.hostname.strip():
            raise InviteError(tr("error.invite.hostname_empty"))

    @classmethod
    def from_dict(cls, data: object) -> Invite:
        """Читает приглашение из словаря и проверяет его."""
        if not isinstance(data, Mapping):
            raise InviteError(tr("error.invite.not_object"))
        invite = cls(
            device_id=_require_str(data, "device_id"),
            login=_require_str(data, "login"),
            public_key=_require_str(data, "public_key"),
            hostname=_require_str(data, "hostname"),
        )
        invite.validate()
        return invite


def encode_invite(invite: Invite) -> str:
    """Собирает код приглашения с префиксом ``SM1.``."""
    invite.validate()
    payload = {
        **invite.to_dict(),
        "device_id": normalize_device_id(invite.device_id),
        "hostname": invite.hostname.strip(),
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{INVITE_PREFIX}{token}"


def decode_invite(code: str) -> Invite:
    """Разбирает код приглашения и проверяет логин по публичному ключу."""
    text = code.strip()
    if not text:
        raise InviteError(tr("error.invite.empty"))
    if not text.startswith(INVITE_PREFIX):
        raise InviteError(tr("error.invite.prefix", prefix=INVITE_PREFIX))
    token = text[len(INVITE_PREFIX) :]
    if not token:
        raise InviteError(tr("error.invite.empty"))

    padded = token + "=" * (-len(token) % 4)
    try:
        raw = base64.b64decode(padded.encode("ascii"), altchars=b"-_", validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise InviteError(tr("error.invite.base64")) from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InviteError(tr("error.invite.json")) from exc
    return Invite.from_dict(data)


def _require_str(data: Mapping[object, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InviteError(tr("error.invite.field_missing", key=key))
    return value
