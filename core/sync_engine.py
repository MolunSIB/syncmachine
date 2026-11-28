"""Клиент Syncthing REST API.

Приложение не передаёт файлы само: оно только создаёт папки и устройства
в Syncthing и читает их состояние. Ошибки переводятся в русские сообщения,
пригодные для показа в UI.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import quote

import requests

from core.config import SyncthingConfig
from core.errors import SyncEngineError

logger = logging.getLogger(__name__)

_DEVICE_ID_PATTERN = re.compile(r"[A-Z2-7]{56}")
_ACTIVE_STATES = frozenset(
    {"syncing", "scanning", "sync-preparing", "sync-waiting", "scan-waiting", "cleaning"}
)


class FolderType(StrEnum):
    """Тип папки в Syncthing."""

    SEND_RECEIVE = "sendreceive"
    SEND_ONLY = "sendonly"
    RECEIVE_ONLY = "receiveonly"


class SyncState(StrEnum):
    """Состояние папки в терминах приложения."""

    UP_TO_DATE = "up_to_date"
    SYNCING = "syncing"
    OUT_OF_SYNC = "out_of_sync"
    ERROR = "error"


@dataclass(frozen=True)
class SyncthingFolder:
    """Папка в конфигурации Syncthing."""

    id: str
    label: str
    path: str
    type: FolderType
    devices: tuple[str, ...]
    paused: bool = False

    def validate(self) -> None:
        """Проверяет идентификатор, путь и список устройств."""
        _validate_folder_id(self.id)
        if not self.path:
            raise SyncEngineError(f"У папки {self.id} пустой путь.")
        if not self.devices:
            raise SyncEngineError(f"У папки {self.id} нет ни одного устройства.")
        for device_id in self.devices:
            normalize_device_id(device_id)

    def to_payload(self) -> dict[str, Any]:
        """Тело запроса для Syncthing."""
        return {
            "id": self.id,
            "label": self.label,
            "path": self.path,
            "type": self.type.value,
            "devices": [{"deviceID": device_id} for device_id in self.devices],
            "paused": self.paused,
        }

    @classmethod
    def from_dict(cls, data: object) -> SyncthingFolder:
        if not isinstance(data, Mapping):
            raise SyncEngineError("Syncthing вернул некорректное описание папки.")

        folder_id = _require_str(data, "id", "папки")
        path = _require_str(data, "path", "папки")
        label = data.get("label", "")
        if not isinstance(label, str):
            raise SyncEngineError(f"У папки {folder_id} некорректное имя.")

        raw_type = data.get("type", FolderType.SEND_RECEIVE.value)
        try:
            folder_type = FolderType(raw_type)
        except (TypeError, ValueError) as exc:
            raise SyncEngineError(f"У папки {folder_id} неизвестный тип: {raw_type!r}.") from exc

        raw_devices = data.get("devices", [])
        if not isinstance(raw_devices, list):
            raise SyncEngineError(f"У папки {folder_id} некорректный список устройств.")
        devices: list[str] = []
        for item in raw_devices:
            if not isinstance(item, Mapping):
                raise SyncEngineError(f"У папки {folder_id} повреждена запись устройства.")
            device_id = item.get("deviceID")
            if not isinstance(device_id, str):
                raise SyncEngineError(f"У папки {folder_id} устройство без deviceID.")
            devices.append(device_id)

        folder = cls(
            id=folder_id,
            label=label,
            path=path,
            type=folder_type,
            devices=tuple(devices),
            paused=bool(data.get("paused", False)),
        )
        folder.validate()
        return folder


@dataclass(frozen=True)
class SyncthingDevice:
    """Устройство в конфигурации Syncthing."""

    device_id: str
    name: str

    @classmethod
    def from_dict(cls, data: object) -> SyncthingDevice:
        if not isinstance(data, Mapping):
            raise SyncEngineError("Syncthing вернул некорректное описание устройства.")
        device_id = _require_str(data, "deviceID", "устройства")
        name = data.get("name", "")
        if not isinstance(name, str):
            raise SyncEngineError(f"У устройства {device_id} некорректное имя.")
        return cls(device_id=normalize_device_id(device_id), name=name)


@dataclass(frozen=True)
class FolderStatus:
    """Состояние синхронизации папки."""

    folder_id: str
    state: str
    need_bytes: int
    global_bytes: int
    errors: int = 0
    error_message: str | None = None

    def app_state(self) -> SyncState:
        """Переводит состояние Syncthing в статус приложения."""
        if self.state == "error" or self.errors > 0 or self.error_message:
            return SyncState.ERROR
        if self.state in _ACTIVE_STATES:
            return SyncState.SYNCING
        if self.need_bytes > 0:
            return SyncState.OUT_OF_SYNC
        return SyncState.UP_TO_DATE


class SyncthingClient:
    """Минимальная обёртка над нужными эндпоинтами Syncthing."""

    def __init__(
        self,
        config: SyncthingConfig,
        session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._base_url = config.url.rstrip("/")
        self._session = session or requests.Session()

    def is_available(self) -> bool:
        """Проверяет, отвечает ли Syncthing."""
        try:
            self.my_device_id()
        except SyncEngineError:
            return False
        return True

    def my_device_id(self) -> str:
        """Возвращает device ID локального Syncthing."""
        data = self._request("GET", "/rest/system/status")
        if not isinstance(data, Mapping):
            raise SyncEngineError("Syncthing вернул некорректный ответ system/status.")
        device_id = data.get("myID")
        if not isinstance(device_id, str) or not device_id:
            raise SyncEngineError("Syncthing не сообщил свой device ID.")
        return normalize_device_id(device_id)

    def list_folders(self) -> list[SyncthingFolder]:
        """Список папок Syncthing."""
        data = self._request("GET", "/rest/config/folders")
        if not isinstance(data, list):
            raise SyncEngineError("Syncthing вернул некорректный список папок.")
        return [SyncthingFolder.from_dict(item) for item in data]

    def get_folder(self, folder_id: str) -> SyncthingFolder | None:
        """Папка по идентификатору или None, если её нет."""
        _validate_folder_id(folder_id)
        data = self._request(
            "GET",
            f"/rest/config/folders/{quote(folder_id, safe='')}",
            allow_not_found=True,
        )
        if data is None:
            return None
        return SyncthingFolder.from_dict(data)

    def upsert_folder(self, folder: SyncthingFolder) -> SyncthingFolder:
        """Создаёт папку или обновляет её параметры."""
        folder.validate()
        path = f"/rest/config/folders/{quote(folder.id, safe='')}"
        existing = self.get_folder(folder.id)
        if existing is None:
            self._request("PUT", path, json_body=folder.to_payload())
            logger.info("Папка %s создана в Syncthing", folder.id)
        else:
            payload = folder.to_payload()
            payload.pop("id", None)
            self._request("PATCH", path, json_body=payload)
            logger.info("Папка %s обновлена в Syncthing", folder.id)
        return folder

    def ensure_folder(
        self,
        folder_id: str,
        label: str,
        path: str,
        folder_type: FolderType,
        device_ids: tuple[str, ...],
    ) -> SyncthingFolder:
        """Создаёт папку с локальным устройством и перечисленными пирами."""
        devices = tuple(
            dict.fromkeys(
                [self.my_device_id(), *(normalize_device_id(item) for item in device_ids)]
            )
        )
        folder = SyncthingFolder(
            id=folder_id,
            label=label,
            path=path,
            type=folder_type,
            devices=devices,
        )
        return self.upsert_folder(folder)

    def remove_folder(self, folder_id: str) -> None:
        """Удаляет папку из Syncthing; отсутствие папки не считается ошибкой."""
        _validate_folder_id(folder_id)
        self._request(
            "DELETE",
            f"/rest/config/folders/{quote(folder_id, safe='')}",
            allow_not_found=True,
        )

    def list_devices(self) -> list[SyncthingDevice]:
        """Список устройств Syncthing."""
        data = self._request("GET", "/rest/config/devices")
        if not isinstance(data, list):
            raise SyncEngineError("Syncthing вернул некорректный список устройств.")
        return [SyncthingDevice.from_dict(item) for item in data]

    def get_device(self, device_id: str) -> SyncthingDevice | None:
        """Устройство по device ID."""
        normalized = normalize_device_id(device_id)
        data = self._request(
            "GET",
            f"/rest/config/devices/{quote(normalized, safe='')}",
            allow_not_found=True,
        )
        if data is None:
            return None
        return SyncthingDevice.from_dict(data)

    def ensure_device(self, device_id: str, name: str) -> SyncthingDevice:
        """Добавляет устройство или обновляет его имя."""
        normalized = normalize_device_id(device_id)
        existing = self.get_device(normalized)
        if existing is None:
            self._request(
                "PUT",
                f"/rest/config/devices/{quote(normalized, safe='')}",
                json_body={"deviceID": normalized, "name": name},
            )
            return SyncthingDevice(device_id=normalized, name=name)

        if existing.name != name:
            self._request(
                "PATCH",
                f"/rest/config/devices/{quote(normalized, safe='')}",
                json_body={"name": name},
            )
            return SyncthingDevice(device_id=normalized, name=name)
        return existing

    def folder_status(self, folder_id: str) -> FolderStatus:
        """Состояние синхронизации папки."""
        _validate_folder_id(folder_id)
        data = self._request("GET", "/rest/db/status", params={"folder": folder_id})
        if not isinstance(data, Mapping):
            raise SyncEngineError(f"Syncthing вернул некорректный статус папки {folder_id}.")

        error_message = data.get("error")
        if not isinstance(error_message, str):
            error_message = None
        return FolderStatus(
            folder_id=folder_id,
            state=str(data.get("state", "unknown")),
            need_bytes=_as_int(data.get("needBytes")),
            global_bytes=_as_int(data.get("globalBytes")),
            errors=_as_int(data.get("errors")),
            error_message=error_message,
        )

    def connections(self) -> dict[str, bool]:
        """Подключён ли каждый известный Syncthing пир."""
        data = self._request("GET", "/rest/system/connections")
        if not isinstance(data, Mapping):
            raise SyncEngineError("Syncthing вернул некорректный ответ system/connections.")
        raw = data.get("connections", {})
        if not isinstance(raw, Mapping):
            return {}
        result: dict[str, bool] = {}
        for device_id, info in raw.items():
            if isinstance(device_id, str) and isinstance(info, Mapping):
                result[normalize_device_id(device_id)] = bool(info.get("connected"))
        return result

    def is_device_connected(self, device_id: str) -> bool:
        """Подключено ли конкретное устройство."""
        return self.connections().get(normalize_device_id(device_id), False)

    def scan_folder(self, folder_id: str) -> None:
        """Просит Syncthing пересканировать папку."""
        _validate_folder_id(folder_id)
        self._request("POST", "/rest/db/scan", params={"folder": folder_id})

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: object | None = None,
        allow_not_found: bool = False,
    ) -> Any:
        url = f"{self._base_url}{path}"
        headers = {"X-API-Key": self._config.api_key}
        try:
            response = self._session.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=self._config.timeout,
            )
        except requests.Timeout as exc:
            raise SyncEngineError(
                f"Syncthing не ответил за {self._config.timeout:g} с: {url}"
            ) from exc
        except requests.ConnectionError as exc:
            raise SyncEngineError(
                f"Syncthing недоступен по адресу {self._base_url}. Запущен ли он?"
            ) from exc
        except requests.RequestException as exc:
            raise SyncEngineError(f"Ошибка обращения к Syncthing: {exc}") from exc

        if response.status_code == 404 and allow_not_found:
            return None
        if response.status_code in (401, 403):
            raise SyncEngineError("Syncthing отклонил запрос: проверьте API-ключ в настройках.")
        if response.status_code >= 400:
            raise SyncEngineError(
                f"Syncthing вернул HTTP {response.status_code}: {_short(response.text)}"
            )
        if response.status_code == 204:
            return None

        try:
            return response.json()
        except ValueError as exc:
            raise SyncEngineError(
                "Syncthing вернул ответ, который не удалось разобрать как JSON."
            ) from exc


def normalize_device_id(value: str) -> str:
    """Приводит device ID к формату Syncthing: 8 групп по 7 символов."""
    compact = value.strip().replace("-", "").replace(" ", "").upper()
    if not _DEVICE_ID_PATTERN.fullmatch(compact):
        raise SyncEngineError(f"Некорректный Syncthing device ID: {value!r}.")
    return "-".join(compact[index : index + 7] for index in range(0, 56, 7))


def _validate_folder_id(folder_id: str) -> None:
    if not folder_id or "/" in folder_id or "\\" in folder_id:
        raise SyncEngineError(f"Некорректный идентификатор папки: {folder_id!r}.")


def _require_str(data: Mapping[str, object], key: str, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise SyncEngineError(f"В описании {context} отсутствует поле «{key}».")
    return value


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _short(text: str, limit: int = 200) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) > limit:
        return cleaned[:limit] + "…"
    return cleaned
