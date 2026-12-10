"""Тесты диалога папки и динамических полей плагинов (шаг 12)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QLineEdit, QSpinBox
from pytestqt.qtbot import QtBot

from core.config import FolderConfig, FolderMode, VersioningConfig, VersioningMode
from core.errors import ConfigError, PluginError
from core.identity import generate_identity
from core.peer_store import Peer, PeerStore
from core.plugin_base import FieldKind, FieldSpec, FolderPlugin
from plugins.minecraft.plugin import MinecraftPlugin
from ui.folder_dialog import FolderDialog

FOLDER_ID = "1" * 32
DEVICE_A = "A" * 56
DEVICE_B = "B" * 56


class DemoPlugin(FolderPlugin):
    """Плагин со всеми видами полей."""

    plugin_id = "demo"
    title = "Демо"

    def folder_schema(self) -> Sequence[FieldSpec]:
        return (
            FieldSpec("title", "Название", required=True, default="Мир"),
            FieldSpec("script", "Скрипт", kind=FieldKind.PATH),
            FieldSpec("memory", "Память", kind=FieldKind.INTEGER, default=1024),
            FieldSpec("enabled", "Включено", kind=FieldKind.BOOLEAN, default=True),
            FieldSpec("note", "Заметка"),
        )

    def validate_settings(self, settings: Mapping[str, Any]) -> None:
        super().validate_settings(settings)
        if settings.get("title") == "bad":
            raise PluginError("Плохое название")


def make_peers(tmp_path: Path) -> tuple[list[Peer], Peer, Peer]:
    """Доверенный и ожидающий пиры."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted_identity = generate_identity()
    trusted = store.register(
        trusted_identity.login,
        trusted_identity.public_key,
        "PC-A",
        DEVICE_A,
    )
    trusted = store.trust(trusted.login)
    pending_identity = generate_identity()
    pending = store.register(
        pending_identity.login,
        pending_identity.public_key,
        "PC-B",
        DEVICE_B,
    )
    return store.peers(), trusted, pending


def plugin_item(dialog: FolderDialog, plugin_id: str):
    """Элемент списка плагинов."""
    for row in range(dialog.plugins_list.count()):
        item = dialog.plugins_list.item(row)
        if item is not None and item.data(Qt.ItemDataRole.UserRole) == plugin_id:
            return item
    raise AssertionError(f"нет плагина {plugin_id}")


def peer_item(dialog: FolderDialog, login: str):
    """Элемент списка пиров."""
    for row in range(dialog.peers_list.count()):
        item = dialog.peers_list.item(row)
        if item is not None and item.data(Qt.ItemDataRole.UserRole) == login:
            return item
    raise AssertionError(f"нет пира {login}")


def select_plugin(dialog: FolderDialog, plugin_id: str, checked: bool = True) -> None:
    """Включает или выключает плагин."""
    item = plugin_item(dialog, plugin_id)
    item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)


def make_folder(tmp_path: Path, trusted: Peer, **overrides: object) -> FolderConfig:
    """Папка с плагином Demo."""
    values: dict[str, object] = {
        "folder_id": FOLDER_ID,
        "label": "Сервер",
        "path": str(tmp_path / "server"),
        "peers": (trusted.login,),
        "plugins": ("demo",),
        "plugin_settings": {"demo": {"title": "Старый", "memory": 2048, "enabled": False}},
    }
    values.update(overrides)
    return FolderConfig(**values)  # type: ignore[arg-type]


def test_new_folder_prefills_and_builds(qtbot: QtBot, tmp_path: Path) -> None:
    """Новая папка получает путь, пиров и выбранный плагин."""
    peers, trusted, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText(str(tmp_path / "world"))
    peer_item(dialog, trusted.login).setCheckState(Qt.CheckState.Checked)
    select_plugin(dialog, "demo")

    folder = dialog.collect_folder()

    assert folder.folder_id != FOLDER_ID
    assert len(folder.folder_id) == 32
    assert folder.label == "Мир"
    assert folder.path == str(tmp_path / "world")
    assert folder.peers == (trusted.login,)
    assert folder.plugins == ("demo",)
    assert folder.plugin_settings["demo"]["title"] == "Мир"
    assert folder.plugin_settings["demo"]["memory"] == 1024
    assert folder.plugin_settings["demo"]["enabled"] is True
    assert "note" not in folder.plugin_settings["demo"]


def test_new_folder_mode_defaults_to_sendreceive(qtbot: QtBot, tmp_path: Path) -> None:
    """Новая папка создаётся двусторонней."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText(str(tmp_path / "world"))

    assert dialog.collect_folder().mode is FolderMode.SEND_RECEIVE


def test_edit_preserves_mode_and_allows_change(qtbot: QtBot, tmp_path: Path) -> None:
    """Режим читается из папки и сохраняется после изменения."""
    peers, trusted, _ = make_peers(tmp_path)
    folder = make_folder(tmp_path, trusted, mode=FolderMode.SEND_ONLY)
    dialog = FolderDialog([DemoPlugin()], peers, folder)
    qtbot.addWidget(dialog)

    assert dialog.mode_combo.currentData() == FolderMode.SEND_ONLY.value

    index = dialog.mode_combo.findData(FolderMode.RECEIVE_ONLY.value)
    dialog.mode_combo.setCurrentIndex(index)

    assert dialog.collect_folder().mode is FolderMode.RECEIVE_ONLY


def test_versioning_defaults_are_off(qtbot: QtBot, tmp_path: Path) -> None:
    """Новая папка не хранит предыдущие версии, пока это не включено."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText(str(tmp_path / "world"))

    folder = dialog.collect_folder()

    assert folder.versioning == VersioningConfig()
    assert not dialog.versioning_keep_spin.isEnabled()
    assert not dialog.versioning_max_age_spin.isEnabled()
    assert not dialog.versioning_cleanup_spin.isEnabled()


def test_versioning_controls_follow_mode(qtbot: QtBot, tmp_path: Path) -> None:
    """Каждый режим включает только свои числовые параметры."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)

    dialog.versioning_mode_combo.setCurrentIndex(
        dialog.versioning_mode_combo.findData(VersioningMode.TRASHCAN.value)
    )
    assert not dialog.versioning_keep_spin.isEnabled()
    assert not dialog.versioning_max_age_spin.isEnabled()
    assert dialog.versioning_cleanup_spin.isEnabled()

    dialog.versioning_mode_combo.setCurrentIndex(
        dialog.versioning_mode_combo.findData(VersioningMode.SIMPLE.value)
    )
    assert dialog.versioning_keep_spin.isEnabled()
    assert not dialog.versioning_max_age_spin.isEnabled()
    assert dialog.versioning_cleanup_spin.isEnabled()

    dialog.versioning_mode_combo.setCurrentIndex(
        dialog.versioning_mode_combo.findData(VersioningMode.STAGGERED.value)
    )
    assert not dialog.versioning_keep_spin.isEnabled()
    assert dialog.versioning_max_age_spin.isEnabled()
    assert dialog.versioning_cleanup_spin.isEnabled()


def test_edit_preserves_versioning_and_allows_change(qtbot: QtBot, tmp_path: Path) -> None:
    """Настройки версионирования читаются из папки и сохраняются."""
    peers, trusted, _ = make_peers(tmp_path)
    folder = make_folder(
        tmp_path,
        trusted,
        versioning=VersioningConfig(
            mode=VersioningMode.STAGGERED,
            keep=7,
            max_age_days=14,
            cleanup_interval_hours=6,
        ),
    )
    dialog = FolderDialog([DemoPlugin()], peers, folder)
    qtbot.addWidget(dialog)

    assert dialog.versioning_mode_combo.currentData() == VersioningMode.STAGGERED.value
    assert dialog.versioning_keep_spin.value() == 7
    assert dialog.versioning_max_age_spin.value() == 14
    assert dialog.versioning_cleanup_spin.value() == 6

    dialog.versioning_mode_combo.setCurrentIndex(
        dialog.versioning_mode_combo.findData(VersioningMode.SIMPLE.value)
    )
    dialog.versioning_keep_spin.setValue(3)

    result = dialog.collect_folder().versioning
    assert result.mode is VersioningMode.SIMPLE
    assert result.keep == 3
    assert result.max_age_days == 14
    assert result.cleanup_interval_hours == 6


def test_edit_preserves_id_and_values(qtbot: QtBot, tmp_path: Path) -> None:
    """Редактирование сохраняет folder_id и введённые значения."""
    peers, trusted, _ = make_peers(tmp_path)
    folder = make_folder(tmp_path, trusted)
    dialog = FolderDialog([DemoPlugin()], peers, folder)
    qtbot.addWidget(dialog)

    assert dialog.label_edit.text() == "Сервер"
    assert dialog.path_edit.text() == folder.path
    assert plugin_item(dialog, "demo").checkState() == Qt.CheckState.Checked
    assert dialog._field_widgets[("demo", "title")].text() == "Старый"  # type: ignore[attr-defined]
    assert dialog._field_widgets[("demo", "memory")].value() == 2048  # type: ignore[attr-defined]
    assert not dialog._field_widgets[("demo", "enabled")].isChecked()  # type: ignore[attr-defined]

    result = dialog.collect_folder()

    assert result.folder_id == FOLDER_ID
    assert result.plugin_settings["demo"] == {
        "title": "Старый",
        "memory": 2048,
        "enabled": False,
    }


def test_fields_appear_and_disappear(qtbot: QtBot, tmp_path: Path) -> None:
    """Поля плагина появляются при выборе и исчезают при отключении."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    assert ("demo", "title") not in dialog._field_widgets  # type: ignore[attr-defined]

    select_plugin(dialog, "demo")
    assert ("demo", "title") in dialog._field_widgets  # type: ignore[attr-defined]

    select_plugin(dialog, "demo", checked=False)
    assert ("demo", "title") not in dialog._field_widgets  # type: ignore[attr-defined]


def test_values_survive_plugin_toggle(qtbot: QtBot, tmp_path: Path) -> None:
    """Введённое значение возвращается после повторного включения плагина."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "demo")
    title = dialog._field_widgets[("demo", "title")]  # type: ignore[attr-defined]
    assert isinstance(title, QLineEdit)
    title.setText("Новый мир")

    select_plugin(dialog, "demo", checked=False)
    select_plugin(dialog, "demo")

    restored = dialog._field_widgets[("demo", "title")]  # type: ignore[attr-defined]
    assert isinstance(restored, QLineEdit)
    assert restored.text() == "Новый мир"


def test_required_field_is_checked(qtbot: QtBot, tmp_path: Path) -> None:
    """Пустое обязательное поле не даёт собрать папку."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "demo")
    title = dialog._field_widgets[("demo", "title")]  # type: ignore[attr-defined]
    assert isinstance(title, QLineEdit)
    title.setText("")

    with pytest.raises(PluginError, match="Заполните"):
        dialog.collect_folder()

    dialog.accept()
    assert dialog.folder is None
    assert "Заполните" in dialog.status_label.text()


def test_plugin_validation_error(qtbot: QtBot, tmp_path: Path) -> None:
    """Ошибка validate_settings плагина показывается без закрытия."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "demo")
    title = dialog._field_widgets[("demo", "title")]  # type: ignore[attr-defined]
    assert isinstance(title, QLineEdit)
    title.setText("bad")

    dialog.accept()

    assert dialog.folder is None
    assert "Плохое название" in dialog.status_label.text()


def test_pending_peer_is_disabled(qtbot: QtBot, tmp_path: Path) -> None:
    """Ожидающего пира нельзя выбрать."""
    peers, trusted, pending = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)

    trusted_item = peer_item(dialog, trusted.login)
    pending_item = peer_item(dialog, pending.login)
    assert trusted_item.flags() & Qt.ItemFlag.ItemIsEnabled
    assert not pending_item.flags() & Qt.ItemFlag.ItemIsEnabled

    pending_item.setCheckState(Qt.CheckState.Checked)
    trusted_item.setCheckState(Qt.CheckState.Checked)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText(str(tmp_path / "world"))

    assert dialog.collect_folder().peers == (trusted.login,)


def test_peer_line_shows_nickname(qtbot: QtBot, tmp_path: Path) -> None:
    """В списке пиров видно никнейм, чтобы понять, кому давать доступ."""
    peers, trusted, pending = make_peers(tmp_path)
    named = replace(trusted, nickname="Друг")
    dialog = FolderDialog([DemoPlugin()], [named, pending])
    qtbot.addWidget(dialog)

    item = peer_item(dialog, named.login)

    assert "Друг" in item.text()
    assert "PC-A" in item.text()
    assert named.login in item.toolTip()


def test_minecraft_fields_and_meta_values(qtbot: QtBot, tmp_path: Path) -> None:
    """Реальная схема Minecraft строит поля и собирает настройки."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([MinecraftPlugin()], peers)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "minecraft")
    dialog.label_edit.setText("Сервер")
    dialog.path_edit.setText(str(tmp_path / "server"))

    memory = dialog._field_widgets[("minecraft", "memory_mb")]  # type: ignore[attr-defined]
    port = dialog._field_widgets[("minecraft", "port")]  # type: ignore[attr-defined]
    assert isinstance(memory, QSpinBox)
    assert isinstance(port, QSpinBox)
    assert memory.value() == 1024
    assert port.value() == 25565

    folder = dialog.collect_folder()

    assert folder.plugins == ("minecraft",)
    assert folder.plugin_settings["minecraft"] == {
        "role": "host",
        "server_jar": "server.jar",
        "memory_mb": 1024,
        "port": 25565,
    }


def test_unchecked_plugin_settings_are_dropped(qtbot: QtBot, tmp_path: Path) -> None:
    """Настройки выключенного плагина не попадают в папку."""
    peers, trusted, _ = make_peers(tmp_path)
    folder = make_folder(tmp_path, trusted)
    dialog = FolderDialog([DemoPlugin()], peers, folder)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "demo", checked=False)

    result = dialog.collect_folder()

    assert result.plugins == ()
    assert result.plugin_settings == {}


def test_browse_folder_path(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Кнопка «Обзор» подставляет выбранный каталог."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    chosen = str(tmp_path / "chosen")
    monkeypatch.setattr(
        "ui.folder_dialog.QFileDialog.getExistingDirectory",
        lambda *args, **kwargs: chosen,
    )

    dialog.path_browse.click()

    assert dialog.path_edit.text() == chosen


def test_browse_plugin_path(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Кнопка «Обзор» у поля PATH подставляет файл."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "demo")
    chosen = str(tmp_path / "java.exe")
    monkeypatch.setattr(
        "ui.folder_dialog.QFileDialog.getOpenFileName",
        lambda *args, **kwargs: (chosen, ""),
    )

    dialog._browse_buttons[("demo", "script")].click()  # type: ignore[attr-defined]

    script = dialog._field_widgets[("demo", "script")]  # type: ignore[attr-defined]
    assert isinstance(script, QLineEdit)
    assert script.text() == chosen


def test_relative_path_rejected(qtbot: QtBot, tmp_path: Path) -> None:
    """Относительный путь папки не принимается."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText("relative")

    with pytest.raises(ConfigError):
        dialog.collect_folder()


def test_empty_label_rejected(qtbot: QtBot, tmp_path: Path) -> None:
    """Пустое название папки не принимается."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    dialog.path_edit.setText(str(tmp_path / "world"))

    with pytest.raises(ConfigError):
        dialog.collect_folder()


def test_accept_returns_folder(qtbot: QtBot, tmp_path: Path) -> None:
    """Успешное сохранение закрывает диалог и отдаёт папку."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText(str(tmp_path / "world"))

    dialog.accept()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.folder is not None
    assert dialog.folder.label == "Мир"


def test_boolean_field_value(qtbot: QtBot, tmp_path: Path) -> None:
    """Флажок попадает в настройки как bool."""
    peers, _, _ = make_peers(tmp_path)
    dialog = FolderDialog([DemoPlugin()], peers)
    qtbot.addWidget(dialog)
    select_plugin(dialog, "demo")
    enabled = dialog._field_widgets[("demo", "enabled")]  # type: ignore[attr-defined]
    assert isinstance(enabled, QCheckBox)
    enabled.setChecked(False)
    dialog.label_edit.setText("Мир")
    dialog.path_edit.setText(str(tmp_path / "world"))

    assert dialog.collect_folder().plugin_settings["demo"]["enabled"] is False
