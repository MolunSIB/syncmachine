"""Доверие издателям плагинов по модели TOFU.

Издатель определяется отпечатком публичного ключа Ed25519. При первой
установке подписанного пакета пользователь явно доверяет отпечатку, и он
сохраняется в ``plugin_trust.json``. Последующие пакеты с тем же ключом
устанавливаются без вопросов; новый ключ снова требует подтверждения.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from core import paths
from core.errors import IdentityError, PluginTrustError
from core.i18n import tr
from core.jsonio import read_json, write_json_atomic
from core.security import public_key_from_b64

TRUST_VERSION = 1

_FINGERPRINT_PATTERN = re.compile(r"^[0-9a-f]{16,64}$")


@dataclass(frozen=True)
class PublisherTrust:
    """Доверенный издатель плагинов."""

    fingerprint: str
    public_key: str
    name: str
    trusted_at: str

    def to_dict(self) -> dict[str, str]:
        return {
            "public_key": self.public_key,
            "name": self.name,
            "trusted_at": self.trusted_at,
        }


class PublisherTrustStore:
    """Файл доверия издателей с отложенной загрузкой."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = Path(path) if path is not None else paths.plugin_trust_path()
        self._publishers: dict[str, PublisherTrust] = {}
        self._loaded = False

    @property
    def path(self) -> Path:
        """Путь к файлу доверия."""
        return self._path

    def load(self) -> None:
        """Читает файл доверия и проверяет его структуру."""
        self._publishers = {}
        self._loaded = True
        if not self._path.exists():
            return

        try:
            data = read_json(self._path)
        except OSError as exc:
            raise PluginTrustError(
                tr("error.plugin_trust.file_invalid", path=self._path, error=exc)
            ) from exc
        except ValueError as exc:
            raise PluginTrustError(
                tr("error.plugin_trust.file_invalid", path=self._path, error=exc)
            ) from exc

        if not isinstance(data, Mapping):
            raise PluginTrustError(tr("error.plugin_trust.file_invalid", path=self._path, error=""))
        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise PluginTrustError(tr("error.plugin_trust.file_invalid", path=self._path, error=""))
        if version != TRUST_VERSION:
            raise PluginTrustError(tr("error.plugin_trust.version_unsupported", version=version))

        raw_publishers = data.get("publishers", {})
        if not isinstance(raw_publishers, Mapping):
            raise PluginTrustError(tr("error.plugin_trust.file_invalid", path=self._path, error=""))

        for fingerprint, record in raw_publishers.items():
            if not isinstance(fingerprint, str) or not _FINGERPRINT_PATTERN.fullmatch(fingerprint):
                raise PluginTrustError(
                    tr("error.plugin_trust.record_invalid", fingerprint=fingerprint)
                )
            if not isinstance(record, Mapping):
                raise PluginTrustError(
                    tr("error.plugin_trust.record_invalid", fingerprint=fingerprint)
                )
            public_key = record.get("public_key")
            name = record.get("name", "")
            trusted_at = record.get("trusted_at", "")
            if not isinstance(public_key, str) or not public_key:
                raise PluginTrustError(
                    tr("error.plugin_trust.record_invalid", fingerprint=fingerprint)
                )
            if not isinstance(name, str) or not isinstance(trusted_at, str):
                raise PluginTrustError(
                    tr("error.plugin_trust.record_invalid", fingerprint=fingerprint)
                )
            try:
                public_key_from_b64(public_key)
            except IdentityError as exc:
                raise PluginTrustError(
                    tr("error.plugin_trust.public_key_invalid", fingerprint=fingerprint)
                ) from exc
            self._publishers[fingerprint] = PublisherTrust(
                fingerprint=fingerprint,
                public_key=public_key,
                name=name,
                trusted_at=trusted_at,
            )

    def save(self) -> Path:
        """Атомарно сохраняет файл доверия."""
        self._ensure_loaded()
        payload = {
            "version": TRUST_VERSION,
            "publishers": {
                fingerprint: publisher.to_dict()
                for fingerprint, publisher in sorted(self._publishers.items())
            },
        }
        try:
            return write_json_atomic(self._path, payload, private=True)
        except OSError as exc:
            raise PluginTrustError(tr("error.plugin_trust.save_failed", error=exc)) from exc

    def get(self, fingerprint: str) -> PublisherTrust | None:
        """Издатель по отпечатку ключа."""
        self._ensure_loaded()
        return self._publishers.get(fingerprint)

    def is_trusted(self, fingerprint: str) -> bool:
        """Доверяет ли пользователь этому отпечатку."""
        return self.get(fingerprint) is not None

    def trust(self, fingerprint: str, public_key: str, name: str = "") -> PublisherTrust:
        """Добавляет издателя и сразу сохраняет решение пользователя."""
        self._ensure_loaded()
        if not _FINGERPRINT_PATTERN.fullmatch(fingerprint):
            raise PluginTrustError(
                tr("error.plugin_trust.fingerprint_invalid", fingerprint=fingerprint)
            )
        try:
            public_key_from_b64(public_key)
        except IdentityError as exc:
            raise PluginTrustError(
                tr("error.plugin_trust.public_key_invalid", fingerprint=fingerprint)
            ) from exc

        existing = self._publishers.get(fingerprint)
        if existing is not None:
            if existing.public_key != public_key:
                raise PluginTrustError(
                    tr("error.plugin_trust.record_invalid", fingerprint=fingerprint)
                )
            return existing

        publisher = PublisherTrust(
            fingerprint=fingerprint,
            public_key=public_key,
            name=name.strip(),
            trusted_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        self._publishers[fingerprint] = publisher
        self.save()
        return publisher

    def remove(self, fingerprint: str) -> bool:
        """Отзывает доверие; возвращает True, если запись была."""
        self._ensure_loaded()
        if self._publishers.pop(fingerprint, None) is None:
            return False
        self.save()
        return True

    def publishers(self) -> tuple[PublisherTrust, ...]:
        """Все доверенные издатели в порядке отпечатков."""
        self._ensure_loaded()
        return tuple(self._publishers[key] for key in sorted(self._publishers))

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()


__all__ = ["PublisherTrust", "PublisherTrustStore", "TRUST_VERSION"]
