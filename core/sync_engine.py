"""Клиент Syncthing REST API.

Приложение не передаёт файлы само: оно только создаёт папки и устройства
в Syncthing и читает их состояние. Ошибки переводятся в русские сообщения,
пригодные для показа в UI.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import quote

import requests

from core.config import SyncthingConfig
from core.errors import SyncEngineError
from core.i18n import tr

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
class SyncthingVersioning:
    """Политика хранения предыдущих версий файлов в Syncthing.

    Пустой ``type`` отключает версионирование: такой объект всегда
    отправляется в запросе, чтобы снять ранее заданную политику.
    """

    type: str = ""
    params: Mapping[str, str] = field(default_factory=dict)
    cleanup_interval_s: int = 0

    def validate(self) -> None:
        """Проверяет тип, параметры и интервал очистки."""
        if not isinstance(self.type, str):
            raise SyncEngineError(tr("error.sync.versioning_type_invalid"))
        if not isinstance(self.params, Mapping):
            raise SyncEngineError(tr("error.sync.versioning_params_invalid"))
        for key, value in self.params.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise SyncEngineError(tr("error.sync.versioning_params_invalid"))
        if (
            isinstance(self.cleanup_interval_s, bool)
            or not isinstance(self.cleanup_interval_s, int)
            or self.cleanup_interval_s < 0
        ):
            raise SyncEngineError(tr("error.sync.versioning_cleanup_invalid"))

    def to_payload(self) -> dict[str, Any]:
        """Тело запроса для Syncthing."""
        return {
            "type": self.type,
            "params": dict(self.params),
            "cleanupIntervalS": self.cleanup_interval_s,
        }

    @classmethod
    def from_dict(cls, data: object) -> SyncthingVersioning:
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.versioning_invalid"))

        raw_type = data.get("type", "")
        if not isinstance(raw_type, str):
            raise SyncEngineError(tr("error.sync.versioning_type_invalid"))

        raw_params = data.get("params", {})
        if not isinstance(raw_params, Mapping):
            raise SyncEngineError(tr("error.sync.versioning_params_invalid"))
        params: dict[str, str] = {}
        for key, value in raw_params.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise SyncEngineError(tr("error.sync.versioning_params_invalid"))
            params[key] = value

        cleanup_interval_s = data.get("cleanupIntervalS", 0)
        if (
            isinstance(cleanup_interval_s, bool)
            or not isinstance(cleanup_interval_s, int)
            or cleanup_interval_s < 0
        ):
            raise SyncEngineError(tr("error.sync.versioning_cleanup_invalid"))

        versioning = cls(
            type=raw_type,
            params=params,
            cleanup_interval_s=cleanup_interval_s,
        )
        versioning.validate()
        return versioning


@dataclass(frozen=True)
class SyncthingFolder:
    """Папка в конфигурации Syncthing."""

    id: str
    label: str
    path: str
    type: FolderType
    devices: tuple[str, ...]
    paused: bool = False
    versioning: SyncthingVersioning = field(default_factory=SyncthingVersioning)

    def validate(self) -> None:
        """Проверяет идентификатор, путь, список устройств и версии."""
        _validate_folder_id(self.id)
        if not self.path:
            raise SyncEngineError(tr("error.sync.folder_empty_path", folder_id=self.id))
        if not self.devices:
            raise SyncEngineError(tr("error.sync.folder_no_devices", folder_id=self.id))
        for device_id in self.devices:
            normalize_device_id(device_id)
        self.versioning.validate()

    def to_payload(self) -> dict[str, Any]:
        """Тело запроса для Syncthing."""
        return {
            "id": self.id,
            "label": self.label,
            "path": self.path,
            "type": self.type.value,
            "devices": [{"deviceID": device_id} for device_id in self.devices],
            "paused": self.paused,
            "versioning": self.versioning.to_payload(),
        }

    @classmethod
    def from_dict(cls, data: object) -> SyncthingFolder:
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.folder_description_invalid"))

        folder_id = _require_str(data, "id", "folder")
        path = _require_str(data, "path", "folder")
        label = data.get("label", "")
        if not isinstance(label, str):
            raise SyncEngineError(tr("error.sync.folder_name_invalid", folder_id=folder_id))

        raw_type = data.get("type", FolderType.SEND_RECEIVE.value)
        try:
            folder_type = FolderType(raw_type)
        except (TypeError, ValueError) as exc:
            raise SyncEngineError(
                tr("error.sync.folder_type_unknown", folder_id=folder_id, type=raw_type)
            ) from exc

        raw_devices = data.get("devices", [])
        if not isinstance(raw_devices, list):
            raise SyncEngineError(tr("error.sync.folder_devices_invalid", folder_id=folder_id))
        devices: list[str] = []
        for item in raw_devices:
            if not isinstance(item, Mapping):
                raise SyncEngineError(
                    tr("error.sync.folder_device_record_corrupt", folder_id=folder_id)
                )
            device_id = item.get("deviceID")
            if not isinstance(device_id, str):
                raise SyncEngineError(
                    tr("error.sync.folder_device_id_missing", folder_id=folder_id)
                )
            devices.append(device_id)

        folder = cls(
            id=folder_id,
            label=label,
            path=path,
            type=folder_type,
            devices=tuple(devices),
            paused=bool(data.get("paused", False)),
            versioning=SyncthingVersioning.from_dict(data.get("versioning", {})),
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
            raise SyncEngineError(tr("error.sync.device_description_invalid"))
        device_id = _require_str(data, "deviceID", "device")
        name = data.get("name", "")
        if not isinstance(name, str):
            raise SyncEngineError(tr("error.sync.device_name_invalid", device_id=device_id))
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
    need_files: int = 0
    need_deletes: int = 0
    receive_only_changed_files: int = 0
    receive_only_changed_bytes: int = 0

    def app_state(self) -> SyncState:
        """Переводит состояние Syncthing в статус приложения."""
        if self.state == "error" or self.errors > 0 or self.error_message:
            return SyncState.ERROR
        if self.state in _ACTIVE_STATES:
            return SyncState.SYNCING
        if self.has_pending_changes() or self.need_bytes > 0:
            return SyncState.OUT_OF_SYNC
        return SyncState.UP_TO_DATE

    def has_pending_changes(self) -> bool:
        """Есть ли локальные или удалённые изменения, ждущие решения."""
        return self.receive_only_changed_files > 0 or self.need_files > 0 or self.need_deletes > 0


@dataclass(frozen=True)
class PendingDevice:
    """Устройство, которое пыталось подключиться, но ещё не добавлено."""

    device_id: str
    name: str
    address: str
    seen_at: str

    @property
    def display_name(self) -> str:
        """Имя для интерфейса: имя устройства или короткий device ID."""
        return self.name.strip() or self.device_id


@dataclass(frozen=True)
class FolderOffer:
    """Одно предложение папки от удалённого устройства."""

    device_id: str
    label: str
    seen_at: str
    receive_encrypted: bool = False
    remote_encrypted: bool = False


@dataclass(frozen=True)
class PendingFolder:
    """Папка, которую удалённые устройства предлагают расшарить."""

    folder_id: str
    label: str
    offers: tuple[FolderOffer, ...]

    @property
    def offerer_ids(self) -> tuple[str, ...]:
        """Device ID всех устройств, предложивших папку."""
        return tuple(dict.fromkeys(offer.device_id for offer in self.offers))


@dataclass(frozen=True)
class DeviceConnection:
    """Состояние подключения одного устройства."""

    device_id: str
    connected: bool
    paused: bool
    address: str
    client_version: str
    in_bytes_total: int
    out_bytes_total: int


@dataclass(frozen=True)
class ConnectionStats:
    """Сводка подключений и суммарных счётчиков трафика."""

    devices: dict[str, DeviceConnection]
    total_in_bytes: int
    total_out_bytes: int


@dataclass(frozen=True)
class NeedFile:
    """Файл, который Syncthing ждёт или уже передаёт."""

    folder_id: str
    name: str
    size: int
    state: str

    @property
    def is_progress(self) -> bool:
        """Файл передаётся прямо сейчас."""
        return self.state == "progress"


@dataclass(frozen=True)
class FolderNeed:
    """Текущая очередь файлов папки из ``/rest/db/need``."""

    folder_id: str
    progress: tuple[NeedFile, ...]
    queued: tuple[NeedFile, ...]

    @property
    def files(self) -> tuple[NeedFile, ...]:
        """Сначала передаваемые файлы, затем ожидающие."""
        return self.progress + self.queued

    @property
    def queued_bytes(self) -> int:
        """Суммарный размер файлов в очереди."""
        return sum(item.size for item in self.files)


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
            raise SyncEngineError(tr("error.sync.system_status_invalid"))
        device_id = data.get("myID")
        if not isinstance(device_id, str) or not device_id:
            raise SyncEngineError(tr("error.sync.my_device_id_missing"))
        return normalize_device_id(device_id)

    def list_folders(self) -> list[SyncthingFolder]:
        """Список папок Syncthing."""
        data = self._request("GET", "/rest/config/folders")
        if not isinstance(data, list):
            raise SyncEngineError(tr("error.sync.folder_list_invalid"))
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
            logger.info(tr("log.sync.folder_created", folder_id=folder.id))
        else:
            payload = folder.to_payload()
            payload.pop("id", None)
            self._request("PATCH", path, json_body=payload)
            logger.info(tr("log.sync.folder_updated", folder_id=folder.id))
        return folder

    def ensure_folder(
        self,
        folder_id: str,
        label: str,
        path: str,
        folder_type: FolderType,
        device_ids: tuple[str, ...],
        versioning: SyncthingVersioning | None = None,
        paused: bool = False,
    ) -> SyncthingFolder:
        """Создаёт папку с локальным устройством, пирами и версионированием."""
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
            paused=paused,
            versioning=versioning if versioning is not None else SyncthingVersioning(),
        )
        return self.upsert_folder(folder)

    def set_folder_paused(self, folder_id: str, paused: bool) -> None:
        """Ставит папку на паузу или снова включает обмен."""
        _validate_folder_id(folder_id)
        self._request(
            "PATCH",
            f"/rest/config/folders/{quote(folder_id, safe='')}",
            json_body={"paused": bool(paused)},
        )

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
            raise SyncEngineError(tr("error.sync.device_list_invalid"))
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

    def remove_device(self, device_id: str) -> None:
        """Удаляет устройство из папок и из конфигурации Syncthing.

        Сначала устройство убирается из списков папок: если оставить его там
        после удаления из конфигурации, Syncthing начнёт ругаться на
        неизвестный device ID. Отсутствие устройства не считается ошибкой.
        """
        normalized = normalize_device_id(device_id)
        for folder in self.list_folders():
            remaining = [item for item in folder.devices if normalize_device_id(item) != normalized]
            if len(remaining) == len(folder.devices) or not remaining:
                continue
            self._request(
                "PATCH",
                f"/rest/config/folders/{quote(folder.id, safe='')}",
                json_body={"devices": [{"deviceID": item} for item in remaining]},
            )
        self._request(
            "DELETE",
            f"/rest/config/devices/{quote(normalized, safe='')}",
            allow_not_found=True,
        )
        logger.info(tr("log.sync.device_removed", device_id=normalized))

    def folder_status(self, folder_id: str) -> FolderStatus:
        """Состояние синхронизации папки."""
        _validate_folder_id(folder_id)
        data = self._request("GET", "/rest/db/status", params={"folder": folder_id})
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.folder_status_invalid", folder_id=folder_id))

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
            need_files=_as_int(data.get("needFiles")),
            need_deletes=_as_int(data.get("needDeletes")),
            receive_only_changed_files=_as_int(data.get("receiveOnlyChangedFiles")),
            receive_only_changed_bytes=_as_int(data.get("receiveOnlyChangedBytes")),
        )

    def connection_stats(self) -> ConnectionStats:
        """Подробное состояние подключений и суммарные счётчики трафика."""
        data = self._request("GET", "/rest/system/connections")
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.connections_invalid"))
        raw = data.get("connections", {})
        devices: dict[str, DeviceConnection] = {}
        if isinstance(raw, Mapping):
            for device_id, info in raw.items():
                if not isinstance(device_id, str) or not isinstance(info, Mapping):
                    continue
                devices[normalize_device_id(device_id)] = DeviceConnection(
                    device_id=normalize_device_id(device_id),
                    connected=bool(info.get("connected")),
                    paused=bool(info.get("paused")),
                    address=str(info.get("address", "")),
                    client_version=str(info.get("clientVersion", "")),
                    in_bytes_total=_as_int(info.get("inBytesTotal")),
                    out_bytes_total=_as_int(info.get("outBytesTotal")),
                )
        total = data.get("total", {})
        total_in = 0
        total_out = 0
        if isinstance(total, Mapping):
            total_in = _as_int(total.get("inBytesTotal"))
            total_out = _as_int(total.get("outBytesTotal"))
        if not total_in:
            total_in = sum(item.in_bytes_total for item in devices.values())
        if not total_out:
            total_out = sum(item.out_bytes_total for item in devices.values())
        return ConnectionStats(
            devices=devices,
            total_in_bytes=total_in,
            total_out_bytes=total_out,
        )

    def connections(self) -> dict[str, bool]:
        """Подключён ли каждый известный Syncthing пир."""
        stats = self.connection_stats()
        return {device_id: info.connected for device_id, info in stats.devices.items()}

    def is_device_connected(self, device_id: str) -> bool:
        """Подключено ли конкретное устройство."""
        return self.connections().get(normalize_device_id(device_id), False)

    def pause_device(self, device_id: str | None = None) -> None:
        """Ставит на паузу одно устройство или весь обмен."""
        params = {"device": normalize_device_id(device_id)} if device_id else None
        self._request("POST", "/rest/system/pause", params=params)

    def resume_device(self, device_id: str | None = None) -> None:
        """Возобновляет обмен для устройства или для всех сразу."""
        params = {"device": normalize_device_id(device_id)} if device_id else None
        self._request("POST", "/rest/system/resume", params=params)

    def pending_devices(self) -> list[PendingDevice]:
        """Устройства, которые пытались подключиться без добавления в конфиг."""
        data = self._request("GET", "/rest/cluster/pending/devices")
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.pending_devices_invalid"))
        result: list[PendingDevice] = []
        for device_id, info in data.items():
            if not isinstance(device_id, str) or not isinstance(info, Mapping):
                raise SyncEngineError(tr("error.sync.pending_devices_invalid"))
            normalized = normalize_device_id(device_id)
            result.append(
                PendingDevice(
                    device_id=normalized,
                    name=str(info.get("name", "")),
                    address=str(info.get("address", "")),
                    seen_at=str(info.get("time", "")),
                )
            )
        result.sort(key=lambda item: (item.name.casefold(), item.device_id))
        return result

    def dismiss_pending_device(self, device_id: str) -> None:
        """Убирает запись о попытке подключения устройства."""
        normalized = normalize_device_id(device_id)
        self._request(
            "DELETE",
            "/rest/cluster/pending/devices",
            params={"device": normalized},
        )

    def pending_folders(self) -> list[PendingFolder]:
        """Папки, которые удалённые устройства предложили расшарить."""
        data = self._request("GET", "/rest/cluster/pending/folders")
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.pending_folders_invalid"))
        result: list[PendingFolder] = []
        for folder_id, info in data.items():
            if not isinstance(folder_id, str) or not isinstance(info, Mapping):
                raise SyncEngineError(tr("error.sync.pending_folders_invalid"))
            _validate_folder_id(folder_id)
            raw_offers = info.get("offeredBy", {})
            if not isinstance(raw_offers, Mapping):
                raise SyncEngineError(tr("error.sync.pending_folders_invalid"))
            offers: list[FolderOffer] = []
            for device_id, offer in raw_offers.items():
                if not isinstance(device_id, str) or not isinstance(offer, Mapping):
                    raise SyncEngineError(tr("error.sync.pending_folders_invalid"))
                offers.append(
                    FolderOffer(
                        device_id=normalize_device_id(device_id),
                        label=str(offer.get("label", "")),
                        seen_at=str(offer.get("time", "")),
                        receive_encrypted=bool(offer.get("receiveEncrypted")),
                        remote_encrypted=bool(offer.get("remoteEncrypted")),
                    )
                )
            label = next((offer.label for offer in offers if offer.label.strip()), folder_id)
            result.append(PendingFolder(folder_id=folder_id, label=label, offers=tuple(offers)))
        result.sort(key=lambda item: (item.label.casefold(), item.folder_id))
        return result

    def dismiss_pending_folder(self, folder_id: str, device_id: str) -> None:
        """Убирает предложение папки от конкретного устройства."""
        _validate_folder_id(folder_id)
        self._request(
            "DELETE",
            "/rest/cluster/pending/folders",
            params={"folder": folder_id, "device": normalize_device_id(device_id)},
        )

    def folder_need(self, folder_id: str, *, perpage: int = 50) -> FolderNeed:
        """Файлы, которые папка ждёт или уже передаёт."""
        _validate_folder_id(folder_id)
        data = self._request(
            "GET",
            "/rest/db/need",
            params={"folder": folder_id, "perpage": str(max(1, perpage))},
        )
        if not isinstance(data, Mapping):
            raise SyncEngineError(tr("error.sync.folder_need_invalid", folder_id=folder_id))

        def collect(key: str, state: str) -> tuple[NeedFile, ...]:
            raw = data.get(key, [])
            if not isinstance(raw, list):
                raise SyncEngineError(tr("error.sync.folder_need_invalid", folder_id=folder_id))
            files: list[NeedFile] = []
            for item in raw:
                if not isinstance(item, Mapping):
                    raise SyncEngineError(tr("error.sync.folder_need_invalid", folder_id=folder_id))
                name = item.get("name")
                if not isinstance(name, str):
                    raise SyncEngineError(tr("error.sync.folder_need_invalid", folder_id=folder_id))
                files.append(
                    NeedFile(
                        folder_id=folder_id,
                        name=name,
                        size=_as_int(item.get("size")),
                        state=state,
                    )
                )
            return tuple(files)

        return FolderNeed(
            folder_id=folder_id,
            progress=collect("progress", "progress"),
            queued=collect("queued", "queued"),
        )

    def scan_folder(self, folder_id: str) -> None:
        """Просит Syncthing пересканировать папку."""
        _validate_folder_id(folder_id)
        self._request("POST", "/rest/db/scan", params={"folder": folder_id})

    def override_folder(self, folder_id: str) -> None:
        """Отправляет локальные изменения папки ``sendonly`` другим пирам."""
        _validate_folder_id(folder_id)
        self._request("POST", "/rest/db/override", params={"folder": folder_id})

    def revert_folder(self, folder_id: str) -> None:
        """Отменяет локальные изменения папки ``receiveonly``."""
        _validate_folder_id(folder_id)
        self._request("POST", "/rest/db/revert", params={"folder": folder_id})

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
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
                tr("error.sync.timeout", timeout=f"{self._config.timeout:g}", url=url)
            ) from exc
        except requests.ConnectionError as exc:
            raise SyncEngineError(tr("error.sync.unavailable", url=self._base_url)) from exc
        except requests.RequestException as exc:
            raise SyncEngineError(tr("error.sync.request_failed", error=exc)) from exc

        if response.status_code == 404 and allow_not_found:
            return None
        if response.status_code in (401, 403):
            raise SyncEngineError(tr("error.sync.api_key_rejected"))
        if response.status_code >= 400:
            raise SyncEngineError(
                tr(
                    "error.sync.http_error",
                    code=response.status_code,
                    text=_short(response.text),
                )
            )
        if response.status_code == 204:
            return None
        if method != "GET" and not response.text.strip():
            # Syncthing 2.x отвечает 200 без тела на изменение конфигурации,
            # сканирование и другие команды. Это успех, а не ошибка JSON.
            return None

        try:
            return response.json()
        except ValueError as exc:
            logger.warning(
                tr(
                    "log.sync.non_json",
                    method=method,
                    url=url,
                    code=response.status_code,
                    text=_short(response.text),
                )
            )
            raise SyncEngineError(tr("error.sync.json_invalid", url=url)) from exc


def normalize_device_id(value: str) -> str:
    """Приводит device ID к формату Syncthing: 8 групп по 7 символов."""
    compact = value.strip().replace("-", "").replace(" ", "").upper()
    if not _DEVICE_ID_PATTERN.fullmatch(compact):
        raise SyncEngineError(tr("error.sync.device_id_invalid", value=value))
    return "-".join(compact[index : index + 7] for index in range(0, 56, 7))


def _validate_folder_id(folder_id: str) -> None:
    if not folder_id or "/" in folder_id or "\\" in folder_id:
        raise SyncEngineError(tr("error.sync.folder_id_invalid", folder_id=folder_id))


def _require_str(data: Mapping[str, object], key: str, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise SyncEngineError(
            tr(
                "error.sync.field_missing",
                context=tr(f"context.{context}_description"),
                key=key,
            )
        )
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
