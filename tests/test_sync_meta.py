"""Тесты метаданных папок в ``_syncmeta`` (шаг 9)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from core.config import FolderConfig
from core.errors import PluginError, SyncMetaError
from core.jsonio import write_json_atomic
from core.plugin_base import FieldKind, FieldSpec, FolderPlugin
from core.sync_meta import (
    FolderMeta,
    build_folder_meta,
    deserialize_plugin_settings,
    folder_meta_path,
    list_peer_logins,
    load_folder_meta,
    load_peer_meta,
    save_folder_meta,
)

LOGIN_A = "a" * 16
LOGIN_B = "b" * 16
FOLDER_A = "1" * 32
FOLDER_B = "2" * 32


class MetaPlugin(FolderPlugin):
    """Плагин, который превращает настройки в секцию метаданных."""

    plugin_id = "meta_demo"
    title = "Метаданные"

    def folder_schema(self) -> Sequence[FieldSpec]:
        return (
            FieldSpec("world", "Мир", required=True),
            FieldSpec("port", "Порт", kind=FieldKind.INTEGER, default=25565),
        )

    def serialize_meta(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "world": settings["world"],
            "port": settings.get("port", 25565),
        }

    def deserialize_meta(self, data: object) -> dict[str, Any]:
        base = super().deserialize_meta(data)
        if "world" not in base:
            raise PluginError("в секции нет мира")
        return {
            "world": base["world"],
            "port": base.get("port", 25565),
        }


def make_folder(tmp_path: Path, **overrides: object) -> FolderConfig:
    """Папка с корректными значениями по умолчанию."""
    values: dict[str, object] = {
        "folder_id": FOLDER_A,
        "label": "Сервер",
        "path": str(tmp_path / "server"),
        "plugins": ("meta_demo",),
        "plugin_settings": {"meta_demo": {"world": "world", "port": 25565}},
    }
    values.update(overrides)
    return FolderConfig(**values)


def make_meta(folder_id: str = FOLDER_A, login: str = LOGIN_A) -> FolderMeta:
    """Метаданные без обращения к плагину."""
    return FolderMeta(
        folder_id=folder_id,
        login=login,
        plugins={"meta_demo": {"world": "world"}},
        updated_at="2026-05-01T12:00:00+00:00",
    )


def test_build_serializes_plugin_settings(tmp_path: Path) -> None:
    """Настройки папки уходят в секцию плагина, время фиксируется в UTC."""
    folder = make_folder(tmp_path)

    meta = build_folder_meta(
        folder,
        LOGIN_A,
        {"meta_demo": MetaPlugin()},
        now=datetime(2026, 5, 1, 12, 0, tzinfo=UTC),
    )

    assert meta.folder_id == FOLDER_A
    assert meta.login == LOGIN_A
    assert meta.plugins == {"meta_demo": {"world": "world", "port": 25565}}
    assert meta.updated_at == "2026-05-01T12:00:00+00:00"


def test_build_uses_current_time_by_default(tmp_path: Path) -> None:
    """Без явного времени берётся текущий момент."""
    meta = build_folder_meta(make_folder(tmp_path), LOGIN_A, {"meta_demo": MetaPlugin()})

    assert meta.updated_at.endswith("+00:00")


def test_roundtrip(tmp_path: Path) -> None:
    """Сохранённые метаданные читаются без потерь."""
    root = tmp_path / "_syncmeta"
    meta = build_folder_meta(make_folder(tmp_path), LOGIN_A, {"meta_demo": MetaPlugin()})

    path = save_folder_meta(root, meta)
    loaded = load_folder_meta(root, LOGIN_A, FOLDER_A)

    assert path.is_file()
    assert loaded == meta


def test_path_layout(tmp_path: Path) -> None:
    """Путь строго соответствует схеме ``peers/<login>/folders/<folder_id>.json``."""
    root = tmp_path / "_syncmeta"
    path = folder_meta_path(root, LOGIN_A, FOLDER_A)

    assert path == root / "peers" / LOGIN_A / "folders" / f"{FOLDER_A}.json"


def test_local_path_is_not_written(tmp_path: Path) -> None:
    """Локальный путь папки не попадает в общий файл."""
    root = tmp_path / "_syncmeta"
    meta = build_folder_meta(make_folder(tmp_path), LOGIN_A, {"meta_demo": MetaPlugin()})
    path = save_folder_meta(root, meta)

    text = path.read_text(encoding="utf-8")
    assert str(tmp_path / "server") not in text
    assert "path" not in text


def test_overwrite_is_atomic(tmp_path: Path) -> None:
    """Повторная запись заменяет файл и не оставляет временных копий."""
    root = tmp_path / "_syncmeta"
    first = build_folder_meta(make_folder(tmp_path), LOGIN_A, {"meta_demo": MetaPlugin()})
    save_folder_meta(root, first)

    second = build_folder_meta(
        make_folder(tmp_path, plugin_settings={"meta_demo": {"world": "nether"}}),
        LOGIN_A,
        {"meta_demo": MetaPlugin()},
    )
    save_folder_meta(root, second)

    assert load_folder_meta(root, LOGIN_A, FOLDER_A) == second
    assert list(root.rglob("*.tmp")) == []


def test_missing_file_returns_none(tmp_path: Path) -> None:
    """Отсутствие файла — не ошибка, а отсутствие метаданных."""
    assert load_folder_meta(tmp_path / "_syncmeta", LOGIN_A, FOLDER_A) is None
    assert load_peer_meta(tmp_path / "_syncmeta", LOGIN_A) == ()


def test_corrupt_json(tmp_path: Path) -> None:
    """Невалидный JSON даёт понятную ошибку с путём."""
    root = tmp_path / "_syncmeta"
    path = folder_meta_path(root, LOGIN_A, FOLDER_A)
    path.parent.mkdir(parents=True)
    path.write_text("{oops", encoding="utf-8")

    with pytest.raises(SyncMetaError) as error:
        load_folder_meta(root, LOGIN_A, FOLDER_A)

    assert str(path) in str(error.value)


def test_unsupported_version(tmp_path: Path) -> None:
    """Версия схемы проверяется до чтения полей."""
    root = tmp_path / "_syncmeta"
    path = folder_meta_path(root, LOGIN_A, FOLDER_A)
    write_json_atomic(
        path,
        {
            "version": 99,
            "folder_id": FOLDER_A,
            "login": LOGIN_A,
            "updated_at": "2026-05-01T12:00:00+00:00",
            "plugins": {},
        },
    )

    with pytest.raises(SyncMetaError):
        load_folder_meta(root, LOGIN_A, FOLDER_A)


def test_missing_field(tmp_path: Path) -> None:
    """Обязательное поле не может отсутствовать."""
    root = tmp_path / "_syncmeta"
    path = folder_meta_path(root, LOGIN_A, FOLDER_A)
    write_json_atomic(
        path,
        {
            "version": 1,
            "folder_id": FOLDER_A,
            "updated_at": "2026-05-01T12:00:00+00:00",
            "plugins": {},
        },
    )

    with pytest.raises(SyncMetaError):
        load_folder_meta(root, LOGIN_A, FOLDER_A)


def test_folder_id_mismatch(tmp_path: Path) -> None:
    """Файл, описывающий другую папку, не принимается."""
    root = tmp_path / "_syncmeta"
    path = folder_meta_path(root, LOGIN_A, FOLDER_A)
    write_json_atomic(path, make_meta(folder_id=FOLDER_B).to_dict())

    with pytest.raises(SyncMetaError):
        load_folder_meta(root, LOGIN_A, FOLDER_A)


def test_login_mismatch(tmp_path: Path) -> None:
    """Файл, принадлежащий другому пиру, не принимается."""
    root = tmp_path / "_syncmeta"
    path = folder_meta_path(root, LOGIN_A, FOLDER_A)
    write_json_atomic(path, make_meta(login=LOGIN_B).to_dict())

    with pytest.raises(SyncMetaError):
        load_folder_meta(root, LOGIN_A, FOLDER_A)


def test_peer_isolation(tmp_path: Path) -> None:
    """Один и тот же folder_id у разных пиров не смешивается."""
    root = tmp_path / "_syncmeta"
    save_folder_meta(root, make_meta(login=LOGIN_A))
    save_folder_meta(
        root,
        replace(make_meta(login=LOGIN_B), plugins={"meta_demo": {"world": "other"}}),
    )

    assert load_folder_meta(root, LOGIN_A, FOLDER_A) == make_meta(login=LOGIN_A)
    assert load_folder_meta(root, LOGIN_B, FOLDER_A) == replace(
        make_meta(login=LOGIN_B), plugins={"meta_demo": {"world": "other"}}
    )
    assert list_peer_logins(root) == (LOGIN_A, LOGIN_B)


def test_load_peer_meta_sorted_and_ignores_service_files(tmp_path: Path) -> None:
    """Читаются только файлы папок, в порядке folder_id."""
    root = tmp_path / "_syncmeta"
    save_folder_meta(root, make_meta(folder_id=FOLDER_B))
    save_folder_meta(root, make_meta(folder_id=FOLDER_A))
    directory = folder_meta_path(root, LOGIN_A, FOLDER_A).parent
    (directory / "notes.txt").write_text("не метаданные", encoding="utf-8")
    (directory / f".{FOLDER_A}.json.tmp").write_text("{}", encoding="utf-8")

    metas = load_peer_meta(root, LOGIN_A)

    assert [meta.folder_id for meta in metas] == [FOLDER_A, FOLDER_B]


def test_list_peer_logins_ignores_invalid_directories(tmp_path: Path) -> None:
    """Каталоги с некорректным именем не считаются пирами."""
    root = tmp_path / "_syncmeta"
    (root / "peers" / LOGIN_A / "folders").mkdir(parents=True)
    (root / "peers" / "not-a-login" / "folders").mkdir(parents=True)
    (root / "peers" / "file.txt").write_text("", encoding="utf-8")

    assert list_peer_logins(root) == (LOGIN_A,)
    assert list_peer_logins(tmp_path / "missing") == ()


def test_invalid_login(tmp_path: Path) -> None:
    """Некорректный логин отвергается до построения пути."""
    root = tmp_path / "_syncmeta"
    with pytest.raises(SyncMetaError):
        folder_meta_path(root, "xyz", FOLDER_A)
    with pytest.raises(SyncMetaError):
        build_folder_meta(make_folder(tmp_path), "xyz", {"meta_demo": MetaPlugin()})
    with pytest.raises(SyncMetaError):
        load_peer_meta(root, "xyz")


def test_invalid_folder_id(tmp_path: Path) -> None:
    """Некорректный folder_id отвергается."""
    with pytest.raises(SyncMetaError):
        folder_meta_path(tmp_path / "_syncmeta", LOGIN_A, "xyz")


def test_unknown_plugin_on_build(tmp_path: Path) -> None:
    """Папка не может ссылаться на незагруженный плагин."""
    folder = make_folder(tmp_path, plugins=("ghost",), plugin_settings={"ghost": {}})

    with pytest.raises(SyncMetaError):
        build_folder_meta(folder, LOGIN_A, {"meta_demo": MetaPlugin()})


def test_build_validates_plugin_settings(tmp_path: Path) -> None:
    """Ошибка схемы плагина не теряется при сборке метаданных."""
    folder = make_folder(tmp_path, plugin_settings={"meta_demo": {}})

    with pytest.raises(SyncMetaError) as error:
        build_folder_meta(folder, LOGIN_A, {"meta_demo": MetaPlugin()})

    assert isinstance(error.value.__cause__, PluginError)


def test_plugin_serialize_error_is_preserved(tmp_path: Path) -> None:
    """Исключение плагина при записи сохраняется как причина."""

    class BrokenPlugin(MetaPlugin):
        def folder_schema(self) -> Sequence[FieldSpec]:
            return ()

        def serialize_meta(self, settings: Mapping[str, Any]) -> dict[str, Any]:
            raise RuntimeError("boom")

    folder = make_folder(tmp_path, plugin_settings={"meta_demo": {}})

    with pytest.raises(SyncMetaError) as error:
        build_folder_meta(folder, LOGIN_A, {"meta_demo": BrokenPlugin()})

    assert "boom" in str(error.value)
    assert isinstance(error.value.__cause__, RuntimeError)


def test_deserialize_plugin_settings() -> None:
    """Секции плагинов превращаются в настройки папки."""
    settings = deserialize_plugin_settings(make_meta(), {"meta_demo": MetaPlugin()})

    assert settings == {"meta_demo": {"world": "world", "port": 25565}}


def test_unknown_plugin_on_deserialize() -> None:
    """Секция незагруженного плагина не игнорируется."""
    meta = replace(make_meta(), plugins={"ghost": {}})

    with pytest.raises(SyncMetaError):
        deserialize_plugin_settings(meta, {"meta_demo": MetaPlugin()})


def test_plugin_deserialize_error_is_preserved() -> None:
    """Ошибка разбора секции плагином сохраняется как причина."""
    meta = replace(make_meta(), plugins={"meta_demo": {}})

    with pytest.raises(SyncMetaError) as error:
        deserialize_plugin_settings(meta, {"meta_demo": MetaPlugin()})

    assert isinstance(error.value.__cause__, PluginError)


def test_plugin_section_must_be_object() -> None:
    """Секция плагина обязана быть объектом."""
    data = make_meta().to_dict()
    data["plugins"] = {"meta_demo": []}

    with pytest.raises(SyncMetaError):
        FolderMeta.from_dict(data)


def test_plugins_must_be_object() -> None:
    """Поле plugins обязано быть объектом."""
    data = make_meta().to_dict()
    data["plugins"] = []

    with pytest.raises(SyncMetaError):
        FolderMeta.from_dict(data)


def test_metadata_must_be_object() -> None:
    """Корень файла обязан быть объектом."""
    with pytest.raises(SyncMetaError):
        FolderMeta.from_dict([])


def test_updated_at_must_not_be_empty() -> None:
    """Время обновления не может быть пустым."""
    data = make_meta().to_dict()
    data["updated_at"] = "  "

    with pytest.raises(SyncMetaError):
        FolderMeta.from_dict(data)


def test_save_rejects_invalid_meta(tmp_path: Path) -> None:
    """Перед записью метаданные проверяются."""
    meta = replace(make_meta(), folder_id="broken")

    with pytest.raises(SyncMetaError):
        save_folder_meta(tmp_path / "_syncmeta", meta)
