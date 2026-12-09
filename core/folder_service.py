"""Применение папок к Syncthing и публикация метаданных.

Сервис не знает про конкретные плагины: он регистрирует устройства, создаёт
папку, сериализует настройки через ``FolderPlugin`` и пишет файл в
``_syncmeta``. Конфигурация приложения сохраняется вызывающей стороной.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from core import paths
from core.config import FolderConfig, FolderMode, VersioningConfig, VersioningMode
from core.errors import SyncMachineError, SyncMetaError, TrustError
from core.i18n import tr
from core.identity import Identity
from core.peer_store import Peer, PeerStatus, PeerStore
from core.plugin_base import FolderPlugin
from core.sync_engine import FolderStatus, FolderType, SyncthingVersioning
from core.sync_meta import (
    SYNCMETA_FOLDER_ID,
    FolderMeta,
    build_folder_meta,
    folder_meta_path,
    load_folder_meta,
    save_folder_meta,
)

logger = logging.getLogger(__name__)


class SyncthingApi(Protocol):
    """Минимальный набор операций Syncthing, нужный сервису папок."""

    def my_device_id(self) -> str:
        """Возвращает device ID локального Syncthing."""

    def ensure_device(self, device_id: str, name: str) -> object:
        """Добавляет устройство или обновляет его имя."""

    def ensure_folder(
        self,
        folder_id: str,
        label: str,
        path: str,
        folder_type: FolderType,
        device_ids: tuple[str, ...],
        versioning: SyncthingVersioning | None = None,
        paused: bool = False,
    ) -> object:
        """Создаёт папку или обновляет её параметры."""

    def remove_folder(self, folder_id: str) -> None:
        """Удаляет папку из Syncthing."""

    def folder_status(self, folder_id: str) -> FolderStatus:
        """Возвращает состояние синхронизации папки."""

    def connections(self) -> dict[str, bool]:
        """Возвращает, подключён ли каждый известный пир."""

    def scan_folder(self, folder_id: str) -> None:
        """Просит Syncthing пересканировать папку."""

    def override_folder(self, folder_id: str) -> None:
        """Отправляет локальные изменения папки ``sendonly``."""

    def revert_folder(self, folder_id: str) -> None:
        """Отменяет локальные изменения папки ``receiveonly``."""


class FolderService:
    """Создаёт папки в Syncthing и публикует их метаданные."""

    def __init__(
        self,
        peer_store: PeerStore,
        plugins: Sequence[FolderPlugin],
        syncthing: SyncthingApi,
        identity: Identity,
        *,
        syncmeta_root: Path | None = None,
    ) -> None:
        self._peer_store = peer_store
        self._plugins = {plugin.plugin_id: plugin for plugin in plugins}
        self._syncthing = syncthing
        self._identity = identity
        self._syncmeta_root = (
            Path(syncmeta_root) if syncmeta_root is not None else paths.syncmeta_dir()
        )

    @property
    def syncmeta_root(self) -> Path:
        """Каталог ``_syncmeta``, с которым работает сервис."""
        return self._syncmeta_root

    def apply_folder(self, folder: FolderConfig) -> None:
        """Регистрирует пиров, создаёт папку в Syncthing и пишет метаданные."""
        self._apply_to_syncthing(folder)
        if folder.is_managed():
            meta = build_folder_meta(folder, self._identity.login, self._plugins)
            save_folder_meta(self._syncmeta_root, meta)
        self.ensure_syncmeta()
        logger.info(tr("log.folder.saved", folder_id=folder.folder_id))

    def reconcile(self, folders: Sequence[FolderConfig]) -> None:
        """Приводит Syncthing и ``_syncmeta`` в соответствие с конфигурацией.

        Ошибка одной папки не мешает остальным: все причины собираются в одно
        исключение, чтобы интерфейс показал их разом.
        """
        if not folders and not self._trusted_peers():
            return

        failures: list[str] = []
        for folder in folders:
            try:
                self.reconcile_folder(folder)
            except SyncMachineError as exc:
                failures.append(
                    tr("error.folder.reconcile_item", folder_id=folder.folder_id, error=exc)
                )
                logger.warning(
                    tr("log.folder.reconcile_failed", folder_id=folder.folder_id, error=exc)
                )

        try:
            self.ensure_syncmeta()
        except SyncMachineError as exc:
            failures.append(str(exc))

        if failures:
            raise SyncMachineError(
                tr(
                    "error.folder.reconcile_failed",
                    count=len(failures),
                    details="; ".join(failures),
                )
            )
        logger.info(tr("log.folder.reconciled", count=len(folders)))

    def reconcile_folder(self, folder: FolderConfig) -> None:
        """Создаёт папку в Syncthing и обновляет метаданные только при отличии."""
        self._apply_to_syncthing(folder)
        if not folder.is_managed():
            return
        meta = build_folder_meta(folder, self._identity.login, self._plugins)
        if self._meta_matches(folder.folder_id, meta):
            return
        save_folder_meta(self._syncmeta_root, meta)
        logger.info(tr("log.folder.meta_published", folder_id=folder.folder_id))

    def remove_folder(self, folder_id: str) -> None:
        """Удаляет папку из Syncthing и стирает её метаданные."""
        self._syncthing.remove_folder(folder_id)
        path = folder_meta_path(self._syncmeta_root, self._identity.login, folder_id)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise SyncMetaError(
                tr("error.folder.meta_remove_failed", path=path, error=exc)
            ) from exc
        logger.info(tr("log.folder.removed", folder_id=folder_id))

    def ensure_syncmeta(self) -> None:
        """Создаёт служебную папку ``_syncmeta`` со всеми доверенными пирами."""
        device_ids: list[str] = []
        for peer in self._trusted_peers():
            if not peer.syncthing_device_id:
                continue
            self._syncthing.ensure_device(peer.syncthing_device_id, peer.display_name)
            device_ids.append(peer.syncthing_device_id)
        self._syncthing.ensure_folder(
            SYNCMETA_FOLDER_ID,
            SYNCMETA_FOLDER_ID,
            str(self._syncmeta_root),
            FolderType.SEND_RECEIVE,
            tuple(device_ids),
        )

    def _apply_to_syncthing(self, folder: FolderConfig) -> None:
        folder.validate()
        peers = self._require_trusted(folder.peers)
        device_names: dict[str, str] = {}
        for peer in peers:
            device_id = self._device_id(peer)
            device_names[device_id] = peer.display_name
        for device_id in folder.remote_devices:
            # Устройство могло быть принято из приглашения Syncthing: у нас
            # нет его публичного ключа, но для обмена файлами достаточно ID.
            device_names.setdefault(device_id, device_id)

        for device_id, name in device_names.items():
            self._syncthing.ensure_device(device_id, name)

        self._syncthing.ensure_folder(
            folder.folder_id,
            folder.label,
            folder.path,
            folder_type_for(folder.mode),
            tuple(device_names),
            versioning_for(folder.versioning),
            paused=folder.paused,
        )

    def override_folder(self, folder_id: str) -> None:
        """Применяет локальные изменения ``sendonly`` и пересканирует папку."""
        self._syncthing.override_folder(folder_id)
        self._syncthing.scan_folder(folder_id)
        logger.info(tr("log.folder.override", folder_id=folder_id))

    def revert_folder(self, folder_id: str) -> None:
        """Отменяет локальные изменения ``receiveonly`` и пересканирует папку."""
        self._syncthing.revert_folder(folder_id)
        self._syncthing.scan_folder(folder_id)
        logger.info(tr("log.folder.revert", folder_id=folder_id))

    def _meta_matches(self, folder_id: str, meta: FolderMeta) -> bool:
        try:
            existing = load_folder_meta(self._syncmeta_root, self._identity.login, folder_id)
        except SyncMetaError as exc:
            logger.warning(tr("log.folder.meta_corrupt", folder_id=folder_id, error=exc))
            return False
        return existing is not None and existing.plugins == meta.plugins

    def _trusted_peers(self) -> tuple[Peer, ...]:
        return tuple(peer for peer in self._peer_store.peers() if peer.status is PeerStatus.TRUSTED)

    def _require_trusted(self, logins: Sequence[str]) -> tuple[Peer, ...]:
        peers: list[Peer] = []
        for login in logins:
            peer = self._peer_store.get(login)
            if peer is None:
                raise TrustError(tr("error.folder.peer_unknown", login=login))
            if peer.status is not PeerStatus.TRUSTED:
                raise TrustError(tr("error.folder.peer_not_trusted", login=login))
            peers.append(peer)
        return tuple(peers)

    def _device_id(self, peer: Peer) -> str:
        if not peer.syncthing_device_id:
            raise TrustError(tr("error.folder.peer_no_device", login=peer.login))
        return peer.syncthing_device_id


def folder_type_for(mode: FolderMode) -> FolderType:
    """Переводит локальный режим папки в тип Syncthing."""
    return FolderType(FolderMode(mode).value)


def versioning_for(versioning: VersioningConfig) -> SyncthingVersioning:
    """Переводит настройки версионирования приложения в формат Syncthing."""
    versioning.validate()
    mode = VersioningMode(versioning.mode)
    if mode is VersioningMode.NONE:
        # Пустой тип явно снимает ранее заданную политику.
        return SyncthingVersioning()

    cleanup_interval_s = versioning.cleanup_interval_hours * 3600
    params: dict[str, str] = {"cleanupIntervalS": str(cleanup_interval_s)}
    if mode is VersioningMode.SIMPLE:
        params["keep"] = str(versioning.keep)
    elif mode is VersioningMode.STAGGERED:
        params["maxAgeS"] = str(versioning.max_age_days * 86400)
    return SyncthingVersioning(
        type=mode.value,
        params=params,
        cleanup_interval_s=cleanup_interval_s,
    )
