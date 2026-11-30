"""Тесты настроек, проверок и метаданных плагина Minecraft (шаг 10)."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from core.checks import CheckRegistry
from core.errors import PluginError
from core.plugin_base import PluginContext
from plugins.minecraft.plugin import MINECRAFT_EXCLUDES, MinecraftPlugin
from plugins.minecraft.server_properties import effective_port, read_server_port
from plugins.minecraft.settings import DEFAULT_PORT

FOLDER_ID = "1" * 32


def make_context(tmp_path: Path, **settings: Any) -> PluginContext:
    """Контекст папки с настройками по умолчанию."""
    values: dict[str, Any] = {
        "role": "host",
        "server_jar": "server.jar",
        "memory_mb": 1024,
        "port": 25565,
    }
    values.update(settings)
    return PluginContext(
        folder_id=FOLDER_ID,
        folder_path=tmp_path,
        folder_settings=values,
    )


def run_check(
    plugin: MinecraftPlugin,
    context: PluginContext,
    check_id: str,
) -> tuple[bool, str]:
    """Возвращает результат одной проверки."""
    report = CheckRegistry(plugin).run(context)
    for outcome in report.outcomes:
        if outcome.check_id == check_id:
            return outcome.ok, outcome.message
    raise AssertionError(f"нет проверки {check_id}")


def test_schema_fields() -> None:
    """Схема описывает роль, запуск и локальные пути."""
    schema = MinecraftPlugin().folder_schema()

    assert [spec.key for spec in schema] == [
        "role",
        "server_jar",
        "start_script",
        "java_path",
        "memory_mb",
        "port",
        "porthole_path",
    ]
    assert all(spec.title.strip() for spec in schema)


def test_default_excludes() -> None:
    """Служебные файлы сервера исключаются из манифеста."""
    assert "session.lock" in MINECRAFT_EXCLUDES
    assert "logs/*" in MINECRAFT_EXCLUDES
    assert "crash-reports/*" in MINECRAFT_EXCLUDES


def test_validate_settings_accepts_full(tmp_path: Path) -> None:
    """Корректные относительные пути и локальные пути допустимы."""
    plugin = MinecraftPlugin()
    plugin.validate_settings(
        {
            "role": "host",
            "server_jar": "server.jar",
            "start_script": "start.bat",
            "java_path": str(tmp_path / "java.exe"),
            "memory_mb": 2048,
            "port": 25565,
            "porthole_path": str(tmp_path / "porthole.exe"),
        }
    )


def test_validate_settings_rejects_bad_values() -> None:
    """Роль, пути, скрипт, порт и память проверяются."""
    plugin = MinecraftPlugin()

    with pytest.raises(PluginError):
        plugin.validate_settings({"role": "server"})
    with pytest.raises(PluginError):
        plugin.validate_settings({"server_jar": "/abs/server.jar"})
    with pytest.raises(PluginError):
        plugin.validate_settings({"server_jar": "../server.jar"})
    with pytest.raises(PluginError):
        plugin.validate_settings({"start_script": "start.txt"})
    with pytest.raises(PluginError):
        plugin.validate_settings({"port": 0})
    with pytest.raises(PluginError):
        plugin.validate_settings({"memory_mb": 0})


def test_serialize_meta_excludes_local_paths(tmp_path: Path) -> None:
    """Java и Porthole остаются на машине и не уходят в _syncmeta."""
    plugin = MinecraftPlugin()
    settings = {
        "role": "host",
        "server_jar": "server.jar",
        "start_script": "start.bat",
        "java_path": str(tmp_path / "java.exe"),
        "memory_mb": 2048,
        "port": 25570,
        "porthole_path": str(tmp_path / "porthole.exe"),
    }

    meta = plugin.serialize_meta(settings)

    assert meta == {
        "role": "host",
        "server_jar": "server.jar",
        "start_script": "start.bat",
        "memory_mb": 2048,
        "port": 25570,
    }


def test_deserialize_meta() -> None:
    """Переносимые поля читаются, локальные не появляются."""
    plugin = MinecraftPlugin()

    meta = plugin.deserialize_meta({"role": "receiver", "server_jar": "server.jar", "port": 25570})

    assert meta == {"role": "receiver", "server_jar": "server.jar", "port": 25570}


def test_deserialize_meta_rejects_bad_values() -> None:
    """Неизвестная роль и неверные типы отвергаются."""
    plugin = MinecraftPlugin()

    with pytest.raises(PluginError):
        plugin.deserialize_meta({"role": "server"})
    with pytest.raises(PluginError):
        plugin.deserialize_meta({"role": "host", "port": "25565"})
    with pytest.raises(PluginError):
        plugin.deserialize_meta(["role"])


def test_read_server_port(tmp_path: Path) -> None:
    """Порт читается из server.properties с комментариями и пробелами."""
    path = tmp_path / "server.properties"

    path.write_text("# comment\nserver-port=25566\nmotd=Test\n", encoding="utf-8")
    assert read_server_port(tmp_path) == 25566

    path.write_text("server-port = 25567\n", encoding="utf-8")
    assert read_server_port(tmp_path) == 25567

    path.write_text("motd=Test\n", encoding="utf-8")
    assert read_server_port(tmp_path) is None

    path.write_text("server-port=abc\n", encoding="utf-8")
    assert read_server_port(tmp_path) is None

    path.write_text("server-port=70000\n", encoding="utf-8")
    assert read_server_port(tmp_path) is None

    assert read_server_port(tmp_path / "missing") is None


def test_effective_port_prefers_server_properties(tmp_path: Path) -> None:
    """Порт из файла сервера важнее поля настроек."""
    path = tmp_path / "server.properties"

    path.write_text("server-port=25580\n", encoding="utf-8")
    assert effective_port(tmp_path, 25581) == 25580

    path.unlink()
    assert effective_port(tmp_path, 25581) == 25581

    path.write_text("server-port=bad\n", encoding="utf-8")
    assert effective_port(tmp_path, 25581) == 25581

    assert effective_port(tmp_path, None) == DEFAULT_PORT


def test_check_java_skipped_for_script(tmp_path: Path) -> None:
    """При запуске через скрипт Java проверяет сам скрипт."""
    context = make_context(tmp_path, start_script="start.bat")
    ok, _ = run_check(MinecraftPlugin(), context, "java")
    assert ok


def test_check_java_missing_path(tmp_path: Path) -> None:
    """Несуществующий java_path — провал."""
    context = make_context(tmp_path, java_path=str(tmp_path / "missing-java.exe"))
    ok, message = run_check(MinecraftPlugin(), context, "java")
    assert not ok
    assert str(tmp_path / "missing-java.exe") in message


def test_check_java_existing_path(tmp_path: Path) -> None:
    """Существующий java_path проходит проверку."""
    java = tmp_path / "java.exe"
    java.write_text("", encoding="utf-8")
    context = make_context(tmp_path, java_path=str(java))
    ok, _ = run_check(MinecraftPlugin(), context, "java")
    assert ok


def test_check_java_from_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Без java_path Java ищется в PATH."""
    monkeypatch.setattr("plugins.minecraft.checks.shutil.which", lambda name: None)
    ok, _ = run_check(MinecraftPlugin(), make_context(tmp_path), "java")
    assert not ok

    monkeypatch.setattr(
        "plugins.minecraft.checks.shutil.which",
        lambda name: "C:/Java/bin/java.exe",
    )
    ok, _ = run_check(MinecraftPlugin(), make_context(tmp_path), "java")
    assert ok


def test_check_files_jar(tmp_path: Path) -> None:
    """Jar-файл должен существовать."""
    context = make_context(tmp_path)
    ok, _ = run_check(MinecraftPlugin(), context, "files")
    assert not ok

    (tmp_path / "server.jar").write_text("", encoding="utf-8")
    ok, _ = run_check(MinecraftPlugin(), context, "files")
    assert ok


def test_check_files_not_configured(tmp_path: Path) -> None:
    """Нужен jar или скрипт запуска."""
    context = make_context(tmp_path, server_jar="", start_script="")
    ok, _ = run_check(MinecraftPlugin(), context, "files")
    assert not ok


def test_check_files_script(tmp_path: Path) -> None:
    """Скрипт запуска должен существовать и иметь известный суффикс."""
    import os

    name = "start.bat" if os.name == "nt" else "start.sh"
    context = make_context(tmp_path, start_script=name)
    ok, _ = run_check(MinecraftPlugin(), context, "files")
    assert not ok

    (tmp_path / name).write_text("", encoding="utf-8")
    ok, _ = run_check(MinecraftPlugin(), context, "files")
    assert ok

    bad = make_context(tmp_path, start_script="start.txt")
    ok, _ = run_check(MinecraftPlugin(), bad, "files")
    assert not ok


def test_check_properties(tmp_path: Path) -> None:
    """Некорректный server-port виден как провал, отсутствие файла — нет."""
    context = make_context(tmp_path)
    ok, _ = run_check(MinecraftPlugin(), context, "properties")
    assert ok

    path = tmp_path / "server.properties"
    path.write_text("server-port=25565\n", encoding="utf-8")
    ok, _ = run_check(MinecraftPlugin(), context, "properties")
    assert ok

    path.write_text("server-port=bad\n", encoding="utf-8")
    ok, _ = run_check(MinecraftPlugin(), context, "properties")
    assert not ok


def test_check_port_busy_and_free(tmp_path: Path) -> None:
    """Занятый порт — провал, после освобождения — успех."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        context = make_context(tmp_path, port=port)

        ok, message = run_check(MinecraftPlugin(), context, "port")
        assert not ok
        assert str(port) in message

    ok, _ = run_check(MinecraftPlugin(), context, "port")
    assert ok


def test_receiver_checks_are_skipped(tmp_path: Path) -> None:
    """Получателю мира не нужны Java и файлы сервера."""
    context = make_context(
        tmp_path,
        role="receiver",
        server_jar="missing.jar",
        start_script="missing.bat",
    )
    report = CheckRegistry(MinecraftPlugin()).run(context)

    assert report.ok
    assert len(report.outcomes) == 4
