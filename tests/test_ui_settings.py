"""Тесты диалога настроек (шаг 11)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot

from core import paths
from core.bootstrap import BootstrapConfig, portable_data_dir
from core.config import AppConfig, SyncthingConfig, load_config
from core.errors import SyncEngineError
from core.identity import generate_identity
from plugins.minecraft.plugin import MinecraftPlugin
from ui.settings_dialog import SettingsDialog
from ui.settings_drawer import SettingsDrawer
from ui.settings_form import SettingsForm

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
    assert dialog.locales_dir_edit.text().endswith("locales")
    assert dialog.locales_open_button.isEnabled()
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


def make_form(config: AppConfig) -> SettingsForm:
    """Форма с поддельным Syncthing."""
    return SettingsForm(
        config,
        plugins=[MinecraftPlugin()],
        identity=generate_identity(),
        client_factory=lambda _config: FakeClient(),
    )


def test_form_prefills_appearance(qtbot: QtBot) -> None:
    """Форма показывает тему, акцент и режим для дальтоников."""
    config = AppConfig(theme="oled", accent="#12ab34", colorblind=True)
    form = make_form(config)
    qtbot.addWidget(form)

    assert form.theme_combo.currentData() == "oled"
    assert form.accent_button.text() == "#12AB34"
    assert form.colorblind_check.isChecked()
    assert form.accent_reset_button.isEnabled()


def test_form_collects_ui_preferences(qtbot: QtBot) -> None:
    """Оформление и состояние окна сохраняются формой."""
    config = AppConfig(window_geometry="AAAA", last_section="log")
    form = make_form(config)
    qtbot.addWidget(form)
    form.theme_combo.setCurrentIndex(form.theme_combo.findData("sand"))
    form.set_accent("#abcdef")
    form.colorblind_check.setChecked(True)

    updated = form.collect_config()

    assert updated.theme == "sand"
    assert updated.accent == "#abcdef"
    assert updated.colorblind is True
    assert updated.window_geometry == "AAAA"
    assert updated.last_section == "log"


def test_form_collects_close_mode(qtbot: QtBot) -> None:
    """Режим закрытия окна показывается и сохраняется формой."""
    form = make_form(AppConfig(close_mode="ask"))
    qtbot.addWidget(form)

    assert form.close_mode_combo.currentData() == "ask"

    form.close_mode_combo.setCurrentIndex(form.close_mode_combo.findData("tray"))

    assert form.collect_config().close_mode == "tray"


def test_form_collects_unsigned_plugin_setting(qtbot: QtBot) -> None:
    """Форма показывает и сохраняет разрешение неподписанных плагинов."""
    form = make_form(AppConfig(allow_unsigned_plugins=True))
    qtbot.addWidget(form)

    assert form.unsigned_check.isChecked()

    form.unsigned_check.setChecked(False)

    assert form.collect_config().allow_unsigned_plugins is False


def test_dialog_exposes_unsigned_plugin_setting(qtbot: QtBot) -> None:
    """Диалог настроек отдаёт флажок неподписанных плагинов."""
    dialog = make_dialog(AppConfig(allow_unsigned_plugins=True))
    qtbot.addWidget(dialog)

    assert dialog.unsigned_check.isChecked()
    assert dialog.collect_config().allow_unsigned_plugins is True


def test_form_rejects_invalid_accent(qtbot: QtBot) -> None:
    """Некорректный акцент показывает ошибку и не меняет значение."""
    form = make_form(AppConfig(accent="#123456"))
    qtbot.addWidget(form)

    assert form.set_accent("red") is False
    assert form.collect_config().accent == "#123456"
    assert "акцент" in form.status_label.text()


def test_form_resets_accent(qtbot: QtBot) -> None:
    """Сброс акцента возвращает значение по умолчанию."""
    form = make_form(AppConfig(accent="#123456"))
    qtbot.addWidget(form)

    form.set_accent(None)

    assert form.collect_config().accent is None
    assert not form.accent_reset_button.isEnabled()


def test_drawer_saves_and_emits(qtbot: QtBot, tmp_path: Path) -> None:
    """Выдвижная панель сохраняет настройки и отдаёт конфигурацию окну."""
    config_path = tmp_path / "config.json"
    drawer = SettingsDrawer(
        AppConfig(),
        plugins=[MinecraftPlugin()],
        identity=generate_identity(),
        client_factory=lambda _config: FakeClient(),
        config_path=config_path,
    )
    qtbot.addWidget(drawer)
    drawer.form.theme_combo.setCurrentIndex(drawer.form.theme_combo.findData("olive"))
    drawer.form.set_accent("#abcdef")
    drawer.form.colorblind_check.setChecked(True)

    with qtbot.waitSignal(drawer.saved, timeout=2000) as blocker:
        drawer.save()

    saved = blocker.args[0]
    assert isinstance(saved, AppConfig)
    assert saved.theme == "olive"
    assert saved.accent == "#abcdef"
    assert saved.colorblind is True
    assert load_config(config_path).theme == "olive"


def test_drawer_opens_and_closes(qtbot: QtBot) -> None:
    """Панель открывается и закрывается без ошибок."""
    drawer = SettingsDrawer(
        AppConfig(),
        client_factory=lambda _config: FakeClient(),
    )
    qtbot.addWidget(drawer)

    drawer.open_drawer()
    assert drawer.is_open
    qtbot.waitUntil(lambda: drawer.maximumWidth() > 0, timeout=2000)

    drawer.close_drawer()
    assert not drawer.is_open
    qtbot.waitUntil(lambda: drawer.isHidden(), timeout=2000)


def test_drawer_relocates_data(qtbot: QtBot, tmp_path: Path) -> None:
    """Смена каталога копирует данные и сообщает о перезапуске."""
    source = tmp_path / "data"
    source.mkdir()
    (source / "keep.txt").write_text("data", encoding="utf-8")
    bootstrap = BootstrapConfig(
        data_dir=str(source),
        plugins_dir=str(source / "plugins"),
        syncthing_dir=str(source / "syncthing"),
    )
    drawer = SettingsDrawer(
        AppConfig(),
        client_factory=lambda _config: FakeClient(),
        config_path=source / "config.json",
        bootstrap_config=bootstrap,
    )
    qtbot.addWidget(drawer)
    target = tmp_path / "new-data"
    drawer.form.data_dir_edit.setText(str(target))

    with qtbot.waitSignal(drawer.relocated, timeout=2000) as blocker:
        drawer.save()

    assert blocker.args[0] == target.resolve()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "data"
    assert load_config(target / "config.json") is not None
    assert drawer.form.data_location() == (target.resolve(), False)


def test_form_portable_toggle_updates_path(qtbot: QtBot, tmp_path: Path) -> None:
    """Переносимый режим показывает папку рядом с программой."""
    bootstrap = BootstrapConfig(
        data_dir=str(tmp_path / "data"),
        plugins_dir=str(tmp_path / "plugins"),
        syncthing_dir=str(tmp_path / "syncthing"),
    )
    form = SettingsForm(AppConfig(), bootstrap_config=bootstrap)
    qtbot.addWidget(form)

    form.portable_check.setChecked(True)

    assert form.data_dir_edit.isReadOnly()
    assert not form.data_browse_button.isEnabled()
    assert form.data_location() == (portable_data_dir(), True)


def test_form_collects_sync_notifications(qtbot: QtBot) -> None:
    """Форма показывает и сохраняет уведомления о синхронизации."""
    form = make_form(AppConfig(sync_notifications=False))
    qtbot.addWidget(form)

    assert not form.sync_notifications_check.isChecked()

    form.sync_notifications_check.setChecked(True)

    assert form.collect_config().sync_notifications is True
