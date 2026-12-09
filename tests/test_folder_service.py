"""Тесты сервиса папок: Syncthing и публикация метаданных (шаг 13)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config import FolderConfig, FolderMode, VersioningConfig, VersioningMode
from core.errors import ConfigError, SyncEngineError, SyncMachineError, TrustError
from core.folder_service import FolderService
from core.identity import generate_identity
from core.peer_store import Peer, PeerStore
from core.sync_engine import FolderStatus, FolderType, SyncthingVersioning
from core.sync_meta import SYNCMETA_FOLDER_ID, folder_meta_path, load_folder_meta
from plugins.minecraft.plugin import MinecraftPlugin

FOLDER_ID = "1" * 32
DEVICE_A = "A" * 56
DEVICE_B = "B" * 56
LOCAL_DEVICE = "C" * 56

MINECRAFT_SETTINGS = {
    "role": "host",
    "server_jar": "server.jar",
    "memory_mb": 1024,
    "port": 25565,
}


class FakeSyncthing:
    """Запоминает вызовы вместо обращения к настоящему Syncthing."""

    def __init__(self, error: str | None = None) -> None:
        self.devices: dict[str, str] = {}
        self.folders: dict[str, tuple[str, str, FolderType, tuple[str, ...]]] = {}
        self.versioning: dict[str, SyncthingVersioning] = {}
        self.paused: dict[str, bool] = {}
        self.removed: list[str] = []
        self.overridden: list[str] = []
        self.reverted: list[str] = []
        self.error = error

    def my_device_id(self) -> str:
        return LOCAL_DEVICE

    def ensure_device(self, device_id: str, name: str) -> object:
        self._check()
        self.devices[device_id] = name
        return object()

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
        self._check()
        self.folders[folder_id] = (label, path, folder_type, tuple(device_ids))
        self.versioning[folder_id] = versioning or SyncthingVersioning()
        self.paused[folder_id] = paused
        return object()

    def remove_folder(self, folder_id: str) -> None:
        self._check()
        self.removed.append(folder_id)
        self.folders.pop(folder_id, None)

    def folder_status(self, folder_id: str) -> FolderStatus:
        return FolderStatus(folder_id, "idle", 0, 0)

    def scan_folder(self, folder_id: str) -> None:
        return None

    def override_folder(self, folder_id: str) -> None:
        self._check()
        self.overridden.append(folder_id)

    def revert_folder(self, folder_id: str) -> None:
        self._check()
        self.reverted.append(folder_id)

    def _check(self) -> None:
        if self.error is not None:
            raise SyncEngineError(self.error)


def make_peer(
    store: PeerStore,
    hostname: str,
    device_id: str | None,
    *,
    trusted: bool = True,
) -> Peer:
    """Регистрирует пира с настоящей парой ключей."""
    identity = generate_identity()
    peer = store.register(identity.login, identity.public_key, hostname, device_id)
    return store.trust(peer.login) if trusted else peer


def make_folder(
    tmp_path: Path,
    *,
    folder_id: str = FOLDER_ID,
    peers: tuple[str, ...] = (),
    plugins: tuple[str, ...] = (),
    plugin_settings: dict[str, dict[str, object]] | None = None,
) -> FolderConfig:
    return FolderConfig(
        folder_id=folder_id,
        label="Мир",
        path=str(tmp_path / "world"),
        peers=peers,
        plugins=plugins,
        plugin_settings=plugin_settings or {},
    )


def make_service(
    tmp_path: Path,
    store: PeerStore,
    client: FakeSyncthing,
    *,
    plugins: tuple[object, ...] = (),
) -> FolderService:
    return FolderService(
        store,
        plugins,  # type: ignore[arg-type]
        client,
        generate_identity(),
        syncmeta_root=tmp_path / "meta",
    )


def test_apply_folder_registers_peers_folder_and_meta(tmp_path: Path) -> None:
    """Папка создаётся в Syncthing, а настройки публикуются в _syncmeta."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client, plugins=(MinecraftPlugin(),))
    folder = make_folder(
        tmp_path,
        peers=(trusted.login,),
        plugins=("minecraft",),
        plugin_settings={"minecraft": dict(MINECRAFT_SETTINGS)},
    )

    service.apply_folder(folder)

    assert client.devices == {DEVICE_A: "PC-A"}
    label, path, folder_type, devices = client.folders[FOLDER_ID]
    assert label == "Мир"
    assert path == folder.path
    assert folder_type is FolderType.SEND_RECEIVE
    assert devices == (DEVICE_A,)

    meta_path = folder_meta_path(service.syncmeta_root, service._identity.login, FOLDER_ID)
    assert meta_path.is_file()
    meta = load_folder_meta(service.syncmeta_root, service._identity.login, FOLDER_ID)
    assert meta is not None
    assert meta.plugins["minecraft"] == {
        "role": "host",
        "server_jar": "server.jar",
        "memory_mb": 1024,
        "port": 25565,
    }


def test_apply_folder_creates_syncmeta_folder(tmp_path: Path) -> None:
    """Служебная папка _syncmeta подключается вместе с папкой."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.apply_folder(make_folder(tmp_path, peers=(trusted.login,)))

    assert SYNCMETA_FOLDER_ID in client.folders
    _, path, folder_type, devices = client.folders[SYNCMETA_FOLDER_ID]
    assert path == str(service.syncmeta_root)
    assert folder_type is FolderType.SEND_RECEIVE
    assert devices == (DEVICE_A,)


@pytest.mark.parametrize(
    ("mode", "folder_type"),
    [
        (FolderMode.SEND_RECEIVE, FolderType.SEND_RECEIVE),
        (FolderMode.SEND_ONLY, FolderType.SEND_ONLY),
        (FolderMode.RECEIVE_ONLY, FolderType.RECEIVE_ONLY),
    ],
)
def test_apply_folder_maps_mode_to_syncthing(
    tmp_path: Path,
    mode: FolderMode,
    folder_type: FolderType,
) -> None:
    """Режим папки превращается в тип Syncthing, а _syncmeta остаётся общей."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)
    folder = make_folder(tmp_path, peers=(trusted.login,))
    folder.mode = mode

    service.apply_folder(folder)

    assert client.folders[FOLDER_ID][2] is folder_type
    assert client.folders[SYNCMETA_FOLDER_ID][2] is FolderType.SEND_RECEIVE


@pytest.mark.parametrize(
    ("versioning", "expected_type", "expected_params"),
    [
        (VersioningConfig(), "", {}),
        (
            VersioningConfig(mode=VersioningMode.TRASHCAN),
            "trashcan",
            {"cleanupIntervalS": "86400"},
        ),
        (
            VersioningConfig(mode=VersioningMode.SIMPLE, keep=7, cleanup_interval_hours=2),
            "simple",
            {"cleanupIntervalS": "7200", "keep": "7"},
        ),
        (
            VersioningConfig(mode=VersioningMode.STAGGERED, max_age_days=10),
            "staggered",
            {"cleanupIntervalS": "86400", "maxAgeS": "864000"},
        ),
    ],
)
def test_apply_folder_maps_versioning(
    tmp_path: Path,
    versioning: VersioningConfig,
    expected_type: str,
    expected_params: dict[str, str],
) -> None:
    """Политика версионирования превращается в параметры Syncthing."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)
    folder = make_folder(tmp_path, peers=(trusted.login,))
    folder.versioning = versioning

    service.apply_folder(folder)

    stored = client.versioning[FOLDER_ID]
    assert stored.type == expected_type
    assert stored.params == expected_params
    assert stored.cleanup_interval_s == int(expected_params.get("cleanupIntervalS", "0"))


def test_syncmeta_has_no_versioning(tmp_path: Path) -> None:
    """Служебная папка _syncmeta никогда не хранит версии."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)
    folder = make_folder(tmp_path, peers=(trusted.login,))
    folder.versioning = VersioningConfig(mode=VersioningMode.SIMPLE)

    service.apply_folder(folder)

    assert client.versioning[SYNCMETA_FOLDER_ID].type == ""


def test_override_folder_rescans(tmp_path: Path) -> None:
    """Отправка изменений вызывает override и перескан."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.override_folder(FOLDER_ID)

    assert client.overridden == [FOLDER_ID]


def test_revert_folder_rescans(tmp_path: Path) -> None:
    """Отмена изменений вызывает revert и перескан."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.revert_folder(FOLDER_ID)

    assert client.reverted == [FOLDER_ID]


def test_apply_folder_unknown_peer(tmp_path: Path) -> None:
    """Неизвестный пир не попадает в Syncthing."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    with pytest.raises(TrustError, match="не найден"):
        service.apply_folder(make_folder(tmp_path, peers=("0" * 16,)))
    assert client.folders == {}


def test_apply_folder_pending_peer(tmp_path: Path) -> None:
    """Ожидающего доверия пира нельзя добавить в папку."""
    store = PeerStore(tmp_path / "peer_store.json")
    pending = make_peer(store, "PC-B", DEVICE_B, trusted=False)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    with pytest.raises(TrustError, match="не доверен"):
        service.apply_folder(make_folder(tmp_path, peers=(pending.login,)))
    assert client.folders == {}


def test_apply_folder_peer_without_device_id(tmp_path: Path) -> None:
    """Без device ID Syncthing пир не подключается."""
    store = PeerStore(tmp_path / "peer_store.json")
    peer = make_peer(store, "PC-C", None)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    with pytest.raises(TrustError, match="device ID"):
        service.apply_folder(make_folder(tmp_path, peers=(peer.login,)))


def test_apply_folder_rejects_relative_path(tmp_path: Path) -> None:
    """Относительный путь папки не проходит проверку конфигурации."""
    store = PeerStore(tmp_path / "peer_store.json")
    service = make_service(tmp_path, store, FakeSyncthing())
    folder = FolderConfig(folder_id=FOLDER_ID, label="Мир", path="relative")

    with pytest.raises(ConfigError):
        service.apply_folder(folder)


def test_apply_folder_propagates_syncthing_error(tmp_path: Path) -> None:
    """Ошибка Syncthing не оставляет метаданных."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing(error="нет связи")
    service = make_service(tmp_path, store, client)

    with pytest.raises(SyncEngineError, match="нет связи"):
        service.apply_folder(make_folder(tmp_path, peers=(trusted.login,)))
    meta_path = folder_meta_path(service.syncmeta_root, service._identity.login, FOLDER_ID)
    assert not meta_path.exists()


def test_apply_folder_uses_only_its_peers(tmp_path: Path) -> None:
    """В папку попадают только выбранные пиры, а не все доверенные."""
    store = PeerStore(tmp_path / "peer_store.json")
    first = make_peer(store, "PC-A", DEVICE_A)
    make_peer(store, "PC-B", DEVICE_B)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.apply_folder(make_folder(tmp_path, peers=(first.login,)))

    _, _, _, devices = client.folders[FOLDER_ID]
    assert devices == (DEVICE_A,)
    assert SYNCMETA_FOLDER_ID in client.folders
    assert set(client.folders[SYNCMETA_FOLDER_ID][3]) == {DEVICE_A, DEVICE_B}


def test_remove_folder_removes_meta(tmp_path: Path) -> None:
    """Удаление убирает папку из Syncthing и стирает её метаданные."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)
    meta_path = folder_meta_path(service.syncmeta_root, service._identity.login, FOLDER_ID)
    meta_path.parent.mkdir(parents=True)
    meta_path.write_text("{}", encoding="utf-8")

    service.remove_folder(FOLDER_ID)

    assert client.removed == [FOLDER_ID]
    assert not meta_path.exists()


def test_remove_folder_without_meta(tmp_path: Path) -> None:
    """Отсутствие файла метаданных не мешает удалению."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.remove_folder(FOLDER_ID)

    assert client.removed == [FOLDER_ID]


def test_remove_folder_propagates_syncthing_error(tmp_path: Path) -> None:
    """Ошибка Syncthing при удалении не скрывается."""
    store = PeerStore(tmp_path / "peer_store.json")
    service = make_service(tmp_path, store, FakeSyncthing(error="нет связи"))

    with pytest.raises(SyncEngineError, match="нет связи"):
        service.remove_folder(FOLDER_ID)


def test_ensure_syncmeta_skips_peer_without_device(tmp_path: Path) -> None:
    """Пир без device ID не ломает служебную папку."""
    store = PeerStore(tmp_path / "peer_store.json")
    make_peer(store, "PC-A", DEVICE_A)
    make_peer(store, "PC-B", None)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.ensure_syncmeta()

    _, _, _, devices = client.folders[SYNCMETA_FOLDER_ID]
    assert devices == (DEVICE_A,)
    assert client.devices == {DEVICE_A: "PC-A"}


def _reconcile_service(
    tmp_path: Path,
) -> tuple[FolderService, PeerStore, FakeSyncthing, Peer]:
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client, plugins=(MinecraftPlugin(),))
    return service, store, client, trusted


def _minecraft_folder(tmp_path: Path, peer: Peer, *, folder_id: str = FOLDER_ID) -> FolderConfig:
    return make_folder(
        tmp_path,
        folder_id=folder_id,
        peers=(peer.login,),
        plugins=("minecraft",),
        plugin_settings={"minecraft": dict(MINECRAFT_SETTINGS)},
    )


def test_reconcile_writes_missing_meta(tmp_path: Path) -> None:
    """Согласование создаёт папку, _syncmeta и недостающие метаданные."""
    service, _, client, peer = _reconcile_service(tmp_path)
    folder = _minecraft_folder(tmp_path, peer)

    service.reconcile([folder])

    assert FOLDER_ID in client.folders
    assert SYNCMETA_FOLDER_ID in client.folders
    meta = load_folder_meta(service.syncmeta_root, service._identity.login, FOLDER_ID)
    assert meta is not None
    assert meta.plugins["minecraft"]["role"] == "host"


def test_reconcile_skips_unchanged_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Повторное согласование не перезаписывает совпадающие метаданные."""
    service, _, _, peer = _reconcile_service(tmp_path)
    folder = _minecraft_folder(tmp_path, peer)
    service.reconcile([folder])

    calls: list[str] = []
    monkeypatch.setattr(
        "core.folder_service.save_folder_meta",
        lambda _root, meta: calls.append(meta.folder_id),
    )

    service.reconcile([folder])

    assert calls == []


def test_reconcile_replaces_corrupt_meta(tmp_path: Path) -> None:
    """Повреждённый файл метаданных перезаписывается без падения."""
    service, _, _, peer = _reconcile_service(tmp_path)
    folder = _minecraft_folder(tmp_path, peer)
    meta_path = folder_meta_path(service.syncmeta_root, service._identity.login, FOLDER_ID)
    meta_path.parent.mkdir(parents=True)
    meta_path.write_text("{ это не json", encoding="utf-8")

    service.reconcile([folder])

    meta = load_folder_meta(service.syncmeta_root, service._identity.login, FOLDER_ID)
    assert meta is not None
    assert meta.folder_id == FOLDER_ID


def test_reconcile_continues_after_folder_error(tmp_path: Path) -> None:
    """Ошибка одной папки не мешает согласовать остальные."""
    service, _, client, peer = _reconcile_service(tmp_path)
    bad = make_folder(
        tmp_path,
        folder_id="2" * 32,
        peers=("0" * 16,),
        plugins=("minecraft",),
        plugin_settings={"minecraft": dict(MINECRAFT_SETTINGS)},
    )
    good = _minecraft_folder(tmp_path, peer, folder_id="3" * 32)

    with pytest.raises(SyncMachineError, match="1"):
        service.reconcile([bad, good])

    assert "2" * 32 not in client.folders
    assert "3" * 32 in client.folders
    assert load_folder_meta(service.syncmeta_root, service._identity.login, "3" * 32) is not None


def test_reconcile_aggregates_folder_errors(tmp_path: Path) -> None:
    """Все причины попадают в одно сообщение с количеством папок."""
    service, _, client, _ = _reconcile_service(tmp_path)
    first = make_folder(tmp_path, folder_id="4" * 32, peers=("0" * 16,))
    second = make_folder(tmp_path, folder_id="5" * 32, peers=("0" * 16,))

    with pytest.raises(SyncMachineError, match="2"):
        service.reconcile([first, second])

    assert first.folder_id not in client.folders
    assert second.folder_id not in client.folders


def test_reconcile_without_folders_and_peers_is_noop(tmp_path: Path) -> None:
    """Пустая конфигурация не трогает Syncthing."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)

    service.reconcile([])

    assert client.folders == {}


def test_apply_folder_includes_external_device_and_pause(tmp_path: Path) -> None:
    """Принятая извне папка подключает чужой device ID и сохраняет паузу."""
    store = PeerStore(tmp_path / "peer_store.json")
    client = FakeSyncthing()
    service = make_service(tmp_path, store, client)
    folder = make_folder(tmp_path, folder_id="cpkn4-57ysy")
    folder.remote_devices = (DEVICE_B,)
    folder.paused = True
    normalized = "-".join(DEVICE_B[index : index + 7] for index in range(0, 56, 7))

    service.apply_folder(folder)

    assert client.devices[normalized] == normalized
    assert client.folders["cpkn4-57ysy"][3] == (normalized,)
    assert client.paused["cpkn4-57ysy"] is True
    # Чужая папка не публикует метаданные в _syncmeta.
    meta_dir = service.syncmeta_root / "peers" / service._identity.login / "folders"
    assert not list(meta_dir.glob("*.json"))
