"""Запуск, остановка и мониторинг процесса сервера Minecraft.

Сервер можно запускать как ``java -jar``, так и через относительный
``.bat``/``.cmd``/``.sh``. Вывод процесса пишется в ``logs/`` — эта папка
исключена из манифеста.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import socket
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Any

import psutil

from core.i18n import tr

from .errors import MinecraftError
from .settings import (
    DEFAULT_MEMORY_MB,
    ensure_relative,
    text,
    validate_settings,
)

logger = logging.getLogger(__name__)

SERVER_LOG_NAME = "syncmachine-server.log"
STOP_COMMAND = b"stop\n"


def is_port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.2) -> bool:
    """Проверяет, слушает ли кто-то TCP-порт."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def build_command(folder_path: Path, settings: Mapping[str, Any]) -> list[str]:
    """Собирает команду запуска: скрипт или ``java -jar``."""
    validate_settings(settings)

    script = text(settings.get("start_script"))
    if script:
        path = ensure_relative("start_script", script)
        absolute = Path(folder_path) / path
        suffix = path.suffix.lower()
        if suffix in (".bat", ".cmd"):
            if os.name != "nt":
                raise MinecraftError(tr("plugin.minecraft.error.script_platform", path=script))
            return ["cmd", "/c", str(absolute)]
        if suffix == ".sh":
            if os.name == "nt":
                raise MinecraftError(tr("plugin.minecraft.error.script_platform", path=script))
            return ["sh", str(absolute)]
        raise MinecraftError(tr("plugin.minecraft.error.script_type", path=script))

    jar = text(settings.get("server_jar"))
    if not jar:
        raise MinecraftError(tr("plugin.minecraft.error.files_not_configured"))
    jar_path = ensure_relative("server_jar", jar)
    java = text(settings.get("java_path")) or shutil.which("java") or "java"
    memory = settings.get("memory_mb", DEFAULT_MEMORY_MB)
    return [
        java,
        f"-Xms{memory}M",
        f"-Xmx{memory}M",
        "-jar",
        str(Path(folder_path) / jar_path),
        "nogui",
    ]


class ServerProcess:
    """Один процесс сервера, запущенный приложением."""

    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._log: IO[bytes] | None = None

    @property
    def pid(self) -> int | None:
        """PID живого процесса или ``None``."""
        if not self.is_running() or self._process is None:
            return None
        return self._process.pid

    def is_running(self) -> bool:
        """Процесс запущен и ещё не завершился."""
        if self._process is None:
            return False
        if self._process.poll() is None:
            return True
        self._cleanup()
        return False

    def start(self, folder_path: Path, command: Sequence[str]) -> int:
        """Запускает команду в папке сервера и возвращает PID."""
        if self.is_running():
            raise MinecraftError(tr("plugin.minecraft.error.already_running"))

        log_path = Path(folder_path) / "logs" / SERVER_LOG_NAME
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = log_path.open("ab")
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            process = subprocess.Popen(
                list(command),
                cwd=folder_path,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                **kwargs,
            )
        except OSError as exc:
            log.close()
            raise MinecraftError(tr("plugin.minecraft.error.start_failed", error=exc)) from exc

        self._process = process
        self._log = log
        logger.info(tr("plugin.minecraft.log.started", pid=process.pid))
        return process.pid

    def stop(self, timeout: float = 30.0) -> None:
        """Останавливает сервер командой ``stop``, затем завершает процесс."""
        if not self.is_running() or self._process is None:
            raise MinecraftError(tr("plugin.minecraft.error.not_running"))

        process = self._process
        try:
            if process.stdin is not None:
                process.stdin.write(STOP_COMMAND)
                process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _terminate_tree(process)

        self._cleanup()
        logger.info(tr("plugin.minecraft.log.stopped"))

    def _cleanup(self) -> None:
        if self._log is not None:
            with contextlib.suppress(OSError):
                self._log.close()
            self._log = None
        self._process = None


def _terminate_tree(process: subprocess.Popen[bytes]) -> None:
    """Завершает процесс вместе с дочерними java-процессами."""
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return

    for child in children:
        _terminate(child)
    _terminate(parent)
    _, alive = psutil.wait_procs([parent, *children], timeout=5)
    for item in alive:
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            item.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=5)


def _terminate(process: psutil.Process) -> None:
    with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
        process.terminate()
