"""Тесты конфигурации приложения и папок (шаг 4)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from core.config import (
    CONFIG_VERSION,
    DEFAULT_SECTION,
    DEFAULT_THEME,
    AppConfig,
    FolderConfig,
    FolderMode,
    SyncthingConfig,
    VersioningConfig,
    VersioningMode,
    load_config,
    load_or_create_config,
    new_folder_id,
    save_config,
)
from core.errors import ConfigError


def make_folder(tmp_path: Path, **overrides: object) -> FolderConfig:
    """Папка с корректными значениями по умолчанию."""
    values: dict[str, object] = {
        "folder_id": new_folder_id(),
        "label": "Сервер",
        "path": str(tmp_path / "server"),
    }
    values.update(overrides)
    return FolderConfig(**values)


def test_default_config_is_valid() -> None:
    """Конфигурация по умолчанию проходит проверку."""
    config = AppConfig()
    config.validate()
    assert config.syncthing.url == "http://127.0.0.1:8384"
    assert config.folders == []


def test_roundtrip(tmp_path: Path) -> None:
    """Папки и настройки плагинов сохраняются без потерь."""
    config = AppConfig()
    config.plugin_settings = {"minecraft": {"porthole_path": None}}
    config.upsert_folder(
        make_folder(
            tmp_path,
            peers=("0123456789abcdef",),
            plugins=("minecraft",),
            plugin_settings={"minecraft": {"role": "host", "server_jar": "server.jar"}},
        )
    )

    loaded = load_config(save_config(config, tmp_path / "config.json"))
    assert loaded == config


def test_saved_file_has_version(tmp_path: Path) -> None:
    """В файле есть версия схемы и пустой список папок."""
    path = save_config(AppConfig(), tmp_path / "config.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == CONFIG_VERSION
    assert data["folders"] == []


def test_private_permissions(tmp_path: Path) -> None:
    """Конфиг с API-ключом доступен только владельцу на POSIX."""
    if os.name != "posix":
        pytest.skip("Права 0600 проверяются только на POSIX")
    path = save_config(AppConfig(), tmp_path / "config.json")
    assert path.stat().st_mode & 0o777 == 0o600


def test_load_or_create_creates_file(tmp_path: Path) -> None:
    """Первый запуск создаёт config.json."""
    path = tmp_path / "config.json"
    config = load_or_create_config(path)
    assert path.is_file()
    assert config.version == CONFIG_VERSION


def test_load_or_create_reuses_file(tmp_path: Path) -> None:
    """Повторный запуск читает существующий файл."""
    path = tmp_path / "config.json"
    config = load_or_create_config(path)
    config.syncmeta_dir = str(tmp_path / "meta")
    save_config(config, path)
    assert load_or_create_config(path).syncmeta_dir == str(tmp_path / "meta")


def test_missing_file_rejected(tmp_path: Path) -> None:
    """Отсутствующий конфиг даёт понятную ошибку."""
    with pytest.raises(ConfigError, match="не найден"):
        load_config(tmp_path / "absent.json")


def test_corrupted_json_rejected(tmp_path: Path) -> None:
    """Битый JSON не роняет приложение."""
    path = tmp_path / "config.json"
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(ConfigError, match="JSON"):
        load_config(path)


def test_missing_version_rejected(tmp_path: Path) -> None:
    """Без поля version конфиг не принимается."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"folders": []}), encoding="utf-8")
    with pytest.raises(ConfigError, match="version"):
        load_config(path)


def test_newer_version_rejected(tmp_path: Path) -> None:
    """Конфиг от новой версии приложения не читается."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": CONFIG_VERSION + 1, "folders": []}), encoding="utf-8")
    with pytest.raises(ConfigError, match="Неподдерживаемая версия"):
        load_config(path)


def test_old_version_is_migrated(tmp_path: Path) -> None:
    """Конфиг версии 1 читается и получает режимы папок по умолчанию."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "folders": [
                    {
                        "folder_id": new_folder_id(),
                        "label": "Сервер",
                        "path": str(tmp_path / "server"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    config = load_config(path)
    assert config.version == CONFIG_VERSION
    assert config.folders[0].mode is FolderMode.SEND_RECEIVE
    assert config.folders[0].versioning.mode is VersioningMode.NONE


def test_version_two_is_migrated(tmp_path: Path) -> None:
    """Конфиг версии 2 читается и получает отключённое версионирование."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "folders": [
                    {
                        "folder_id": new_folder_id(),
                        "label": "Сервер",
                        "path": str(tmp_path / "server"),
                        "mode": FolderMode.SEND_ONLY.value,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    config = load_config(path)
    assert config.version == CONFIG_VERSION
    assert config.folders[0].mode is FolderMode.SEND_ONLY
    assert config.folders[0].versioning == VersioningConfig()


def test_version_three_is_migrated(tmp_path: Path) -> None:
    """Конфиг версии 3 получает включённые уведомления синхронизации."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 3, "folders": []}),
        encoding="utf-8",
    )

    config = load_config(path)
    assert config.version == CONFIG_VERSION
    assert config.sync_notifications is True


def test_sync_notifications_roundtrip(tmp_path: Path) -> None:
    """Настройка уведомлений сохраняется и читается."""
    config = AppConfig(sync_notifications=False)

    loaded = load_config(save_config(config, tmp_path / "config.json"))
    assert loaded.sync_notifications is False


def test_sync_notifications_type_checked(tmp_path: Path) -> None:
    """Нелогическое значение настройки отвергается."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": CONFIG_VERSION, "folders": [], "sync_notifications": "yes"}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="sync_notifications"):
        load_config(path)


def test_close_mode_defaults_to_quit(tmp_path: Path) -> None:
    """Старое поведение закрытия сохраняется по умолчанию."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 1, "folders": []}), encoding="utf-8")

    assert load_config(path).close_mode == "quit"


def test_close_mode_roundtrip(tmp_path: Path) -> None:
    """Режим закрытия сохраняется и читается."""
    config = AppConfig(close_mode="tray")

    loaded = load_config(save_config(config, tmp_path / "config.json"))

    assert loaded.close_mode == "tray"


def test_invalid_close_mode_rejected() -> None:
    """Неизвестный режим закрытия не проходит проверку."""
    with pytest.raises(ConfigError, match="закрытия"):
        AppConfig(close_mode="minimize").validate()


def test_folder_mode_defaults_to_sendreceive(tmp_path: Path) -> None:
    """Новая папка по умолчанию двусторонняя."""
    assert make_folder(tmp_path).mode is FolderMode.SEND_RECEIVE


def test_folder_mode_roundtrip(tmp_path: Path) -> None:
    """Режим папки сохраняется и читается."""
    config = AppConfig()
    config.upsert_folder(make_folder(tmp_path, mode=FolderMode.SEND_ONLY))

    loaded = load_config(save_config(config, tmp_path / "config.json"))
    assert loaded.folders[0].mode is FolderMode.SEND_ONLY


def test_invalid_folder_mode_rejected() -> None:
    """Неизвестный режим папки не принимается."""
    folder = FolderConfig(
        folder_id=new_folder_id(),
        label="x",
        path=str(Path.cwd()),
        mode="both",  # type: ignore[arg-type]
    )
    with pytest.raises(ConfigError, match="режим"):
        folder.validate()


def test_folder_mode_type_checked_on_load(tmp_path: Path) -> None:
    """Режим папки в файле должен быть строкой из допустимых."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "version": CONFIG_VERSION,
                "folders": [
                    {
                        "folder_id": new_folder_id(),
                        "label": "Сервер",
                        "path": str(tmp_path / "server"),
                        "mode": 5,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="режим"):
        load_config(path)


def test_versioning_defaults_to_none(tmp_path: Path) -> None:
    """По умолчанию предыдущие версии не хранятся."""
    versioning = make_folder(tmp_path).versioning
    assert versioning.mode is VersioningMode.NONE
    assert versioning.keep == 5
    assert versioning.max_age_days == 30
    assert versioning.cleanup_interval_hours == 24


def test_versioning_roundtrip(tmp_path: Path) -> None:
    """Настройки версионирования сохраняются и читаются."""
    config = AppConfig()
    config.upsert_folder(
        make_folder(
            tmp_path,
            versioning=VersioningConfig(
                mode=VersioningMode.STAGGERED,
                keep=12,
                max_age_days=90,
                cleanup_interval_hours=6,
            ),
        )
    )

    loaded = load_config(save_config(config, tmp_path / "config.json"))
    versioning = loaded.folders[0].versioning
    assert versioning.mode is VersioningMode.STAGGERED
    assert versioning.keep == 12
    assert versioning.max_age_days == 90
    assert versioning.cleanup_interval_hours == 6


def test_invalid_versioning_mode_rejected(tmp_path: Path) -> None:
    """Неизвестный режим версионирования не принимается."""
    folder = make_folder(tmp_path, versioning=VersioningConfig(mode="forever"))  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="версионирования"):
        folder.validate()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("keep", 0),
        ("keep", 1001),
        ("keep", True),
        ("keep", "5"),
        ("max_age_days", 0),
        ("max_age_days", 3651),
        ("max_age_days", 1.5),
        ("cleanup_interval_hours", 0),
        ("cleanup_interval_hours", 8761),
        ("cleanup_interval_hours", False),
    ],
)
def test_invalid_versioning_values_rejected(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    """Числовые параметры версионирования проверяются по типу и диапазону."""
    versioning = VersioningConfig()
    setattr(versioning, field, value)
    folder = make_folder(tmp_path, versioning=versioning)
    with pytest.raises(ConfigError):
        folder.validate()


def test_versioning_must_be_object_on_load(tmp_path: Path) -> None:
    """Поле versioning в файле должно быть объектом."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "version": CONFIG_VERSION,
                "folders": [
                    {
                        "folder_id": new_folder_id(),
                        "label": "Сервер",
                        "path": str(tmp_path / "server"),
                        "versioning": "simple",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="версионирования"):
        load_config(path)


def test_versioning_mode_type_checked_on_load(tmp_path: Path) -> None:
    """Режим версионирования в файле должен быть строкой из допустимых."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "version": CONFIG_VERSION,
                "folders": [
                    {
                        "folder_id": new_folder_id(),
                        "label": "Сервер",
                        "path": str(tmp_path / "server"),
                        "versioning": {"mode": 5},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="версионирования"):
        load_config(path)


def test_duplicate_folder_id_rejected(tmp_path: Path) -> None:
    """Два папки с одним folder_id запрещены."""
    config = AppConfig()
    folder = make_folder(tmp_path)
    config.folders = [folder, replace(folder, path=str(tmp_path / "other"))]
    with pytest.raises(ConfigError, match="указана дважды"):
        config.validate()


def test_duplicate_path_rejected(tmp_path: Path) -> None:
    """Один путь не может принадлежать двум папкам."""
    config = AppConfig()
    config.folders = [make_folder(tmp_path), make_folder(tmp_path)]
    with pytest.raises(ConfigError, match="Путь"):
        config.validate()


@pytest.mark.skipif(os.name != "nt", reason="Регистр пути важен только на Windows")
def test_case_insensitive_path_rejected_on_windows(tmp_path: Path) -> None:
    """На Windows D:\\MC и d:\\mc — один и тот же путь."""
    config = AppConfig()
    config.folders = [
        make_folder(tmp_path, path=str(tmp_path / "Server")),
        make_folder(tmp_path, path=str(tmp_path / "server")),
    ]
    with pytest.raises(ConfigError, match="Путь"):
        config.validate()


def test_relative_path_rejected() -> None:
    """Относительный путь папки запрещён."""
    folder = FolderConfig(folder_id=new_folder_id(), label="x", path="relative/path")
    with pytest.raises(ConfigError, match="абсолютным"):
        folder.validate()


def test_bad_folder_id_rejected(tmp_path: Path) -> None:
    """folder_id не может содержать разделители пути."""
    folder = make_folder(tmp_path, folder_id="bad/id")
    with pytest.raises(ConfigError, match="folder_id"):
        folder.validate()


def test_external_folder_id_accepted(tmp_path: Path) -> None:
    """Принятая из Syncthing папка может иметь произвольный id."""
    folder = make_folder(tmp_path, folder_id="cpkn4-57ysy")

    folder.validate()

    assert folder.is_managed() is False


def test_paused_and_remote_devices_roundtrip(tmp_path: Path) -> None:
    """Пауза и внешние устройства сохраняются и читаются."""
    device = "-".join(["B" * 7] * 8)
    config = AppConfig()
    config.upsert_folder(
        make_folder(
            tmp_path,
            paused=True,
            remote_devices=(device,),
        )
    )

    loaded = load_config(save_config(config, tmp_path / "config.json"))

    assert loaded.folders[0].paused is True
    assert loaded.folders[0].remote_devices == (device,)


def test_invalid_remote_device_rejected(tmp_path: Path) -> None:
    """Некорректный device ID в папке отклоняется."""
    folder = make_folder(tmp_path, remote_devices=("not-a-device",))
    with pytest.raises(ConfigError, match="device ID"):
        folder.validate()


def test_bad_peer_login_rejected(tmp_path: Path) -> None:
    """Логин пира проверяется по формату."""
    folder = make_folder(tmp_path, peers=("not-a-login",))
    with pytest.raises(ConfigError, match="логин"):
        folder.validate()


def test_bad_plugin_id_rejected(tmp_path: Path) -> None:
    """Идентификатор плагина должен быть именем Python-пакета."""
    folder = make_folder(tmp_path, plugins=("Minecraft!",))
    with pytest.raises(ConfigError, match="плагина"):
        folder.validate()


def test_upsert_and_remove_folder(tmp_path: Path) -> None:
    """Добавление заменяет папку по folder_id, удаление возвращает признак."""
    config = AppConfig()
    folder = make_folder(tmp_path)
    config.upsert_folder(folder)
    assert config.get_folder(folder.folder_id) == folder

    config.upsert_folder(replace(folder, label="Новое имя"))
    assert len(config.folders) == 1
    assert config.get_folder(folder.folder_id).label == "Новое имя"

    assert config.remove_folder(folder.folder_id) is True
    assert config.remove_folder(folder.folder_id) is False


def test_folder_by_path(tmp_path: Path) -> None:
    """Поиск папки по локальному пути."""
    config = AppConfig()
    folder = make_folder(tmp_path)
    config.upsert_folder(folder)
    assert config.folder_by_path(str(tmp_path / "server")) == folder
    assert config.folder_by_path(str(tmp_path / "other")) is None


def test_unknown_fields_ignored(tmp_path: Path) -> None:
    """Незнакомые поля не мешают чтению в пределах текущей версии."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 1, "folders": [], "future_field": {"x": 1}}),
        encoding="utf-8",
    )
    assert load_config(path).folders == []


def test_locale_is_optional_and_roundtrips(tmp_path: Path) -> None:
    """Язык интерфейса хранится в конфиге и может быть не задан."""
    assert AppConfig().locale is None

    config = AppConfig(locale="en")
    loaded = load_config(save_config(config, tmp_path / "config.json"))
    assert loaded.locale == "en"


def test_invalid_locale_rejected() -> None:
    """Некорректный код языка не принимается."""
    with pytest.raises(ConfigError, match="языка"):
        AppConfig(locale="Deutsch!").validate()
    with pytest.raises(ConfigError, match="языка"):
        AppConfig(locale="").validate()


def test_locale_must_be_string(tmp_path: Path) -> None:
    """Поле locale должно быть строкой."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 1, "folders": [], "locale": 5}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="строкой"):
        load_config(path)


def test_syncmeta_dir_roundtrip(tmp_path: Path) -> None:
    """Переопределение каталога _syncmeta сохраняется."""
    config = AppConfig(syncmeta_dir=str(tmp_path / "meta"))
    path = save_config(config, tmp_path / "config.json")
    assert load_config(path).syncmeta_dir == str(tmp_path / "meta")


def test_relative_syncmeta_rejected() -> None:
    """Каталог _syncmeta должен быть абсолютным."""
    config = AppConfig(syncmeta_dir="meta")
    with pytest.raises(ConfigError, match="абсолютным"):
        config.validate()


def test_syncthing_validation() -> None:
    """URL и таймаут проверяются."""
    with pytest.raises(ConfigError, match="URL"):
        SyncthingConfig(url="ftp://localhost").validate()
    with pytest.raises(ConfigError, match="Таймаут"):
        SyncthingConfig(timeout=0).validate()


def test_new_folder_id_is_valid() -> None:
    """Генератор выдаёт 32 hex-символа."""
    folder_id = new_folder_id()
    assert len(folder_id) == 32
    int(folder_id, 16)


def test_ui_preferences_defaults() -> None:
    """Оформление по умолчанию: системная тема и раздел папок."""
    config = AppConfig()
    assert config.theme == DEFAULT_THEME
    assert config.accent is None
    assert config.colorblind is False
    assert config.window_geometry is None
    assert config.last_section == DEFAULT_SECTION


def test_ui_preferences_roundtrip(tmp_path: Path) -> None:
    """Тема, акцент, геометрия и раздел сохраняются без потерь."""
    config = AppConfig(
        theme="oled",
        accent="#12AB34",
        colorblind=True,
        window_geometry="AAAA",
        last_section="log",
    )
    loaded = load_config(save_config(config, tmp_path / "config.json"))

    assert loaded.theme == "oled"
    assert loaded.accent == "#12AB34"
    assert loaded.colorblind is True
    assert loaded.window_geometry == "AAAA"
    assert loaded.last_section == "log"


def test_missing_ui_preferences_use_defaults(tmp_path: Path) -> None:
    """Старый конфиг без полей оформления читается с умолчаниями."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": 1, "folders": []}), encoding="utf-8")
    loaded = load_config(path)

    assert loaded.theme == DEFAULT_THEME
    assert loaded.accent is None
    assert loaded.colorblind is False
    assert loaded.last_section == DEFAULT_SECTION
    assert loaded.allow_unsigned_plugins is False


def test_allow_unsigned_plugins_roundtrip(tmp_path: Path) -> None:
    """Разрешение неподписанных плагинов сохраняется в конфигурации."""
    config = AppConfig(allow_unsigned_plugins=True)
    loaded = load_config(save_config(config, tmp_path / "config.json"))

    assert loaded.allow_unsigned_plugins is True


def test_allow_unsigned_plugins_must_be_bool() -> None:
    """Флаг неподписанных плагинов не принимает строки и числа."""
    with pytest.raises(ConfigError, match="логическим"):
        AppConfig(allow_unsigned_plugins="yes").validate()  # type: ignore[arg-type]


@pytest.mark.parametrize("theme", ["", "Dark!", "тема", 5, None])
def test_invalid_theme_rejected(theme: object) -> None:
    """Тема должна быть коротким машинным именем."""
    with pytest.raises(ConfigError, match="тем"):
        AppConfig(theme=theme).validate()  # type: ignore[arg-type]


@pytest.mark.parametrize("accent", ["red", "#12345", "#1234567", "12ab34"])
def test_invalid_accent_rejected(accent: str) -> None:
    """Акцент допускается только в формате #rrggbb."""
    with pytest.raises(ConfigError, match="акцент"):
        AppConfig(accent=accent).validate()


def test_colorblind_must_be_bool() -> None:
    """Флаг режима для дальтоников не принимает строки и числа."""
    with pytest.raises(ConfigError, match="логическим"):
        AppConfig(colorblind="yes").validate()  # type: ignore[arg-type]


def test_geometry_must_be_string() -> None:
    """Геометрия окна хранится строкой base64."""
    with pytest.raises(ConfigError, match="строкой"):
        AppConfig(window_geometry=123).validate()  # type: ignore[arg-type]


@pytest.mark.parametrize("section", ["", "Folders!", "раздел"])
def test_invalid_section_rejected(section: str) -> None:
    """Раздел интерфейса проверяется по формату."""
    with pytest.raises(ConfigError, match="раздел"):
        AppConfig(last_section=section).validate()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("theme", 5),
        ("accent", 5),
        ("colorblind", "yes"),
        ("window_geometry", 5),
        ("last_section", 5),
        ("allow_unsigned_plugins", "yes"),
    ],
)
def test_ui_preferences_types_checked_on_load(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    """Некорректные типы полей оформления не доходят до валидации."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"version": 1, "folders": [], field: value}),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        load_config(path)
