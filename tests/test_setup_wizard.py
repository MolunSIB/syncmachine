"""Тесты мастера первого запуска."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog

from core import syncthing_install
from core.bootstrap import BootstrapConfig
from core.errors import SyncthingInstallError
from core.i18n import LOCALE_ENV_VAR, get_locale
from ui import setup_wizard as wizard_module
from ui.setup_wizard import (
    SOURCE_DOWNLOAD,
    SOURCE_EMBEDDED,
    SetupWizard,
    run_setup_wizard,
)


@pytest.fixture(autouse=True)
def clean_locale_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Мастер не должен оставлять выбранный язык в окружении тестов."""
    monkeypatch.delenv(LOCALE_ENV_VAR, raising=False)


def make_defaults(tmp_path: Path) -> BootstrapConfig:
    """Пути мастера внутри временного каталога."""
    return BootstrapConfig(
        data_dir=str(tmp_path / "data"),
        plugins_dir=str(tmp_path / "plugins"),
        syncthing_dir=str(tmp_path / "syncthing"),
    )


def make_bundled(tmp_path: Path) -> Path:
    """Файл, который мастер считает встроенной копией."""
    bundled = tmp_path / "vendor" / syncthing_install.syncthing_binary_name()
    bundled.parent.mkdir(parents=True, exist_ok=True)
    bundled.write_bytes(b"bundled")
    return bundled


def make_manager_target(defaults: BootstrapConfig) -> Path:
    """Заранее созданный управляемый бинарник."""
    target = defaults.syncthing_path / syncthing_install.syncthing_binary_name()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"managed")
    return target


def test_wizard_has_four_pages(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Мастер состоит из приветствия, путей, Syncthing и итога."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    assert wizard.pageIds() == [0, 1, 2, 3]
    assert wizard.language_combo.count() == 2


def test_wizard_prefers_embedded_copy(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """При наличии встроенной копии выбран безопасный вариант по умолчанию."""
    bundled = make_bundled(tmp_path)
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: bundled)

    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    assert wizard.source_embedded.isChecked()
    assert wizard._selected_source() == SOURCE_EMBEDDED


def test_wizard_falls_back_to_download(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Без встроенной копии предлагается загрузка с GitHub."""
    monkeypatch.setattr(
        wizard_module,
        "bundled_syncthing_path",
        lambda: tmp_path / "missing" / syncthing_install.syncthing_binary_name(),
    )

    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    assert wizard.source_download.isChecked()
    assert wizard._selected_source() == SOURCE_DOWNLOAD


def test_data_directory_updates_derived_paths(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Смена каталога данных переносит ещё не тронутые пути."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    wizard = SetupWizard(defaults=make_defaults(tmp_path))
    new_data = tmp_path / "other"

    wizard._on_data_edited(str(new_data))

    assert Path(wizard.plugins_edit.text()) == new_data / "plugins"
    assert Path(wizard.syncthing_dir_edit.text()) == new_data / "syncthing"


def test_touched_paths_are_not_overwritten(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Явно выбранные плагины и Syncthing остаются на месте."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    wizard = SetupWizard(defaults=make_defaults(tmp_path))
    plugins = str(tmp_path / "custom-plugins")
    syncthing = str(tmp_path / "custom-syncthing")
    wizard.plugins_edit.setText(plugins)
    wizard.syncthing_dir_edit.setText(syncthing)
    wizard._mark_touched("plugins")
    wizard._mark_touched("syncthing")

    wizard._on_data_edited(str(tmp_path / "other"))

    assert wizard.plugins_edit.text() == plugins
    assert wizard.syncthing_dir_edit.text() == syncthing


def test_config_from_fields_builds_source(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Поля мастера превращаются в проверенную конфигурацию."""
    bundled = make_bundled(tmp_path)
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: bundled)
    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    config = wizard._config_from_fields()

    assert config.data_dir == str(tmp_path / "data")
    assert config.syncthing_source == SOURCE_EMBEDDED


def test_relative_path_is_reported(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Относительный путь не пропускается дальше."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    messages: list[str] = []
    monkeypatch.setattr(
        wizard_module.QMessageBox,
        "warning",
        lambda *args, **kwargs: messages.append(args[-1]),
    )
    wizard = SetupWizard(defaults=make_defaults(tmp_path))
    wizard.data_edit.setText("relative")

    assert wizard._validate_paths() is False
    assert messages


def test_missing_external_executable_is_reported(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Выбранный внешний файл проверяется до установки."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    messages: list[str] = []
    monkeypatch.setattr(
        wizard_module.QMessageBox,
        "warning",
        lambda *args, **kwargs: messages.append(args[-1]),
    )
    wizard = SetupWizard(defaults=make_defaults(tmp_path))
    wizard.source_external.setChecked(True)
    wizard.exe_edit.setText(str(tmp_path / "missing" / syncthing_install.syncthing_binary_name()))

    assert wizard._validate_syncthing() is False
    assert messages


def test_external_fields_are_enabled_only_for_external(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Поле пути активно только для внешнего варианта."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    assert wizard.exe_edit.isEnabled() is False
    wizard.source_external.setChecked(True)
    assert wizard.exe_edit.isEnabled() is True


def test_summary_lists_chosen_paths(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Итоговая страница показывает каталоги и источник."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    wizard._update_summary()

    text = wizard.summary_label.text()
    assert str(tmp_path / "data") in text
    assert str(tmp_path / "plugins") in text
    assert wizard.summary_label.text() != ""


def test_accept_installs_bundled_copy(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Принятие мастера создаёт каталоги и копирует встроенный Syncthing."""
    bundled = make_bundled(tmp_path)
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: bundled)
    defaults = make_defaults(tmp_path)
    make_manager_target(defaults)
    installed: list[Path] = []
    monkeypatch.setattr(
        wizard_module,
        "install_bundled_syncthing",
        lambda destination: installed.append(Path(destination)),
    )
    wizard = SetupWizard(defaults=defaults)

    wizard.accept()

    assert wizard.result_config == defaults
    assert installed == [defaults.syncthing_path]
    assert defaults.data_path.is_dir()


def test_accept_installs_external_copy(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Внешний исполняемый файл копируется выбранным способом."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    defaults = make_defaults(tmp_path)
    make_manager_target(defaults)
    external = tmp_path / "downloads" / syncthing_install.syncthing_binary_name()
    external.parent.mkdir()
    external.write_bytes(b"external")
    copied: list[Path] = []
    monkeypatch.setattr(
        wizard_module,
        "install_external_syncthing",
        lambda source, destination: copied.append(Path(source)),
    )
    wizard = SetupWizard(defaults=defaults)
    wizard.source_external.setChecked(True)
    wizard.exe_edit.setText(str(external))

    wizard.accept()

    assert wizard.result_config is not None
    assert copied == [external]


def test_accept_downloads_latest(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Загрузка выполняется через фоновую задачу."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    defaults = make_defaults(tmp_path)
    make_manager_target(defaults)
    downloaded: list[Path] = []
    monkeypatch.setattr(
        wizard_module,
        "download_latest_syncthing",
        lambda destination: downloaded.append(Path(destination)),
    )
    wizard = SetupWizard(defaults=defaults)
    wizard._run_task = lambda func: func()

    wizard.accept()

    assert wizard.result_config is not None
    assert downloaded == [defaults.syncthing_path]


def test_accept_reports_install_error(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ошибка установки остаётся в мастере и не закрывает его."""
    bundled = make_bundled(tmp_path)
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: bundled)
    messages: list[str] = []
    monkeypatch.setattr(
        wizard_module.QMessageBox,
        "warning",
        lambda *args, **kwargs: messages.append(args[-1]),
    )

    def fail(destination: Path) -> None:
        raise SyncthingInstallError("нет места")

    monkeypatch.setattr(wizard_module, "install_bundled_syncthing", fail)
    wizard = SetupWizard(defaults=make_defaults(tmp_path))

    wizard.accept()

    assert wizard.result_config is None
    assert messages == ["нет места"]
    assert "нет места" in wizard.status_label.text()


def test_run_setup_wizard_returns_config(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Принятый мастер отдаёт конфигурацию вызывающему коду."""
    config = make_defaults(tmp_path)

    class FakeWizard:
        def __init__(self, parent: object = None) -> None:
            self.result_config = config

        def exec(self) -> int:
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(wizard_module, "SetupWizard", FakeWizard)

    assert run_setup_wizard() == config


def test_run_setup_wizard_returns_none_on_cancel(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Отказ пользователя не считается ошибкой."""

    class FakeWizard:
        def __init__(self, parent: object = None) -> None:
            self.result_config = None

        def exec(self) -> int:
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(wizard_module, "SetupWizard", FakeWizard)

    assert run_setup_wizard() is None


def test_apply_language_changes_locale(
    qapp: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Выбранный язык применяется сразу."""
    monkeypatch.setattr(wizard_module, "bundled_syncthing_path", lambda: tmp_path / "missing")
    wizard = SetupWizard(defaults=make_defaults(tmp_path))
    index = wizard.language_combo.findData("en")
    wizard.language_combo.setCurrentIndex(index)

    wizard._apply_language()

    assert get_locale() == "en"
    assert os.environ[LOCALE_ENV_VAR] == "en"
