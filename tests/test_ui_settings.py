"""Тесты диалога настроек (шаг 11)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot

from core import paths
from core.config import AppConfig, SyncthingConfig, load_config
from core.errors import SyncEngineError
from core.identity import generate_identity
from plugins.minecraft.plugin import MinecraftPlugin
from ui.settings_dialog import SettingsDialog

DEVICE_ID = "A" * 56


class FakeClient:
    """Клиент Syncthing с заранее заданным ответом."""

    def __init__(self, device_id: str = DEVICE_ID, error: str | None = None) -> None:
        self._device_id = device_id
        self._error = error

    def my_device_id(self) -> str:
        if self._error is not None:
            raise SyncEngineError(self._error)
        return self._device_id


def make_dialog(
    config: AppConfig,
    *,
    client: FakeClient | None = None,
) -> SettingsDialog:
    """Диалог с поддельным Syncthing."""
    fake = client or FakeClient()
    return SettingsDialog(
        config,
        plugins=[MinecraftPlugin()],
        identity=generate_identity(),
        client_factory=lambda _config: fake,
    )


def test_fields_are_prefilled(qtbot: QtBot) -> None:
    """Поля показывают текущие настройки и плагины."""
    config = AppConfig(syncthing=SyncthingConfig(api_key="secret"), locale="en")
    dialog = make_dialog(config)
    qtbot.addWidget(dialog)

    assert dialog.url_edit.text() == config.syncthing.url
    assert dialog.api_key_edit.text() == "secret"
    assert dialog.language_combo.currentData() == "en"
    assert dialog.syncmeta_edit.text() == str(paths.syncmeta_dir())
    assert dialog.plugin_list.count() == 1
    assert "Minecraft Server" in dialog.plugin_list.item(0).text()
    assert dialog.login_edit is not None
    assert dialog.public_key_edit is not None


def test_collect_config(qtbot: QtBot, tmp_path: Path) -> None:
    """Значения из полей попадают в конфигурацию."""
    dialog = make_dialog(AppConfig())
    qtbot.addWidget(dialog)
    meta = tmp_path / "meta"
    dialog.url_edit.setText("http://127.0.0.1:9999")
    dialog.api_key_edit.setText("key")
    dialog.timeout_spin.setValue(15.5)
    dialog.syncmeta_edit.setText(str(meta))
    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))

    config = dialog.collect_config()

    assert config.syncthing.url == "http://127.0.0.1:9999"
    assert config.syncthing.api_key == "key"
    assert config.syncthing.timeout == 15.5
    assert config.syncmeta_dir == str(meta)
    assert config.locale == "en"


def test_default_syncmeta_is_not_stored(qtbot: QtBot) -> None:
    """Стандартный каталог не дублируется в конфиге."""
    dialog = make_dialog(AppConfig())
    qtbot.addWidget(dialog)
    dialog.syncmeta_edit.setText(str(paths.syncmeta_dir()))

    assert dialog.collect_config().syncmeta_dir is None


def test_collect_config_copies_plugin_settings(qtbot: QtBot) -> None:
    """Настройки плагинов копируются, а не переиспользуются."""
    config = AppConfig(plugin_settings={"minecraft": {"role": "host"}})
    dialog = make_dialog(config)
    qtbot.addWidget(dialog)

    updated = dialog.collect_config()
    updated.plugin_settings["minecraft"]["role"] = "receiver"

    assert config.plugin_settings["minecraft"]["role"] == "host"


def test_connection_success(qtbot: QtBot) -> None:
    """Успешная проверка показывает device ID."""
    dialog = make_dialog(AppConfig())
    qtbot.addWidget(dialog)

    dialog.check_connection()

    qtbot.waitUntil(lambda: DEVICE_ID in dialog.status_label.text(), timeout=5000)
    assert dialog.check_button.isEnabled()


def test_connection_failure(qtbot: QtBot) -> None:
    """Ошибка подключения показывается в статусе."""
    dialog = make_dialog(AppConfig(), client=FakeClient(error="нет связи"))
    qtbot.addWidget(dialog)

    dialog.check_connection()

    qtbot.waitUntil(lambda: "нет связи" in dialog.status_label.text(), timeout=5000)
    assert dialog.check_button.isEnabled()


def test_save_writes_config(qtbot: QtBot, app_home: Path) -> None:
    """Сохранение пишет config.json и применяет язык."""
    dialog = make_dialog(AppConfig())
    qtbot.addWidget(dialog)
    dialog.api_key_edit.setText("secret")
    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))

    dialog.save()

    assert dialog.result() == QDialog.DialogCode.Accepted
    saved = load_config(paths.config_path())
    assert saved.syncthing.api_key == "secret"
    assert saved.locale == "en"
    assert paths.config_path().is_file()


def test_invalid_url_is_not_saved(qtbot: QtBot, app_home: Path) -> None:
    """Некорректный адрес не сохраняется и показывается ошибка."""
    dialog = make_dialog(AppConfig())
    qtbot.addWidget(dialog)
    dialog.url_edit.setText("ftp://bad")

    dialog.save()

    assert dialog.result() != QDialog.DialogCode.Accepted
    assert "http" in dialog.status_label.text()
    assert not paths.config_path().exists()


def test_no_plugins_placeholder(qtbot: QtBot) -> None:
    """Без плагинов список показывает заглушку."""
    dialog = SettingsDialog(AppConfig(), client_factory=lambda _config: FakeClient())
    qtbot.addWidget(dialog)

    assert dialog.plugin_list.count() == 1
    assert dialog.plugin_list.item(0).text()
