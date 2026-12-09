"""Тесты указателя каталогов первого запуска."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core import bootstrap
from core.bootstrap import BootstrapConfig
from core.errors import BootstrapError
from core.plugin_registry import PLUGINS_ENV_VAR
from core.syncthing_install import syncthing_binary_name


def make_config(tmp_path: Path, source: str = "embedded") -> BootstrapConfig:
    """Конфигурация с абсолютными путями внутри временного каталога."""
    return BootstrapConfig(
        data_dir=str(tmp_path / "data"),
        plugins_dir=str(tmp_path / "plugins"),
        syncthing_dir=str(tmp_path / "syncthing"),
        syncthing_source=source,
    )


def test_default_config_uses_absolute_paths() -> None:
    """Пути по умолчанию абсолютные, источник — встроенный Syncthing."""
    config = bootstrap.default_bootstrap_config()

    assert Path(config.data_dir).is_absolute()
    assert Path(config.plugins_dir).is_absolute()
    assert Path(config.syncthing_dir).is_absolute()
    assert config.syncthing_source == bootstrap.DEFAULT_SOURCE


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    """Сохранённый указатель читается без потерь."""
    path = tmp_path / "bootstrap.json"
    config = make_config(tmp_path, source="downloaded")

    saved = bootstrap.save_bootstrap(config, path)

    assert saved == path
    assert bootstrap.load_bootstrap(path) == config
    assert bootstrap.is_configured(path)


def test_missing_pointer_means_first_run(tmp_path: Path) -> None:
    """Отсутствие файла не считается ошибкой."""
    assert bootstrap.load_bootstrap(tmp_path / "bootstrap.json") is None
    assert not bootstrap.is_configured(tmp_path / "bootstrap.json")


def test_pointer_with_invalid_json_is_reported(tmp_path: Path) -> None:
    """Повреждённый JSON превращается в доменную ошибку."""
    path = tmp_path / "bootstrap.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(BootstrapError):
        bootstrap.load_bootstrap(path)


def test_pointer_without_version_is_rejected(tmp_path: Path) -> None:
    """Версия формата обязательна."""
    path = tmp_path / "bootstrap.json"
    path.write_text(json.dumps({"data_dir": str(tmp_path)}), encoding="utf-8")

    with pytest.raises(BootstrapError):
        bootstrap.load_bootstrap(path)


def test_portable_config_uses_relative_paths(tmp_path: Path) -> None:
    """Переносимый указатель хранит относительные пути и работает после переноса."""
    config = bootstrap.portable_config(tmp_path)
    path = tmp_path / "bootstrap.json"

    bootstrap.save_bootstrap(config, path)
    loaded = bootstrap.load_bootstrap(path)

    assert loaded is not None
    assert loaded.is_portable
    assert loaded.data_path == tmp_path
    assert loaded.plugins_path == tmp_path / "plugins"
    assert loaded.syncthing_executable == tmp_path / "syncthing" / syncthing_binary_name()
    assert json.loads(path.read_text(encoding="utf-8"))["data_dir"] == "."


def test_recover_existing_config_finds_data_without_pointer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Данные без bootstrap.json не заставляют проходить мастер заново."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text("{}", encoding="utf-8")
    profile_config = BootstrapConfig(
        data_dir=str(data),
        plugins_dir=str(data / "plugins"),
        syncthing_dir=str(data / "syncthing"),
    )
    monkeypatch.setattr(bootstrap, "portable_data_dir", lambda: tmp_path / "portable")
    monkeypatch.setattr(bootstrap, "default_bootstrap_config", lambda: profile_config)
    monkeypatch.setattr(
        bootstrap, "bootstrap_path", lambda: tmp_path / "profile" / "bootstrap.json"
    )
    monkeypatch.setattr(
        bootstrap,
        "portable_bootstrap_path",
        lambda: tmp_path / "portable" / "bootstrap.json",
    )

    recovered = bootstrap.recover_existing_config()

    assert recovered is not None
    assert recovered.data_path == data
    assert (tmp_path / "profile" / "bootstrap.json").is_file()


def test_ensure_managed_syncthing_restores_missing_binary(tmp_path: Path) -> None:
    """Удалённый каталог данных не оставляет приложение без Syncthing."""
    bundled = tmp_path / "bundled" / syncthing_binary_name()
    bundled.parent.mkdir()
    bundled.write_bytes(b"binary")
    config = make_config(tmp_path)

    restored = bootstrap.ensure_managed_syncthing(config, bundled=bundled)

    assert restored == config.syncthing_executable
    assert restored.read_bytes() == b"binary"


def test_relocate_data_copies_and_writes_pointer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Перенос данных копирует файлы до переключения указателя."""
    source = tmp_path / "data"
    source.mkdir()
    (source / "config.json").write_text("{}", encoding="utf-8")
    config = BootstrapConfig(
        data_dir=str(source),
        plugins_dir=str(source / "plugins"),
        syncthing_dir=str(source / "syncthing"),
    )
    pointer = tmp_path / "profile" / "bootstrap.json"
    monkeypatch.setattr(bootstrap, "bootstrap_path", lambda: pointer)
    monkeypatch.setattr(
        bootstrap,
        "portable_bootstrap_path",
        lambda: tmp_path / "portable" / "bootstrap.json",
    )
    target = tmp_path / "new-data"

    moved, saved_path = bootstrap.relocate_data(config, target, portable=False)

    assert saved_path == pointer
    assert (target / "config.json").is_file()
    assert moved.data_path == target.resolve()
    loaded = bootstrap.load_bootstrap(pointer)
    assert loaded is not None
    assert loaded.data_path == target.resolve()


def test_relocate_data_turns_off_portable_without_moving(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Отключение переносимого режима переключает указатель на абсолютный."""
    portable_root = tmp_path / "portable"
    portable_root.mkdir()
    (portable_root / "config.json").write_text("{}", encoding="utf-8")
    config = BootstrapConfig(
        data_dir=".",
        plugins_dir="plugins",
        syncthing_dir="syncthing",
        base_dir=portable_root,
    )
    pointer = tmp_path / "profile" / "bootstrap.json"
    portable_pointer = portable_root / "bootstrap.json"
    monkeypatch.setattr(bootstrap, "bootstrap_path", lambda: pointer)
    monkeypatch.setattr(bootstrap, "portable_bootstrap_path", lambda: portable_pointer)

    moved, saved_path = bootstrap.relocate_data(
        config,
        portable_root,
        portable=False,
        copy=False,
    )

    assert saved_path == pointer
    assert moved.is_portable is False
    assert moved.data_path == portable_root.resolve()
    assert pointer.is_file()
    assert not portable_pointer.exists()
    loaded = bootstrap.load_bootstrap(pointer)
    assert loaded is not None
    assert loaded.is_portable is False


def test_pointer_with_relative_path_is_rejected(tmp_path: Path) -> None:
    """Относительные пути неоднозначны и не принимаются."""
    with pytest.raises(BootstrapError):
        BootstrapConfig(
            data_dir="relative",
            plugins_dir=str(tmp_path / "plugins"),
            syncthing_dir=str(tmp_path / "syncthing"),
        ).validate()


@pytest.mark.parametrize("source", ["", "portable", "system"])
def test_unknown_source_is_rejected(tmp_path: Path, source: str) -> None:
    """Способ получения Syncthing ограничен известными вариантами."""
    with pytest.raises(BootstrapError):
        make_config(tmp_path, source=source).validate()


def test_unknown_format_version_is_rejected(tmp_path: Path) -> None:
    """Более новая версия указателя не читается молча."""
    config = BootstrapConfig(
        data_dir=str(tmp_path / "data"),
        plugins_dir=str(tmp_path / "plugins"),
        syncthing_dir=str(tmp_path / "syncthing"),
        version=bootstrap.BOOTSTRAP_VERSION + 1,
    )

    with pytest.raises(BootstrapError):
        config.validate()


def test_empty_field_is_rejected_by_from_dict(tmp_path: Path) -> None:
    """Пустые строки в указателе недопустимы."""
    data = make_config(tmp_path).to_dict()
    data["data_dir"] = " "

    with pytest.raises(BootstrapError):
        BootstrapConfig.from_dict(data)


def test_non_object_payload_is_rejected() -> None:
    """Корень файла должен быть объектом."""
    with pytest.raises(BootstrapError):
        BootstrapConfig.from_dict([])


def test_apply_bootstrap_sets_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Остальные модули получают каталоги через окружение."""
    monkeypatch.delenv("SYNCMACHINE_HOME", raising=False)
    monkeypatch.delenv(PLUGINS_ENV_VAR, raising=False)
    config = make_config(tmp_path)

    bootstrap.apply_bootstrap(config)

    assert Path(os.environ["SYNCMACHINE_HOME"]) == config.data_path
    assert Path(os.environ[PLUGINS_ENV_VAR]) == config.plugins_path


def test_ensure_directories_creates_everything(tmp_path: Path) -> None:
    """Каталоги данных, плагинов и Syncthing создаются заранее."""
    config = make_config(tmp_path)

    bootstrap.ensure_directories(config)

    assert config.data_path.is_dir()
    assert config.plugins_path.is_dir()
    assert config.syncthing_path.is_dir()


def test_ensure_directories_reports_file_in_the_way(tmp_path: Path) -> None:
    """Файл вместо каталога даёт понятную ошибку."""
    config = make_config(tmp_path)
    config.data_path.parent.mkdir(parents=True, exist_ok=True)
    config.data_path.write_text("not a directory", encoding="utf-8")

    with pytest.raises(BootstrapError):
        bootstrap.ensure_directories(config)


def test_save_failure_is_wrapped(tmp_path: Path) -> None:
    """Ошибка записи не выходит наружу как OSError."""
    blocker = tmp_path / "blocker"
    blocker.write_text("file", encoding="utf-8")

    with pytest.raises(BootstrapError):
        bootstrap.save_bootstrap(make_config(tmp_path), blocker / "bootstrap.json")


def test_bootstrap_path_lives_in_config_directory() -> None:
    """Указатель лежит в конфигурационном каталоге пользователя."""
    assert bootstrap.bootstrap_path().parent == bootstrap.bootstrap_dir()
    assert bootstrap.bootstrap_path().name == bootstrap.BOOTSTRAP_FILE_NAME


def test_bootstrap_dir_uses_roaming_appdata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Указатель не зависит от локального профиля машины."""
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        bootstrap,
        "user_config_dir",
        lambda *args, **kwargs: calls.append(kwargs) or str(tmp_path),
    )

    assert bootstrap.bootstrap_dir() == tmp_path.resolve()
    assert calls == [{"appauthor": False, "roaming": True}]


def test_executable_path_uses_platform_name(tmp_path: Path) -> None:
    """Имя управляемого бинарника зависит от платформы."""
    config = make_config(tmp_path)

    assert config.syncthing_executable.parent == config.syncthing_path
    assert config.syncthing_executable.name in {"syncthing.exe", "syncthing"}
