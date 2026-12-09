"""Хранилище известных пиров и правила доверия.

Пир идентифицируется логином — отпечатком публичного ключа. Поэтому подмена
логина обнаруживается до запроса доверия, а переустановка компьютера
выглядит как новый узел с новым логином.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from core import paths
from core.errors import IdentityError, TrustError
from core.i18n import tr
from core.identity import login_from_public_key
from core.jsonio import read_json, write_json_atomic
from core.logging_setup import log_audit

logger = logging.getLogger(__name__)

STORE_VERSION = 1
NICKNAME_MAX_LENGTH = 64


class PeerStatus(StrEnum):
    """Состояние пира в хранилище."""

    PENDING = "pending"
    TRUSTED = "trusted"
    REJECTED = "rejected"


class PeerCheck(StrEnum):
    """Результат проверки предъявленных данных пира."""

    NEW = "new"
    PENDING = "pending"
    TRUSTED = "trusted"
    REJECTED = "rejected"
    KEY_MISMATCH = "key_mismatch"


@dataclass(frozen=True)
class Peer:
    """Известный пир."""

    login: str
    public_key: str
    hostname: str
    added_at: str
    status: PeerStatus = PeerStatus.PENDING
    trusted: bool = False
    last_seen: str | None = None
    syncthing_device_id: str | None = None
    trusted_at: str | None = None
    nickname: str | None = None

    @property
    def display_name(self) -> str:
        """Понятное имя пира: никнейм, иначе имя компьютера."""
        return (self.nickname or "").strip() or self.hostname

    def validate(self) -> None:
        """Проверяет целостность записи и инвариант доверия."""
        if self.status is PeerStatus.TRUSTED and not self.trusted:
            raise TrustError(tr("error.peer.trust_mismatch", login=self.login))
        if self.status is not PeerStatus.TRUSTED and self.trusted:
            raise TrustError(
                tr("error.peer.trust_status_mismatch", login=self.login, status=self.status)
            )
        if not _login_matches_key(self.login, self.public_key):
            raise TrustError(tr("error.peer.login_key_mismatch", login=self.login))
        if not self.hostname.strip():
            raise TrustError(tr("error.peer.hostname_empty", login=self.login))
        if self.nickname is not None:
            if not isinstance(self.nickname, str):
                raise TrustError(tr("error.peer.nickname_invalid", login=self.login))
            if len(self.nickname.strip()) > NICKNAME_MAX_LENGTH:
                raise TrustError(
                    tr(
                        "error.peer.nickname_too_long",
                        login=self.login,
                        limit=NICKNAME_MAX_LENGTH,
                    )
                )

    def to_dict(self) -> dict[str, object]:
        """Представление для peer_store.json."""
        return {
            "login": self.login,
            "public_key": self.public_key,
            "hostname": self.hostname,
            "added_at": self.added_at,
            "status": self.status.value,
            "trusted": self.trusted,
            "last_seen": self.last_seen,
            "syncthing_device_id": self.syncthing_device_id,
            "trusted_at": self.trusted_at,
            "nickname": self.nickname,
        }

    @classmethod
    def from_dict(cls, data: object) -> Peer:
        """Собирает запись пира и сразу проверяет её."""
        if not isinstance(data, Mapping):
            raise TrustError(tr("error.peer.record_not_object"))

        raw_status = data.get("status", PeerStatus.PENDING.value)
        if not isinstance(raw_status, str):
            raise TrustError(tr("error.peer.status_not_string"))
        try:
            status = PeerStatus(raw_status)
        except ValueError as exc:
            raise TrustError(tr("error.peer.status_unknown", status=raw_status)) from exc

        trusted = data.get("trusted", False)
        if not isinstance(trusted, bool):
            raise TrustError(tr("error.peer.trusted_not_bool"))

        peer = cls(
            login=_require_str(data, "login"),
            public_key=_require_str(data, "public_key"),
            hostname=_require_str(data, "hostname"),
            added_at=_require_str(data, "added_at"),
            status=status,
            trusted=trusted,
            last_seen=_optional_str(data, "last_seen"),
            syncthing_device_id=_optional_str(data, "syncthing_device_id"),
            trusted_at=_optional_str(data, "trusted_at"),
            nickname=_optional_str(data, "nickname"),
        )
        peer.validate()
        return peer


class PeerStore:
    """Файловое хранилище пиров с ленивой загрузкой."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or paths.peer_store_path()
        self._peers: dict[str, Peer] = {}
        self._loaded = False

    @property
    def path(self) -> Path:
        """Путь к файлу хранилища."""
        return self._path

    def load(self) -> None:
        """Читает peer_store.json; отсутствие файла — пустое хранилище."""
        if not self._path.exists():
            self._peers = {}
            self._loaded = True
            return

        try:
            data = read_json(self._path)
        except OSError as exc:
            raise TrustError(tr("error.peer.read_failed", path=self._path, error=exc)) from exc
        except json.JSONDecodeError as exc:
            raise TrustError(tr("error.peer.json_invalid")) from exc

        if not isinstance(data, Mapping):
            raise TrustError(tr("error.peer.store_not_object"))
        if data.get("version") != STORE_VERSION:
            raise TrustError(tr("error.peer.version_unsupported", version=data.get("version")))
        raw_peers = data.get("peers")
        if not isinstance(raw_peers, Mapping):
            raise TrustError(tr("error.peer.peers_missing"))

        peers: dict[str, Peer] = {}
        device_owners: dict[str, str] = {}
        for login, raw_peer in raw_peers.items():
            peer = Peer.from_dict(raw_peer)
            if peer.login != login:
                raise TrustError(tr("error.peer.foreign_login", login=login, peer_login=peer.login))
            if peer.syncthing_device_id:
                device = _device_key(peer.syncthing_device_id)
                if device in device_owners:
                    raise TrustError(
                        tr("error.peer.device_duplicate", device_id=peer.syncthing_device_id)
                    )
                device_owners[device] = login
            peers[login] = peer

        self._peers = peers
        self._loaded = True

    def save(self) -> None:
        """Сохраняет хранилище атомарно."""
        self._ensure_loaded()
        payload = {
            "version": STORE_VERSION,
            "peers": {login: peer.to_dict() for login, peer in self._peers.items()},
        }
        try:
            write_json_atomic(self._path, payload)
        except OSError as exc:
            raise TrustError(tr("error.peer.save_failed", path=self._path, error=exc)) from exc

    def peers(self) -> list[Peer]:
        """Все известные пиры в порядке добавления."""
        self._ensure_loaded()
        return sorted(self._peers.values(), key=lambda peer: (peer.added_at, peer.login))

    def get(self, login: str) -> Peer | None:
        """Пир по логину."""
        self._ensure_loaded()
        return self._peers.get(login)

    def get_by_device_id(self, device_id: str) -> Peer | None:
        """Пир по Syncthing device ID."""
        self._ensure_loaded()
        target = _device_key(device_id)
        for peer in self._peers.values():
            if peer.syncthing_device_id and _device_key(peer.syncthing_device_id) == target:
                return peer
        return None

    def inspect(self, login: str, public_key: str) -> PeerCheck:
        """Проверяет, что делать с предъявленным пиром, без изменения хранилища."""
        self._ensure_loaded()
        if not _login_matches_key(login, public_key):
            return PeerCheck.KEY_MISMATCH
        peer = self._peers.get(login)
        if peer is None:
            return PeerCheck.NEW
        if peer.public_key != public_key:
            return PeerCheck.KEY_MISMATCH
        return PeerCheck(peer.status.value)

    def register(
        self,
        login: str,
        public_key: str,
        hostname: str,
        syncthing_device_id: str | None = None,
    ) -> Peer:
        """Добавляет или обновляет пира, сохраняя уже принятое решение."""
        self._ensure_loaded()
        if not _login_matches_key(login, public_key):
            log_audit("peer_key_mismatch", login=login, hostname=hostname)
            raise TrustError(tr("error.peer.key_mismatch_rejected", login=login))
        if syncthing_device_id:
            owner = self.get_by_device_id(syncthing_device_id)
            if owner is not None and owner.login != login:
                raise TrustError(
                    tr(
                        "error.peer.device_already_bound",
                        device_id=syncthing_device_id,
                        login=owner.login,
                    )
                )

        now = _utc_now()
        existing = self._peers.get(login)
        if existing is None:
            peer = Peer(
                login=login,
                public_key=public_key,
                hostname=hostname,
                added_at=now,
                last_seen=now,
                syncthing_device_id=syncthing_device_id,
            )
        else:
            if existing.public_key != public_key:
                raise TrustError(tr("error.peer.known_with_other_key", login=login))
            peer = replace(
                existing,
                hostname=hostname,
                last_seen=now,
                syncthing_device_id=syncthing_device_id or existing.syncthing_device_id,
            )

        peer.validate()
        self._peers[login] = peer
        self.save()
        logger.info(tr("log.peer.registered", login=login, hostname=hostname, status=peer.status))
        return peer

    def trust(self, login: str) -> Peer:
        """Разрешает синхронизацию с пиром."""
        return self._set_status(login, PeerStatus.TRUSTED)

    def reject(self, login: str) -> Peer:
        """Отклоняет пира; повторный запрос снова потребует решения."""
        return self._set_status(login, PeerStatus.REJECTED)

    def revoke(self, login: str) -> Peer:
        """Отзывает доверие, возвращая пира в ожидание решения."""
        return self._set_status(login, PeerStatus.PENDING)

    def remove(self, login: str) -> None:
        """Удаляет пира из хранилища."""
        self._ensure_loaded()
        peer = self._peers.pop(login, None)
        if peer is None:
            return
        self.save()
        log_audit("peer_removed", login=login, hostname=peer.hostname)
        logger.info(tr("log.peer.removed", login=login))

    def touch(
        self,
        login: str,
        hostname: str | None = None,
        last_seen: str | None = None,
    ) -> Peer:
        """Обновляет имя компьютера и время последней связи."""
        self._ensure_loaded()
        peer = self._require(login)
        updated = replace(
            peer,
            hostname=hostname or peer.hostname,
            last_seen=last_seen or _utc_now(),
        )
        updated.validate()
        self._peers[login] = updated
        self.save()
        return updated

    def set_device_id(self, login: str, device_id: str) -> Peer:
        """Привязывает Syncthing device ID к пиру."""
        self._ensure_loaded()
        peer = self._require(login)
        owner = self.get_by_device_id(device_id)
        if owner is not None and owner.login != login:
            raise TrustError(
                tr("error.peer.device_already_bound", device_id=device_id, login=owner.login)
            )
        updated = replace(peer, syncthing_device_id=device_id)
        self._peers[login] = updated
        self.save()
        return updated

    def set_nickname(self, login: str, nickname: str | None) -> Peer:
        """Задаёт понятное имя пира; пустая строка сбрасывает никнейм."""
        self._ensure_loaded()
        peer = self._require(login)
        cleaned = nickname.strip() if isinstance(nickname, str) else ""
        updated = replace(peer, nickname=cleaned or None)
        updated.validate()
        self._peers[login] = updated
        self.save()
        logger.info(tr("log.peer.nickname_changed", login=login))
        return updated

    def _set_status(self, login: str, status: PeerStatus) -> Peer:
        self._ensure_loaded()
        peer = self._require(login)
        updated = replace(
            peer,
            status=status,
            trusted=status is PeerStatus.TRUSTED,
            trusted_at=_utc_now() if status is PeerStatus.TRUSTED else peer.trusted_at,
        )
        updated.validate()
        self._peers[login] = updated
        self.save()
        log_audit(
            "peer_trust_changed",
            login=login,
            hostname=peer.hostname,
            status=status.value,
        )
        logger.info(tr("log.peer.status_changed", login=login, status=status))
        return updated

    def _require(self, login: str) -> Peer:
        peer = self._peers.get(login)
        if peer is None:
            raise TrustError(tr("error.peer.not_found", login=login))
        return peer

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()


def _login_matches_key(login: str, public_key: str) -> bool:
    try:
        return login_from_public_key(public_key) == login
    except IdentityError:
        return False


def _device_key(device_id: str) -> str:
    return device_id.strip().upper()


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _require_str(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise TrustError(tr("error.peer.field_missing", key=key))
    return value


def _optional_str(data: Mapping[str, object], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TrustError(tr("error.peer.field_str_or_null", key=key))
    return value
