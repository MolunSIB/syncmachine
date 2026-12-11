"""Тесты главного окна (шаг 13)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog
from pytestqt.qtbot import QtBot

from core.checks import CheckError, CheckOutcome, CheckReport
from core.config import (
    AppConfig,
    FolderConfig,
    FolderMode,
    SyncthingConfig,
    load_config,
)
from core.i18n import get_locale, tr
from core.identity import Identity, generate_identity
from core.peer_store import Peer, PeerStatus, PeerStore
from core.plugin_base import Action, Check, CheckResult, FieldSpec, FolderPlugin, PluginContext
from core.plugin_registry import PluginFailure, PluginRegistry
from core.plugin_trust import PublisherTrustStore
from core.sync_engine import (
    ConnectionStats,
    DeviceConnection,
    FolderNeed,
    FolderOffer,
    FolderStatus,
    FolderType,
    PendingDevice,
    PendingFolder,
    SyncthingVersioning,
)
from tests.fakes.plugin_package import make_plugin_zip
from ui.main_window import MainWindow

FOLDER_ID = "1" * 32
DEVICE_A = "A" * 56
DEVICE_B = "B" * 56
LOCAL_DEVICE = "C" * 56


class FakeSyncthing:
    """Поддельный Syncthing для окна."""

    def __init__(self) -> None:
        self.devices: dict[str, str] = {}
        self.folders: dict[str, tuple[str, str, FolderType, tuple[str, ...]]] = {}
        self.versioning: dict[str, SyncthingVersioning] = {}
        self.removed: list[str] = []
        self.scanned: list[str] = []
        self.overridden: list[str] = []
        self.reverted: list[str] = []
        self.statuses: dict[str, FolderStatus] = {}
        self.connections_data: dict[str, bool] = {}
        self.error: str | None = None
        self.global_paused = False
        self.folder_pauses: dict[str, bool] = {}
        self.pending_devices_data: dict[str, PendingDevice] = {}
        self.pending_folders_data: dict[str, PendingFolder] = {}
        self.needs: dict[str, FolderNeed] = {}

    def my_device_id(self) -> str:
        return LOCAL_DEVICE

    def ensure_device(self, device_id: str, name: str) -> object:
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
        self.folders[folder_id] = (label, path, folder_type, tuple(device_ids))
        self.versioning[folder_id] = versioning or SyncthingVersioning()
        return object()

    def remove_folder(self, folder_id: str) -> None:
        self.removed.append(folder_id)
        self.folders.pop(folder_id, None)

    def folder_status(self, folder_id: str) -> FolderStatus:
        if self.error is not None:
            from core.errors import SyncEngineError

            raise SyncEngineError(self.error)
        return self.statuses.get(folder_id, FolderStatus(folder_id, "idle", 0, 0))

    def connections(self) -> dict[str, bool]:
        if self.error is not None:
            from core.errors import SyncEngineError

            raise SyncEngineError(self.error)
        return dict(self.connections_data)

    def connection_stats(self) -> ConnectionStats:
        if self.error is not None:
            from core.errors import SyncEngineError

            raise SyncEngineError(self.error)
        devices = {
            device_id: DeviceConnection(
                device_id=device_id,
                connected=connected,
                paused=self.global_paused,
                address="10.0.0.2:22000" if connected else "",
                client_version="v2.0.0" if connected else "",
                in_bytes_total=0,
                out_bytes_total=0,
            )
            for device_id, connected in self.connections_data.items()
        }
        return ConnectionStats(devices=devices, total_in_bytes=0, total_out_bytes=0)

    def pause_device(self, device_id: str | None = None) -> None:
        self.global_paused = True

    def resume_device(self, device_id: str | None = None) -> None:
        self.global_paused = False

    def set_folder_paused(self, folder_id: str, paused: bool) -> None:
        self.folder_pauses[folder_id] = paused

    def pending_devices(self) -> list[PendingDevice]:
        return list(self.pending_devices_data.values())

    def dismiss_pending_device(self, device_id: str) -> None:
        self.pending_devices_data.pop(device_id, None)

    def pending_folders(self) -> list[PendingFolder]:
        return list(self.pending_folders_data.values())

    def dismiss_pending_folder(self, folder_id: str, device_id: str) -> None:
        self.pending_folders_data.pop(folder_id, None)

    def folder_need(self, folder_id: str, *, perpage: int = 50) -> FolderNeed:
        return self.needs.get(
            folder_id,
            FolderNeed(folder_id=folder_id, progress=(), queued=()),
        )

    def scan_folder(self, folder_id: str) -> None:
        self.scanned.append(folder_id)

    def override_folder(self, folder_id: str) -> None:
        self.overridden.append(folder_id)

    def revert_folder(self, folder_id: str) -> None:
        self.reverted.append(folder_id)


class DemoPlugin(FolderPlugin):
    """Плагин с одной проверкой и одним действием."""

    plugin_id = "demo"
    title = "Демо"

    def __init__(self, *, check_ok: bool = True) -> None:
        self.check_ok = check_ok
        self.checks_run = 0
        self.actions_run: list[str] = []

    def folder_schema(self) -> tuple[FieldSpec, ...]:
        return (FieldSpec("mode", "Режим", default="обычный"),)

    def register_checks(self) -> tuple[Check, ...]:
        return (Check("state", "Состояние", self._check),)

    def register_actions(self) -> tuple[Action, ...]:
        return (Action("go", "Запустить", self._action),)

    def _check(self, context: PluginContext) -> CheckResult:
        self.checks_run += 1
        return CheckResult(self.check_ok, "" if self.check_ok else "не готово")

    def _action(self, context: PluginContext) -> str:
        self.actions_run.append(context.folder_id)
        return "сделано"


class BlockedPlugin(DemoPlugin):
    """Действие запрещено проваленной проверкой."""

    def register_actions(self) -> tuple[Action, ...]:
        return (Action("go", "Запустить", self._blocked),)

    def _blocked(self, context: PluginContext) -> str:
        outcome = CheckOutcome("state", "Состояние", False, "нет файла")
        raise CheckError(CheckReport(context.folder_id, (outcome,)))


@dataclass
class Env:
    """Окружение одного теста."""

    window: MainWindow
    config: AppConfig
    store: PeerStore
    plugin: DemoPlugin
    client: FakeSyncthing
    trusted: Peer
    pending: Peer
    identity: Identity


def make_peer(
    store: PeerStore,
    hostname: str,
    device_id: str | None,
    *,
    trusted: bool = True,
) -> Peer:
    identity = generate_identity()
    peer = store.register(identity.login, identity.public_key, hostname, device_id)
    return store.trust(peer.login) if trusted else peer


def make_folder(
    tmp_path: Path,
    *,
    peers: tuple[str, ...] = (),
    plugins: tuple[str, ...] = ("demo",),
    plugin_settings: dict[str, dict[str, Any]] | None = None,
) -> FolderConfig:
    return FolderConfig(
        folder_id=FOLDER_ID,
        label="Мир",
        path=str(tmp_path / "world"),
        peers=peers,
        plugins=plugins,
        plugin_settings=plugin_settings or {},
    )


class FakeManager:
    """Управляемый Syncthing с переключаемым состоянием."""

    def __init__(
        self,
        *,
        running: bool = False,
        ready: bool = False,
        startup_timeout: float = 5.0,
    ) -> None:
        self.running = running
        self.ready = ready
        self.startup_timeout = startup_timeout
        self.started = 0
        self.stopped = 0

    def is_running(self) -> bool:
        return self.running

    def is_ready(self) -> bool:
        return self.ready

    def start(self, *, wait: bool = True) -> bool:
        self.started += 1
        self.running = True
        self.ready = True
        return True

    def stop(self, *, graceful: bool = True) -> None:
        self.stopped += 1
        self.running = False
        self.ready = False


class FakeTray:
    """Значок трея без платформенной зависимости."""

    def __init__(self) -> None:
        self.messages: list[tuple[object, ...]] = []
        self.hidden = False

    def showMessage(self, *args: object) -> None:
        self.messages.append(args)

    def hide(self) -> None:
        self.hidden = True


def make_env(
    qtbot: QtBot,
    tmp_path: Path,
    *,
    plugin: DemoPlugin | None = None,
    folder: FolderConfig | None = None,
    client: FakeSyncthing | None = None,
    config: AppConfig | None = None,
    manager: FakeManager | None = None,
    activity_refresh_interval_ms: int = 2_000,
) -> Env:
    store = PeerStore(tmp_path / "peer_store.json")
    trusted = make_peer(store, "PC-A", DEVICE_A)
    pending = make_peer(store, "PC-B", DEVICE_B, trusted=False)
    app_config = config or AppConfig()
    if folder is not None:
        app_config.upsert_folder(folder)
    demo = plugin or DemoPlugin()
    fake = client or FakeSyncthing()
    identity = generate_identity()
    window = MainWindow(
        app_config,
        store,
        [demo],
        identity,
        client_factory=lambda _config: fake,
        config_path=tmp_path / "config.json",
        syncthing_manager=manager,  # type: ignore[arg-type]
        refresh_interval_ms=0,
        activity_refresh_interval_ms=activity_refresh_interval_ms,
    )
    qtbot.addWidget(window)
    return Env(window, app_config, store, demo, fake, trusted, pending, identity)


class FakeFolderDialog:
    """Диалог папки, который сразу возвращает заготовленную папку."""

    result_folder: FolderConfig | None = None
    last_folder: FolderConfig | None = None

    def __init__(
        self,
        plugins: object,
        peers: object,
        folder: FolderConfig | None,
        parent: object = None,
        **kwargs: object,
    ) -> None:
        FakeFolderDialog.last_folder = folder

    def exec(self) -> QDialog.DialogCode:
        return QDialog.DialogCode.Accepted

    @property
    def folder(self) -> FolderConfig | None:
        return FakeFolderDialog.result_folder


def test_empty_window(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Без папок таблица пуста и действия недоступны."""
    env = make_env(qtbot, tmp_path)

    assert env.window.table.rowCount() == 0
    assert env.window.status_label.text() == "Пока нет папок"
    assert not env.window.edit_button.isEnabled()
    assert not env.window.remove_button.isEnabled()
    assert not env.window.scan_button.isEnabled()


def test_table_shows_folder(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Строка показывает название, путь, пира, плагин и состояние."""
    env = make_env(qtbot, tmp_path)
    env.config.upsert_folder(make_folder(tmp_path, peers=(env.trusted.login,)))
    env.window.refresh_folders()
    env.window.refresh_statuses()

    assert env.window.table.rowCount() == 1
    assert env.window.table.item(0, 0).text() == "Мир"
    assert env.window.table.item(0, 1).text() == str(tmp_path / "world")
    assert env.window.table.item(0, 2).text() == "PC-A"
    assert env.window.table.item(0, 3).text() == "Демо"
    qtbot.waitUntil(
        lambda: env.window.table.item(0, 4).text() == "Синхронизировано",
        timeout=5000,
    )
    assert env.window.table.item(0, 6).text() == "Выкл."


def test_add_folder_applies_and_saves(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Добавление создаёт папку в Syncthing, пишет метаданные и конфиг."""
    env = make_env(qtbot, tmp_path)
    folder = make_folder(tmp_path, peers=(env.trusted.login,))
    FakeFolderDialog.result_folder = folder
    monkeypatch.setattr("ui.main_window.FolderDialog", FakeFolderDialog)

    env.window.add_button.click()

    qtbot.waitUntil(lambda: env.config.get_folder(FOLDER_ID) is not None, timeout=5000)
    assert env.client.folders[FOLDER_ID][2] is FolderType.SEND_RECEIVE
    assert env.client.folders[FOLDER_ID][3] == (DEVICE_A,)
    saved = load_config(tmp_path / "config.json")
    assert saved.get_folder(FOLDER_ID) is not None
    meta_path = (
        app_home / "_syncmeta" / "peers" / env.identity.login / "folders" / f"{FOLDER_ID}.json"
    )
    assert meta_path.is_file()
    qtbot.waitUntil(lambda: env.window.table.rowCount() == 1, timeout=5000)


def test_edit_folder_updates_config(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Изменение папки сохраняет новый label и folder_id."""
    folder = make_folder(tmp_path)
    env = make_env(qtbot, tmp_path, folder=folder)
    env.window.table.selectRow(0)
    updated = make_folder(tmp_path)
    updated.label = "Новый мир"
    FakeFolderDialog.result_folder = updated
    monkeypatch.setattr("ui.main_window.FolderDialog", FakeFolderDialog)

    env.window.edit_button.click()

    qtbot.waitUntil(
        lambda: env.config.get_folder(FOLDER_ID).label == "Новый мир",  # type: ignore[union-attr]
        timeout=5000,
    )
    assert FakeFolderDialog.last_folder is folder


def test_remove_folder(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Удаление убирает папку из Syncthing и конфигурации."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    env.window.remove_button.click()

    qtbot.waitUntil(lambda: env.config.get_folder(FOLDER_ID) is None, timeout=5000)
    assert env.client.removed == [FOLDER_ID]
    qtbot.waitUntil(lambda: env.window.table.rowCount() == 0, timeout=5000)
    qtbot.waitUntil(
        lambda: "удалена" in env.window.status_label.text(),
        timeout=5000,
    )


def test_remove_folder_cancelled(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена подтверждения оставляет папку на месте."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: False)

    env.window.remove_button.click()

    assert env.config.get_folder(FOLDER_ID) is not None
    assert env.client.removed == []


def test_mode_column_shows_mode(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Режим папки виден в таблице."""
    folder = make_folder(tmp_path)
    folder.mode = FolderMode.SEND_ONLY
    env = make_env(qtbot, tmp_path, folder=folder)

    assert env.window.table.item(0, 5).text() == "Только отправка"


def test_set_folder_mode_updates_config_and_syncthing(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Смена режима сохраняется и применяется к Syncthing."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    env.window.set_folder_mode(FolderMode.SEND_ONLY)

    qtbot.waitUntil(
        lambda: env.config.get_folder(FOLDER_ID).mode is FolderMode.SEND_ONLY,  # type: ignore[union-attr]
        timeout=5000,
    )
    assert env.client.folders[FOLDER_ID][2] is FolderType.SEND_ONLY
    qtbot.waitUntil(
        lambda: env.window.table.item(0, 5).text() == "Только отправка",
        timeout=5000,
    )


def test_set_folder_mode_cancelled(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена подтверждения не меняет режим."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: False)

    env.window.set_folder_mode(FolderMode.RECEIVE_ONLY)

    assert env.config.get_folder(FOLDER_ID).mode is FolderMode.SEND_RECEIVE  # type: ignore[union-attr]


def test_override_sends_local_changes(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка отправки вызывает override для sendonly."""
    folder = make_folder(tmp_path)
    folder.mode = FolderMode.SEND_ONLY
    env = make_env(qtbot, tmp_path, folder=folder)
    env.window.table.selectRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    env.window.override_folder()

    qtbot.waitUntil(lambda: env.client.overridden == [FOLDER_ID], timeout=5000)
    qtbot.waitUntil(
        lambda: "отправлены" in env.window.status_label.text(),
        timeout=5000,
    )


def test_revert_discards_local_changes(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка отмены вызывает revert для receiveonly."""
    folder = make_folder(tmp_path)
    folder.mode = FolderMode.RECEIVE_ONLY
    env = make_env(qtbot, tmp_path, folder=folder)
    env.window.table.selectRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    env.window.revert_folder()

    qtbot.waitUntil(lambda: env.client.reverted == [FOLDER_ID], timeout=5000)
    qtbot.waitUntil(
        lambda: "отменены" in env.window.status_label.text(),
        timeout=5000,
    )


def test_override_ignored_for_other_mode(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """В двусторонней папке отправка локальных изменений недоступна."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)

    env.window.override_folder()

    assert env.client.overridden == []


def test_language_switch_rebuilds_interface(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Смена языка сразу перестраивает подписи без перезапуска."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    assert env.window.add_button.text() == "Добавить папку"

    env.window.open_settings_drawer()
    drawer = env.window.drawer
    index = drawer.form.language_combo.findData("en")
    drawer.form.language_combo.setCurrentIndex(index)
    drawer.save()

    qtbot.waitUntil(lambda: env.window.add_button.text() == "Add folder", timeout=5000)
    assert get_locale() == "en"
    assert env.window.table.horizontalHeaderItem(0).text() == "Name"
    assert env.window.nav_folders.text() == "Folders"


def test_status_refresh(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Состояние Syncthing попадает в колонку и обновляется по кнопке."""
    folder = make_folder(tmp_path)
    client = FakeSyncthing()
    client.statuses[FOLDER_ID] = FolderStatus(FOLDER_ID, "syncing", 0, 0)
    env = make_env(qtbot, tmp_path, folder=folder, client=client)

    qtbot.waitUntil(
        lambda: env.window.table.item(0, 4).text() == "Синхронизация…",
        timeout=5000,
    )

    client.statuses[FOLDER_ID] = FolderStatus(FOLDER_ID, "idle", 0, 0)
    qtbot.waitUntil(lambda: not env.window._status_task, timeout=5000)  # type: ignore[attr-defined]
    env.window.refresh_button.click()

    qtbot.waitUntil(
        lambda: env.window.table.item(0, 4).text() == "Синхронизировано",
        timeout=5000,
    )


def test_status_error_is_shown(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Недоступный Syncthing показывается предупреждением и статусом."""
    client = FakeSyncthing()
    client.error = "нет связи"
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path), client=client)

    qtbot.waitUntil(
        lambda: env.window.notifications.count() == 1,
        timeout=5000,
    )
    assert "нет связи" in env.window.status_label.text()


def test_selection_fills_checks_and_actions(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Выбор папки показывает проверки и действия её плагинов."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)

    assert env.window.checks_list.count() == 1
    assert env.window.checks_list.item(0).text() == "Демо: Состояние"
    assert env.window.actions_list.item(0).text() == "Демо: Запустить"
    assert env.window.run_checks_button.isEnabled()
    assert not env.window.run_action_button.isEnabled()


def test_folder_tabs_show_plugins_and_peers(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Нижняя область содержит вкладки и данные выбранной папки."""
    env = make_env(qtbot, tmp_path)
    env.config.upsert_folder(make_folder(tmp_path, peers=(env.trusted.login,)))
    env.window.refresh_folders()
    env.window.table.selectRow(0)

    assert env.window.folder_tabs.count() == 6
    assert env.window.folder_tabs.tabText(0) == tr("ui.checks.title")
    assert env.window.folder_tabs.tabText(1) == tr("ui.folder_tabs.action")
    assert env.window.folder_tabs.tabText(3) == tr("ui.folder_tabs.versions")
    assert env.window.folder_plugins_panel.list.count() == 1
    assert env.window.folder_plugins_panel.list.item(0).text().startswith("Демо")
    assert env.window.peers_tab.table.rowCount() == 1
    assert env.window.peers_tab.table.item(0, 0).text() == "PC-A"


def test_notifications_page_shows_count_and_clears(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Уведомления собираются на отдельной вкладке и не перекрывают окно."""
    env = make_env(qtbot, tmp_path)

    env.window._notify_error("сломалось")  # type: ignore[attr-defined]

    assert env.window.notifications.count() == 1
    assert env.window.nav_notifications.text().endswith("(1)")
    env.window.show_section("notifications")
    assert env.window.stack.currentWidget() is env.window.notifications_page
    assert env.window.notifications._banners[0].message_label.text() == "сломалось"

    env.window.notifications_clear_button.click()

    assert env.window.notifications.count() == 0
    assert env.window.nav_notifications.text() == tr("ui.main.nav_notifications")


def test_peer_removal_clears_folder_links(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Удаление пира на вкладке «Пиры» убирает его из папок."""
    env = make_env(qtbot, tmp_path)
    env.config.upsert_folder(make_folder(tmp_path, peers=(env.trusted.login,)))
    env.window.refresh_folders()
    monkeypatch.setattr("ui.peers_dialog.confirm", lambda *args, **kwargs: True)
    panel = env.window.peers_panel
    for row in range(panel.table.rowCount()):
        item = panel.table.item(row, 1)
        if item is not None and item.text() == env.trusted.login:
            panel.table.selectRow(row)
            break
    panel.remove_button.click()

    qtbot.waitUntil(lambda: env.store.get(env.trusted.login) is None, timeout=5000)
    qtbot.waitUntil(lambda: env.config.folders[0].peers == (), timeout=5000)


def test_run_checks_ok(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Успешные проверки показываются в результатах."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)

    env.window.run_checks_button.click()

    qtbot.waitUntil(lambda: env.window.results_list.count() == 1, timeout=5000)
    assert env.window.results_list.item(0).text().startswith("✓")
    assert env.window.status_label.text() == "Все проверки пройдены"
    assert env.plugin.checks_run == 1


def test_run_checks_failure(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Проваленная проверка показывает сообщение и счётчик."""
    env = make_env(
        qtbot,
        tmp_path,
        plugin=DemoPlugin(check_ok=False),
        folder=make_folder(tmp_path),
    )
    env.window.table.selectRow(0)

    env.window.run_checks_button.click()

    qtbot.waitUntil(lambda: env.window.results_list.count() == 1, timeout=5000)
    text = env.window.results_list.item(0).text()
    assert text.startswith("✗")
    assert "не готово" in text
    assert "Не пройдено проверок: 1" in env.window.status_label.text()


def test_run_action(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Действие выполняется после подтверждения и показывает результат."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)
    env.window.actions_list.setCurrentRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    env.window.run_action_button.click()

    qtbot.waitUntil(lambda: env.plugin.actions_run == [FOLDER_ID], timeout=5000)
    qtbot.waitUntil(
        lambda: "сделано" in env.window.status_label.text(),
        timeout=5000,
    )


def test_run_action_blocked_by_checks(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Запрет действия показывает причины из проверок."""
    env = make_env(
        qtbot,
        tmp_path,
        plugin=BlockedPlugin(),
        folder=make_folder(tmp_path),
    )
    env.window.table.selectRow(0)
    env.window.actions_list.setCurrentRow(0)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    env.window.run_action_button.click()

    qtbot.waitUntil(lambda: env.window.notifications.count() == 1, timeout=5000)
    assert "нет файла" in env.window.status_label.text()
    assert "Действие не выполнено" in env.window.status_label.text()


def test_scan_folder(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Кнопка пересканирования вызывает Syncthing."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)

    env.window.scan_button.click()

    qtbot.waitUntil(lambda: env.client.scanned == [FOLDER_ID], timeout=5000)
    qtbot.waitUntil(
        lambda: env.window.status_label.text() == "Пересканирование запущено.",
        timeout=5000,
    )


def test_log_receives_records(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Записи logging попадают в журнал окна."""
    env = make_env(qtbot, tmp_path)

    logging.getLogger("syncmachine.test").warning("тестовая запись")

    qtbot.waitUntil(
        lambda: "тестовая запись" in env.window.log_view.toPlainText(),
        timeout=5000,
    )


def test_log_tail_is_loaded(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Старые строки app.log показываются при открытии окна."""
    log_path = app_home / "logs" / "app.log"
    log_path.parent.mkdir(parents=True)
    log_path.write_text("старая строка\n", encoding="utf-8")

    env = make_env(qtbot, tmp_path)

    assert "старая строка" in env.window.log_view.toPlainText()


def test_open_missing_log(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Отсутствующий файл журнала даёт понятное сообщение."""
    env = make_env(qtbot, tmp_path)

    env.window.open_log_button.click()

    assert "Не удалось открыть журнал" in env.window.status_label.text()


def test_peers_page_manages_trust(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Доверие пиру выдаётся прямо на странице «Пиры»."""
    env = make_env(qtbot, tmp_path)
    env.window.show_section("peers")
    panel = env.window.peers_panel

    logins = [panel.table.item(row, 1).text() for row in range(panel.table.rowCount())]
    row = logins.index(env.pending.login)
    panel.table.selectRow(row)

    panel.trust_button.click()

    qtbot.waitUntil(
        lambda: any(
            peer.login == env.pending.login and peer.status is PeerStatus.TRUSTED
            for peer in env.store.peers()
        ),
        timeout=5000,
    )
    qtbot.waitUntil(lambda: "_syncmeta" in env.client.folders, timeout=5000)
    assert DEVICE_A in env.client.folders["_syncmeta"][3]
    assert DEVICE_B in env.client.folders["_syncmeta"][3]


def test_peers_page_shows_network_state(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Страница «Пиры» отмечает, кто из доверенных пиров в сети."""
    fake = FakeSyncthing()
    fake.connections_data = {DEVICE_A: True}
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path), client=fake)

    qtbot.waitUntil(
        lambda: env.window.peers_panel.table.rowCount() == 2,
        timeout=5000,
    )
    panel = env.window.peers_panel
    logins = [panel.table.item(row, 1).text() for row in range(panel.table.rowCount())]
    row = logins.index(env.trusted.login)

    qtbot.waitUntil(
        lambda: panel.table.item(row, 5).text() == "в сети",
        timeout=5000,
    )
    assert panel.table.item(row, 5).text() == "в сети"


def test_sync_overview_guides_without_folders(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Без папок сводка предлагает добавить первую."""
    env = make_env(qtbot, tmp_path)

    assert env.window.sync_overview.title_label.text() == "Пока нет папок"
    assert env.window.sync_overview.action_button.text() == "Добавить папку"


def test_sync_overview_reports_transfer(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Во время обмена сводка показывает остаток и число пиров."""
    fake = FakeSyncthing()
    fake.statuses[FOLDER_ID] = FolderStatus(FOLDER_ID, "syncing", 2048, 4096)
    fake.connections_data = {DEVICE_A: True}
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path), client=fake)

    qtbot.waitUntil(
        lambda: "Синхронизация идёт" in env.window.sync_overview.title_label.text(),
        timeout=5000,
    )
    detail = env.window.sync_overview.detail_label.text()
    assert "2.0 КБ" in detail
    assert "1 из 1" in detail


def test_sync_notifications_follow_transitions(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Начало и завершение обмена показываются уведомлениями."""
    fake = FakeSyncthing()
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path), client=fake)
    qtbot.waitUntil(lambda: env.window._last_status_at is not None, timeout=5000)
    assert env.window.notifications.count() == 0

    fake.statuses[FOLDER_ID] = FolderStatus(FOLDER_ID, "syncing", 100, 200)
    env.window.refresh_statuses()
    qtbot.waitUntil(lambda: env.window.notifications.count() >= 1, timeout=5000)

    fake.statuses[FOLDER_ID] = FolderStatus(FOLDER_ID, "idle", 0, 200)
    env.window.refresh_statuses()
    qtbot.waitUntil(lambda: env.window.notifications.count() >= 2, timeout=5000)


def test_sync_notifications_can_be_disabled(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Настройка отключает уведомления о ходе обмена."""
    fake = FakeSyncthing()
    env = make_env(
        qtbot,
        tmp_path,
        folder=make_folder(tmp_path),
        client=fake,
        config=AppConfig(sync_notifications=False),
    )
    qtbot.waitUntil(lambda: env.window._last_status_at is not None, timeout=5000)

    fake.statuses[FOLDER_ID] = FolderStatus(FOLDER_ID, "syncing", 100, 200)
    env.window.refresh_statuses()
    qtbot.waitUntil(lambda: env.window._sync_active, timeout=5000)

    assert env.window.notifications.count() == 0


def test_drawer_save_reloads_client(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Сохранение в правой панели пересоздаёт клиент Syncthing."""
    store = PeerStore(tmp_path / "peer_store.json")
    config = AppConfig()
    created: list[SyncthingConfig] = []
    fake = FakeSyncthing()

    def factory(syncthing: SyncthingConfig) -> FakeSyncthing:
        created.append(syncthing)
        return fake

    window = MainWindow(
        config,
        store,
        [],
        generate_identity(),
        client_factory=factory,
        config_path=tmp_path / "config.json",
        refresh_interval_ms=0,
    )
    qtbot.addWidget(window)
    window.open_settings_drawer()
    window.drawer.form.url_edit.setText("http://127.0.0.1:9999")

    with qtbot.waitSignal(window.drawer.saved, timeout=2000):
        window.drawer.save()

    assert created[-1].url == "http://127.0.0.1:9999"


def test_buttons_disabled_without_selection(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Без выбранной строки кнопки редактирования и удаления выключены."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.clearSelection()

    assert not env.window.edit_button.isEnabled()
    assert not env.window.remove_button.isEnabled()
    assert not env.window.run_checks_button.isEnabled()


def test_placeholder_items_are_not_selectable(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Заглушки в списках не выбираются."""
    env = make_env(qtbot, tmp_path)

    item = env.window.checks_list.item(0)

    assert item.text() == "Выберите папку в списке."
    assert not item.flags() & Qt.ItemFlag.ItemIsEnabled


def test_reconcile_startup_applies_config(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Стартовое согласование создаёт папку и _syncmeta."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))

    env.window.reconcile_startup()

    qtbot.waitUntil(lambda: not env.window._busy, timeout=5000)  # type: ignore[attr-defined]
    assert FOLDER_ID in env.client.folders
    assert "_syncmeta" in env.client.folders
    assert env.window.status_label.text() == "Настройки применены к Syncthing."


def test_plugin_failures_are_reported(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Ошибки плагинов показываются уведомлениями."""
    env = make_env(qtbot, tmp_path)

    env.window.report_plugin_failures([PluginFailure("broken", "не загрузился")])

    assert env.window.notifications.count() == 1
    assert "broken" in env.window.notifications._banners[0].title_label.text()


def add_second_folder(env: Env, tmp_path: Path) -> FolderConfig:
    """Добавляет вторую папку для проверки фильтров."""
    folder = replace(
        make_folder(tmp_path),
        folder_id="2" * 32,
        label="Архив",
        path=str(tmp_path / "archive"),
    )
    env.config.upsert_folder(folder)
    env.window.refresh_folders()
    return folder


def test_folder_search_filters_rows(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Поиск оставляет только подходящие по названию или пути папки."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    add_second_folder(env, tmp_path)
    assert env.window.table.rowCount() == 2

    env.window.search_edit.setText("архив")

    assert env.window.table.rowCount() == 1
    assert env.window.table.item(0, 0).text() == "Архив"
    assert env.window.status_label.text() == ""

    env.window.search_edit.setText("нет такой")

    assert env.window.table.rowCount() == 0
    assert env.window.status_label.text() == "Нет папок, подходящих под фильтр."


def test_folder_status_filter_and_sort(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Фильтр по состоянию и сортировка работают по кэшу статусов."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    second = add_second_folder(env, tmp_path)
    qtbot.waitUntil(lambda: not env.window._status_task, timeout=5000)  # type: ignore[attr-defined]

    env.window._status_cache[FOLDER_ID] = ("Синхронизировано", "", "up_to_date")  # type: ignore[attr-defined]
    env.window._status_cache[second.folder_id] = ("Ошибка", "", "error")  # type: ignore[attr-defined]
    env.window.refresh_folders()

    env.window.status_filter_combo.setCurrentIndex(env.window.status_filter_combo.findData("error"))

    assert env.window.table.rowCount() == 1
    assert env.window.table.item(0, 0).text() == "Архив"

    env.window.status_filter_combo.setCurrentIndex(env.window.status_filter_combo.findData("all"))
    env.window.sort_combo.setCurrentIndex(env.window.sort_combo.findData("label_desc"))

    assert env.window.table.item(0, 0).text() == "Мир"
    assert env.window.table.item(1, 0).text() == "Архив"


def test_stats_chips_and_navigation(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Счётчики и боковая навигация отражают состояние приложения."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))

    assert "1" in env.window.folders_chip.text()
    assert "1" in env.window.plugins_chip.text()

    env.window.show_section("log")
    assert env.window.stack.currentIndex() == 3
    assert env.config.last_section == "log"

    env.window.show_section("plugins")
    assert env.window.stack.currentIndex() == 2
    assert env.window.plugin_view.count() == 1


def test_copy_selected_path(qtbot: QtBot, tmp_path: Path, app_home: Path) -> None:
    """Контекстное действие копирует путь выбранной папки."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.table.selectRow(0)

    env.window.copy_selected_path()

    assert QApplication.clipboard().text() == str(tmp_path / "world")
    assert env.window.status_label.text() == "Путь скопирован в буфер обмена."


def test_log_search_filter_and_pause(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Журнал фильтруется по уровню и поиску, пауза останавливает вывод."""
    env = make_env(qtbot, tmp_path)
    logger = logging.getLogger("syncmachine.test.ui")
    logger.info("альфа")
    logger.warning("бета")
    logger.error("гамма")
    qtbot.waitUntil(lambda: "гамма" in env.window.log_view.toPlainText(), timeout=5000)

    env.window.log_search_edit.setText("бета")

    text = env.window.log_view.toPlainText()
    assert "бета" in text
    assert "альфа" not in text

    env.window.log_search_edit.clear()
    env.window.log_level_combo.setCurrentIndex(env.window.log_level_combo.findData("error"))

    text = env.window.log_view.toPlainText()
    assert "гамма" in text
    assert "альфа" not in text

    env.window._toggle_log_pause()  # type: ignore[attr-defined]
    logger.error("дельта")
    assert "дельта" not in env.window.log_view.toPlainText()

    env.window._toggle_log_pause()  # type: ignore[attr-defined]
    assert "дельта" in env.window.log_view.toPlainText()


def test_theme_applies_and_geometry_is_saved(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Тема применяется глобально, а геометрия сохраняется при закрытии."""
    env = make_env(qtbot, tmp_path)
    env.window._config.theme = "light"  # type: ignore[attr-defined]
    env.window._config.accent = "#123456"  # type: ignore[attr-defined]
    env.window._apply_theme()  # type: ignore[attr-defined]

    stylesheet = QApplication.instance().styleSheet()
    assert "#123456" in stylesheet

    env.window.show_section("log")
    env.window.close()

    saved = load_config(tmp_path / "config.json")
    assert saved.theme == "light"
    assert saved.accent == "#123456"
    assert saved.last_section == "log"
    assert saved.window_geometry


def test_settings_drawer_updates_window(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Сохранение в выдвижной панели применяет тему и пишет конфиг."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))

    env.window.open_settings_drawer()
    assert env.window.drawer.is_open

    env.window.drawer.form.theme_combo.setCurrentIndex(
        env.window.drawer.form.theme_combo.findData("olive")
    )
    env.window.drawer.form.set_accent("#abcdef")
    env.window.drawer.save()

    qtbot.waitUntil(lambda: not env.window.drawer.is_open, timeout=2000)
    assert env.window._config.theme == "olive"  # type: ignore[attr-defined]
    assert "#abcdef" in QApplication.instance().styleSheet()
    assert load_config(tmp_path / "config.json").theme == "olive"


def test_shortcut_focuses_folder_search(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Ctrl+F переключает на папки и ставит фокус в поиск."""
    env = make_env(qtbot, tmp_path)
    env.window.show_section("log")
    env.window.search_edit.setText("мир")

    shortcut = next(
        item
        for item in env.window._shortcuts  # type: ignore[attr-defined]
        if item.key().toString() == "Ctrl+F"
    )
    shortcut.activated.emit()

    assert env.window.stack.currentIndex() == 0
    assert env.window.search_edit.selectedText() == "мир"


PLUGIN_SOURCE = """
from core.plugin_base import FieldSpec, FolderPlugin


class Demo(FolderPlugin):
    plugin_id = "demo"
    title = "Демо"

    def folder_schema(self):
        return (FieldSpec("mode", "Режим"),)


PLUGIN = Demo()
"""


def make_registry(tmp_path: Path) -> PluginRegistry:
    """Реестр с одним установленным плагином и манифестом."""
    plugins_dir = tmp_path / "plugins"
    package = plugins_dir / "demo"
    package.mkdir(parents=True)
    (package / "plugin.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
    (package / "plugin.json").write_text(
        json.dumps(
            {"plugin_id": "demo", "title": "Демо", "version": "1.0.0"},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    registry = PluginRegistry(plugins_dir)
    registry.discover()
    return registry


def make_registry_window(
    qtbot: QtBot,
    tmp_path: Path,
    registry: PluginRegistry,
    trust: PublisherTrustStore,
) -> MainWindow:
    """Окно, подключённое к реальному реестру плагинов."""
    window = MainWindow(
        AppConfig(),
        PeerStore(tmp_path / "peer_store.json"),
        [],
        generate_identity(),
        client_factory=lambda _config: FakeSyncthing(),
        plugin_registry=registry,
        plugin_trust_store=trust,
        config_path=tmp_path / "config.json",
        refresh_interval_ms=0,
    )
    qtbot.addWidget(window)
    return window


def test_plugin_manager_shows_registry_state(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Страница плагинов отражает установленные и отключённые плагины."""
    registry = make_registry(tmp_path)
    window = make_registry_window(
        qtbot,
        tmp_path,
        registry,
        PublisherTrustStore(tmp_path / "trust.json"),
    )

    window.show_section("plugins")

    assert window.plugin_view.count() == 1
    assert "1" in window.plugins_installed_chip.text()
    assert window.plugin_view.currentItem() is None

    registry.set_enabled("demo", False)
    window._apply_plugin_state()  # type: ignore[attr-defined]

    assert "0" in window.plugins_installed_chip.text()
    assert "1" in window.plugins_disabled_chip.text()
    assert "Демо" in window.disabled_plugin_view.item(0).text()

    registry.set_enabled("demo", True)
    window._apply_plugin_state()  # type: ignore[attr-defined]

    assert "1" in window.plugins_installed_chip.text()
    assert "0" in window.plugins_disabled_chip.text()
    assert window.disabled_plugin_view.item(0).text()


def test_plugin_manager_installs_trusted_zip(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Доверенный подписанный архив попадает в карантин без вопросов."""
    spec = make_plugin_zip(tmp_path, sign=True)
    assert spec.fingerprint is not None
    assert spec.public_key is not None
    trust = PublisherTrustStore(tmp_path / "trust.json")
    trust.trust(spec.fingerprint, spec.public_key, "Tester")
    registry = PluginRegistry(tmp_path / "plugins")
    registry.discover()
    window = make_registry_window(qtbot, tmp_path, registry, trust)
    monkeypatch.setattr("ui.main_window.confirm", lambda *args, **kwargs: True)

    window.show_section("plugins")
    window.install_plugin_from_zip(spec.path)

    qtbot.waitUntil(lambda: len(window._quarantine_packages) == 1, timeout=5000)  # type: ignore[attr-defined]
    assert "1" in window.plugins_quarantine_chip.text()
    assert window.quarantine_view.currentItem() is not None

    window.discard_selected_package()

    qtbot.waitUntil(lambda: not window._quarantine_packages, timeout=5000)  # type: ignore[attr-defined]
    assert "0" in window.plugins_quarantine_chip.text()


def test_pending_device_can_be_accepted(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Ожидающее устройство принимается и исчезает из запросов."""
    env = make_env(qtbot, tmp_path)
    env.client.pending_devices_data[DEVICE_B] = PendingDevice(
        device_id=DEVICE_B,
        name="PC-B",
        address="10.0.0.3:22000",
        seen_at="2026-01-01T00:00:00Z",
    )

    env.window.refresh_statuses()

    qtbot.waitUntil(lambda: env.window.requests_list.count() == 1, timeout=5000)
    assert env.window.requests_group.isHidden() is False
    env.window.requests_list.setCurrentRow(0)
    env.window.accept_request()

    qtbot.waitUntil(lambda: DEVICE_B in env.client.devices, timeout=5000)
    qtbot.waitUntil(lambda: not env.client.pending_devices_data, timeout=5000)


def test_global_pause_toggles_activity_page(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Кнопка паузы на странице синхронизации останавливает обмен."""
    env = make_env(qtbot, tmp_path)
    env.window.show_section("activity")

    assert env.window.stack.currentIndex() == 4
    with qtbot.waitSignal(
        env.window.activity_panel.toggle_global_pause,
        timeout=2000,
    ):
        qtbot.mouseClick(
            env.window.activity_panel.pause_button,
            Qt.MouseButton.LeftButton,
        )

    qtbot.waitUntil(lambda: env.client.global_paused is True, timeout=5000)
    qtbot.waitUntil(lambda: env.window._paused is True, timeout=5000)  # type: ignore[attr-defined]


def test_folder_pause_is_persisted(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Пауза отдельной папки уходит в Syncthing и сохраняется в конфигурации."""
    env = make_env(qtbot, tmp_path, folder=make_folder(tmp_path))
    env.window.refresh_statuses()

    env.window.set_folder_paused(FOLDER_ID, True)

    qtbot.waitUntil(
        lambda: env.client.folder_pauses.get(FOLDER_ID) is True,
        timeout=5000,
    )
    qtbot.waitUntil(
        lambda: env.config.get_folder(FOLDER_ID).paused is True,
        timeout=5000,
    )
    qtbot.waitUntil(lambda: (tmp_path / "config.json").is_file(), timeout=5000)
    saved = load_config(tmp_path / "config.json")
    assert saved.get_folder(FOLDER_ID).paused is True


def test_incoming_folder_opens_configure_dialog(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Принятие предложенной папки открывает диалог с её настоящим id."""
    env = make_env(qtbot, tmp_path)
    env.client.pending_folders_data["cpkn4-57ysy"] = PendingFolder(
        folder_id="cpkn4-57ysy",
        label="Мир",
        offers=(FolderOffer(DEVICE_B, "Мир", "2026-01-01T00:00:00Z"),),
    )
    env.window.refresh_statuses()
    qtbot.waitUntil(lambda: env.window.requests_list.count() == 1, timeout=5000)

    captured: dict[str, object] = {}

    class Dialog:
        def __init__(self, *args: object, **kwargs: object) -> None:
            captured.update(kwargs)
            self.folder = None

        def exec(self) -> QDialog.DialogCode:
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr("ui.main_window.FolderDialog", Dialog)
    env.window.requests_list.setCurrentRow(0)
    env.window.accept_request()

    assert captured["folder_id"] == "cpkn4-57ysy"
    assert captured["initial_label"] == "Мир"
    assert captured["remote_devices"] == (DEVICE_B,)


def test_log_decorates_folder_and_peer_ids(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Журнал показывает названия папок и имена пиров рядом с их ID."""
    folder = make_folder(tmp_path)
    env = make_env(qtbot, tmp_path, folder=folder)

    env.window._append_log(  # type: ignore[attr-defined]
        f"folder {folder.folder_id} device {DEVICE_A} login {env.trusted.login}"
    )

    text = env.window.log_view.toPlainText()
    assert f"{folder.label} ({folder.folder_id})" in text
    assert f"PC-A ({DEVICE_A})" in text
    assert f"PC-A ({env.trusted.login})" in text


def test_settings_button_toggles_drawer(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Повторное нажатие «Настройки» закрывает панель."""
    env = make_env(qtbot, tmp_path)

    env.window.nav_settings.click()
    assert env.window.drawer.is_open

    env.window.nav_settings.click()
    qtbot.waitUntil(lambda: not env.window.drawer.is_open, timeout=2000)
    assert env.window.drawer.isHidden() or not env.window.drawer.is_open


def test_pending_device_of_known_peer_can_be_trusted(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Запрос известного пира показывает имя и выдаёт доверие при принятии."""
    env = make_env(qtbot, tmp_path)
    env.client.pending_devices_data[DEVICE_B] = PendingDevice(
        device_id=DEVICE_B,
        name="PC-B",
        address="10.0.0.3:22000",
        seen_at="2026-01-01T00:00:00Z",
    )

    env.window.refresh_statuses()
    qtbot.waitUntil(lambda: env.window.requests_list.count() == 1, timeout=5000)
    item = env.window.requests_list.item(0)
    assert env.pending.hostname in item.text()
    assert env.pending.login in item.text()
    env.window.requests_list.setCurrentRow(0)
    assert env.window.request_accept_button.text() == tr("ui.main.request_accept_trust")

    env.window.accept_request()

    qtbot.waitUntil(
        lambda: (
            DEVICE_B in env.client.devices
            and env.store.get(env.pending.login) is not None
            and env.store.get(env.pending.login).status is PeerStatus.TRUSTED
        ),
        timeout=5000,
    )


def test_managed_startup_waits_for_readiness(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """При старте показывается ожидание, а ошибка не появляется сразу."""
    manager = FakeManager(running=True, ready=True)
    env = make_env(qtbot, tmp_path, manager=manager)

    env.window.begin_managed_startup()

    assert env.window._connection_state == "starting"
    assert env.window.connection_label.text() == tr("ui.main.connection_starting")
    assert env.window.notifications.count() == 0
    assert manager.started == 0

    qtbot.waitUntil(lambda: env.window._connection_state == "online", timeout=5000)
    assert env.window.connection_label.text() == tr("ui.main.connection_online")
    assert env.window.notifications.count() == 0


def test_managed_startup_reports_exited_process(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Завершившийся процесс Syncthing даёт понятную ошибку запуска."""
    manager = FakeManager(running=False, ready=False)
    env = make_env(qtbot, tmp_path, manager=manager)

    env.window.begin_managed_startup()

    qtbot.waitUntil(lambda: env.window._connection_state == "offline", timeout=5000)
    assert env.window.notifications.count() == 1
    assert env.window.notifications._banners[0].title_label.text() == tr("ui.common.error")
    assert env.window.notifications._banners[0].message_label.text() == tr(
        "ui.main.startup_process_exited"
    )


def test_service_buttons_start_and_stop_manager(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Кнопки запускают и останавливают управляемую службу Syncthing."""
    manager = FakeManager(running=False, ready=True)
    env = make_env(qtbot, tmp_path, manager=manager)
    env.window._set_connection("offline")

    assert env.window.service_start_button.isEnabled()
    assert not env.window.service_stop_button.isEnabled()

    env.window.start_service()

    qtbot.waitUntil(lambda: manager.started == 1, timeout=5000)
    qtbot.waitUntil(lambda: env.window._connection_state == "online", timeout=5000)

    env.window.stop_service()

    qtbot.waitUntil(lambda: manager.stopped == 1, timeout=5000)
    qtbot.waitUntil(lambda: env.window._connection_state == "offline", timeout=5000)


def test_service_buttons_hidden_without_manager(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Без управляемого Syncthing кнопки службы не показываются."""
    env = make_env(qtbot, tmp_path)

    assert env.window.service_start_button.isHidden()
    assert env.window.service_stop_button.isHidden()


def test_close_mode_tray_hides_without_stopping(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """В режиме трея окно скрывается, а служба продолжает работать."""
    manager = FakeManager(running=True, ready=True)
    env = make_env(
        qtbot,
        tmp_path,
        manager=manager,
        config=AppConfig(close_mode="tray"),
    )
    tray = FakeTray()
    env.window._tray = tray  # type: ignore[assignment]
    env.window.show()

    env.window.close()

    assert env.window.isHidden()
    assert tray.hidden is False
    assert len(tray.messages) == 1
    assert manager.stopped == 0


def test_close_mode_quit_stops_manager(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """В режиме полного закрытия служба останавливается."""
    manager = FakeManager(running=True, ready=True)
    env = make_env(
        qtbot,
        tmp_path,
        manager=manager,
        config=AppConfig(close_mode="quit"),
    )
    tray = FakeTray()
    env.window._tray = tray  # type: ignore[assignment]
    env.window.show()

    env.window.close()

    assert manager.stopped == 1
    assert tray.hidden is True


def test_close_mode_ask_can_hide_to_tray(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ответ «свернуть в трей» скрывает окно и не останавливает службу."""
    manager = FakeManager(running=True, ready=True)
    env = make_env(
        qtbot,
        tmp_path,
        manager=manager,
        config=AppConfig(close_mode="ask"),
    )
    tray = FakeTray()
    env.window._tray = tray  # type: ignore[assignment]
    env.window.show()
    monkeypatch.setattr(env.window, "_ask_close_action", lambda: "tray")

    env.window.close()

    assert env.window.isHidden()
    assert manager.stopped == 0


def test_close_mode_ask_can_quit(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ответ «закрыть приложение» останавливает службу."""
    manager = FakeManager(running=True, ready=True)
    env = make_env(
        qtbot,
        tmp_path,
        manager=manager,
        config=AppConfig(close_mode="ask"),
    )
    env.window._tray = FakeTray()  # type: ignore[assignment]
    env.window.show()
    monkeypatch.setattr(env.window, "_ask_close_action", lambda: "quit")

    env.window.close()

    assert manager.stopped == 1


def test_close_mode_ask_cancel_keeps_running(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена в вопросе о закрытии оставляет окно и службу как есть."""
    manager = FakeManager(running=True, ready=True)
    env = make_env(
        qtbot,
        tmp_path,
        manager=manager,
        config=AppConfig(close_mode="ask"),
    )
    env.window._tray = FakeTray()  # type: ignore[assignment]
    env.window.show()
    monkeypatch.setattr(env.window, "_ask_close_action", lambda: "cancel")

    env.window.close()

    assert not env.window.isHidden()
    assert manager.stopped == 0


def test_activity_timer_refreshes_while_visible(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Открытый раздел синхронизации обновляется автоматически."""
    env = make_env(qtbot, tmp_path, activity_refresh_interval_ms=30)
    calls: list[bool] = []
    monkeypatch.setattr(env.window, "refresh_statuses", lambda: calls.append(True))
    assert not env.window._activity_timer.isActive()

    env.window.show_section("activity")

    qtbot.waitUntil(lambda: len(calls) >= 1, timeout=2000)
    assert env.window._activity_timer.isActive()

    env.window.show_section("folders")

    assert not env.window._activity_timer.isActive()


def test_activity_refresh_interval_is_at_most_two_seconds(
    qtbot: QtBot,
    tmp_path: Path,
    app_home: Path,
) -> None:
    """Период автообновления синхронизации не превышает двух секунд."""
    env = make_env(qtbot, tmp_path)

    assert env.window._activity_timer.interval() == 2000
