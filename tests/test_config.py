"""Тесты конфигурации приложения и папок (шаг 4)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from core.config import (
    CONFIG_VERSION,
    AppConfig,
    FolderConfig,
    SyncthingConfig,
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
    path.write_text(json.dumps({"version": 2, "folders": []}), encoding="utf-8")
    with pytest.raises(ConfigError, match="Неподдерживаемая версия"):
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
    """folder_id должен быть UUID без дефисов."""
    folder = make_folder(tmp_path, folder_id="not-a-uuid")
    with pytest.raises(ConfigError, match="folder_id"):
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
