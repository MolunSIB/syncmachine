"""Тесты запуска и остановки сервера Minecraft (шаг 10)."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Any

import pytest

from core.errors import PluginError
from core.plugin_base import PluginContext
from plugins.minecraft.errors import MinecraftError
from plugins.minecraft.plugin import MinecraftPlugin
from plugins.minecraft.server_process import ServerProcess, build_command, is_port_open

FOLDER_ID = "2" * 32
IS_WINDOWS = os.name == "nt"


def free_port() -> int:
    """Свободный TCP-порт на локальной машине."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def write_script(folder: Path, name: str) -> Path:
    """Скрипт запуска, который завершается после команды ``stop`` в stdin."""
    path = folder / name
    if name.endswith((".bat", ".cmd")):
        content = f'@echo off\r\n"{sys.executable}" -c "import sys; sys.stdin.readline()"\r\n'
    else:
        content = f'#!/bin/sh\nexec "{sys.executable}" -c "import sys; sys.stdin.readline()"\n'
    path.write_text(content, encoding="utf-8")
    return path


def script_name() -> str:
    """Имя скрипта для текущей платформы."""
    return "start.bat" if IS_WINDOWS else "start.sh"


def make_context(folder: Path, **settings: Any) -> PluginContext:
    """Контекст папки для действий плагина."""
    values: dict[str, Any] = {
        "role": "host",
        "server_jar": "",
        "start_script": script_name(),
        "memory_mb": 1024,
        "port": free_port(),
    }
    values.update(settings)
    return PluginContext(folder_id=FOLDER_ID, folder_path=folder, folder_settings=values)


def action(plugin: MinecraftPlugin, action_id: str):
    """Действие плагина по идентификатору."""
    for item in plugin.register_actions():
        if item.action_id == action_id:
            return item
    raise AssertionError(f"нет действия {action_id}")


def test_build_command_jar(tmp_path: Path) -> None:
    """Без скрипта собирается команда java с памятью и jar-файлом."""
    settings = {
        "server_jar": "server.jar",
        "java_path": "C:/Java/bin/java.exe",
        "memory_mb": 2048,
        "port": 25565,
    }

    command = build_command(tmp_path, settings)

    assert command == [
        "C:/Java/bin/java.exe",
        "-Xms2048M",
        "-Xmx2048M",
        "-jar",
        str(tmp_path / "server.jar"),
        "nogui",
    ]


def test_build_command_requires_jar(tmp_path: Path) -> None:
    """Без jar и скрипта команда не собирается."""
    with pytest.raises(MinecraftError):
        build_command(tmp_path, {"memory_mb": 1024})


@pytest.mark.skipif(not IS_WINDOWS, reason="bat-скрипты проверяются на Windows")
def test_build_command_bat(tmp_path: Path) -> None:
    """Скрипт .bat запускается через cmd /c."""
    command = build_command(tmp_path, {"start_script": "start.bat"})

    assert command == ["cmd", "/c", str(tmp_path / "start.bat")]


@pytest.mark.skipif(IS_WINDOWS, reason="sh-скрипты проверяются на POSIX")
def test_build_command_sh(tmp_path: Path) -> None:
    """Скрипт .sh запускается через sh."""
    command = build_command(tmp_path, {"start_script": "start.sh"})

    assert command == ["sh", str(tmp_path / "start.sh")]


def test_build_command_wrong_platform(tmp_path: Path) -> None:
    """Скрипт чужой платформы отвергается."""
    foreign = "start.sh" if IS_WINDOWS else "start.bat"

    with pytest.raises(MinecraftError):
        build_command(tmp_path, {"start_script": foreign})


def test_server_process_lifecycle(tmp_path: Path) -> None:
    """Процесс запускается, виден как живой и останавливается командой stop."""
    server = ServerProcess()
    command = [sys.executable, "-c", "import sys; sys.stdin.readline()"]

    pid = server.start(tmp_path, command)

    assert pid > 0
    assert server.pid == pid
    assert server.is_running()

    with pytest.raises(MinecraftError):
        server.start(tmp_path, command)

    server.stop(timeout=10)

    assert not server.is_running()
    assert server.pid is None
    with pytest.raises(MinecraftError):
        server.stop()


def test_action_start_and_stop(tmp_path: Path) -> None:
    """Действия start/stop поднимают и гасят сервер."""
    write_script(tmp_path, script_name())
    plugin = MinecraftPlugin()
    context = make_context(tmp_path)

    started = action(plugin, "start").run(context)
    assert "PID" in started
    assert plugin._server.is_running()

    stopped = action(plugin, "stop").run(context)
    assert stopped
    assert not plugin._server.is_running()


def test_action_stop_without_server(tmp_path: Path) -> None:
    """Остановка незапущенного сервера — понятная ошибка."""
    plugin = MinecraftPlugin()
    context = make_context(tmp_path)

    with pytest.raises(MinecraftError):
        action(plugin, "stop").run(context)


def test_action_requires_host(tmp_path: Path) -> None:
    """Получатель мира не запускает сервер."""
    write_script(tmp_path, script_name())
    plugin = MinecraftPlugin()
    context = make_context(tmp_path, role="receiver")

    with pytest.raises(MinecraftError):
        action(plugin, "start").run(context)


def test_action_start_runs_checks(tmp_path: Path) -> None:
    """Не прошедшие проверки блокируют запуск."""
    plugin = MinecraftPlugin()
    context = make_context(tmp_path, start_script="missing.bat")

    with pytest.raises(Exception) as error:
        action(plugin, "start").run(context)

    assert not isinstance(error.value, MinecraftError)


def test_is_port_open(tmp_path: Path) -> None:
    """Открытый порт виден, закрытый — нет."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = int(sock.getsockname()[1])
        assert is_port_open(port)

    assert not is_port_open(port)


def test_invalid_relative_script(tmp_path: Path) -> None:
    """Абсолютный путь к скрипту не принимается."""
    with pytest.raises(PluginError):
        build_command(tmp_path, {"start_script": str(tmp_path / "start.bat")})
