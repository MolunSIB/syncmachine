"""Управление собственным процессом Syncthing.

Приложение хранит рядом с бинарником отдельный ``config.xml``, поэтому не
зависит от системной установки и не трогает чужие настройки. При первом
запуске конфигурация создаётся командой ``syncthing generate``, затем из неё
читаются адрес GUI и API-ключ.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil
import requests

from core.config import SyncthingConfig
from core.errors import SyncthingProcessError
from core.i18n import tr
from core.syncthing_install import syncthing_binary_name

logger = logging.getLogger(__name__)

DEFAULT_GUI_ADDRESS = "127.0.0.1:8384"
DEFAULT_STARTUP_TIMEOUT = 30.0
DEFAULT_REQUEST_TIMEOUT = 10.0
POLL_INTERVAL = 0.25
SHUTDOWN_TIMEOUT = 10.0


@dataclass(frozen=True)
class ManagedSyncthingSettings:
    """Параметры, которые приложение передаёт клиенту REST API."""

    url: str
    api_key: str
    address: str


class SyncthingManager:
    """Запускает, проверяет и останавливает управляемый Syncthing."""

    def __init__(
        self,
        home: Path,
        executable: Path | None = None,
        *,
        gui_address: str = DEFAULT_GUI_ADDRESS,
        startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        runner: Callable[..., Any] = subprocess.run,
        popen: Callable[..., Any] = subprocess.Popen,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.home = Path(home).expanduser()
        self.executable = (
            Path(executable) if executable is not None else (self.home / syncthing_binary_name())
        )
        self.gui_address = gui_address
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self._runner = runner
        self._popen = popen
        self._sleep = sleep
        self._monotonic = monotonic
        self._process: Any | None = None
        self._settings: ManagedSyncthingSettings | None = None
        self._log_handle: Any | None = None

    @property
    def config_path(self) -> Path:
        """Путь к конфигурации Syncthing."""
        return self.home / "config.xml"

    @property
    def log_path(self) -> Path:
        """Путь к журналу процесса Syncthing."""
        return self.home / "syncthing.log"

    @property
    def settings(self) -> ManagedSyncthingSettings | None:
        """Прочитанные адрес и API-ключ, если конфигурация уже создана."""
        return self._settings

    def ensure_initialized(self) -> ManagedSyncthingSettings:
        """Создаёт конфигурацию при необходимости и читает её параметры."""
        self.home.mkdir(parents=True, exist_ok=True)
        if not self.config_path.is_file():
            command = [str(self.executable), "generate", f"--home={self.home}"]
            try:
                completed = self._runner(
                    command,
                    cwd=str(self.home),
                    capture_output=True,
                    text=True,
                    timeout=60,
                    creationflags=_creation_flags(),
                )
            except OSError as exc:
                raise SyncthingProcessError(
                    tr("error.syncthing_process.generate_failed", error=exc)
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise SyncthingProcessError(tr("error.syncthing_process.generate_timeout")) from exc
            returncode = getattr(completed, "returncode", 1)
            if returncode != 0:
                detail = getattr(completed, "stderr", "") or getattr(completed, "stdout", "")
                raise SyncthingProcessError(
                    tr(
                        "error.syncthing_process.generate_exit",
                        code=returncode,
                        error=str(detail).strip(),
                    )
                )
            if not self.config_path.is_file():
                raise SyncthingProcessError(
                    tr("error.syncthing_process.config_missing", path=self.config_path)
                )
        self._settings = parse_config(self.config_path)
        return self._settings

    def app_config(self) -> SyncthingConfig:
        """Параметры для ``SyncthingClient``."""
        settings = self.ensure_initialized()
        return SyncthingConfig(
            url=settings.url,
            api_key=settings.api_key,
            timeout=self.request_timeout,
        )

    def command(self) -> list[str]:
        """Команда запуска Syncthing с отдельным домашним каталогом.

        ``--no-restart`` не даёт Syncthing перезапустить себя после смены
        конфигурации, а ``--no-upgrade`` запрещает автообновление, которое
        подменяло бинарник и оставляло процесс после закрытия приложения.
        """
        return [
            str(self.executable),
            "serve",
            f"--home={self.home}",
            "--no-browser",
            "--no-restart",
            "--no-upgrade",
            f"--gui-address={self.gui_address}",
        ]

    def is_running(self) -> bool:
        """Жив ли запущенный этим менеджером процесс."""
        process = self._process
        return process is not None and process.poll() is None

    def is_ready(self) -> bool:
        """Отвечает ли REST API прямо сейчас, без ожидания и опроса.

        Метод используется интерфейсом, чтобы показывать ход запуска и не
        выдавать ошибку, пока Syncthing ещё поднимается.
        """
        process = self._process
        if process is not None and process.poll() is not None:
            return False
        settings = self._settings
        if settings is None:
            try:
                settings = self.ensure_initialized()
            except (OSError, SyncthingProcessError):
                return False
        try:
            response = requests.get(
                f"{settings.url}/rest/noauth/health",
                timeout=1,
            )
        except requests.RequestException:
            return False
        return response.status_code == 200

    def start(self, *, wait: bool = True) -> bool:
        """Запускает Syncthing; возвращает True, если процесс создан заново."""
        if self.is_running():
            return False
        settings = self.ensure_initialized()
        self.home.mkdir(parents=True, exist_ok=True)
        try:
            self._log_handle = self.log_path.open("ab")
            process = self._popen(
                self.command(),
                cwd=str(self.home),
                stdin=subprocess.DEVNULL,
                stdout=self._log_handle,
                stderr=subprocess.STDOUT,
                creationflags=_creation_flags(),
            )
        except OSError as exc:
            self._close_log()
            raise SyncthingProcessError(
                tr("error.syncthing_process.start_failed", error=exc)
            ) from exc
        self._process = process
        logger.info(tr("log.syncthing_process.started", pid=getattr(process, "pid", "?")))

        if wait and not self._wait_until_ready(settings):
            self.stop(graceful=False)
            raise SyncthingProcessError(
                tr(
                    "error.syncthing_process.start_timeout",
                    seconds=self.startup_timeout,
                )
            )
        return True

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        """Ждёт ответа REST API от запущенного процесса."""
        settings = self._settings or self.ensure_initialized()
        return self._wait_until_ready(settings, timeout)

    def stop(self, *, graceful: bool = True) -> None:
        """Останавливает процесс, сначала пытаясь сделать это через API."""
        process = self._process
        if process is None:
            self._close_log()
            return
        if process.poll() is None and graceful and self._settings is not None:
            try:
                requests.post(
                    f"{self._settings.url}/rest/system/shutdown",
                    headers={"X-API-Key": self._settings.api_key},
                    timeout=2,
                )
            except requests.RequestException:
                pass
            try:
                process.wait(timeout=SHUTDOWN_TIMEOUT)
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None:
            _terminate_tree(process)
        self._process = None
        self._close_log()
        logger.info(tr("log.syncthing_process.stopped"))

    def restart(self, *, wait: bool = True) -> bool:
        """Перезапускает процесс."""
        self.stop()
        return self.start(wait=wait)

    def _wait_until_ready(
        self,
        settings: ManagedSyncthingSettings,
        timeout: float | None = None,
    ) -> bool:
        deadline = self._monotonic() + (timeout if timeout is not None else self.startup_timeout)
        url = f"{settings.url}/rest/noauth/health"
        while self._monotonic() < deadline:
            process = self._process
            if process is not None and process.poll() is not None:
                return False
            try:
                response = requests.get(url, timeout=1)
                if response.status_code == 200:
                    return True
            except requests.RequestException:
                pass
            self._sleep(POLL_INTERVAL)
        return False

    def _close_log(self) -> None:
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None


def parse_config(path: Path) -> ManagedSyncthingSettings:
    """Читает адрес GUI и API-ключ из ``config.xml`` Syncthing."""
    try:
        tree = ET.parse(path)
    except (OSError, ET.ParseError) as exc:
        raise SyncthingProcessError(
            tr("error.syncthing_process.config_invalid", path=path, error=exc)
        ) from exc
    root = tree.getroot()
    api_key = (root.findtext("gui/apikey") or root.findtext("apikey") or "").strip()
    if not api_key:
        raise SyncthingProcessError(tr("error.syncthing_process.api_key_missing", path=path))
    address = (root.findtext("gui/address") or "").strip() or DEFAULT_GUI_ADDRESS
    if address.startswith(("0.0.0.0:", "[::]:")):
        address = DEFAULT_GUI_ADDRESS
    return ManagedSyncthingSettings(
        url=f"http://{address}",
        api_key=api_key,
        address=address,
    )


def _terminate_tree(process: Any) -> None:
    pid = getattr(process, "pid", None)
    if pid:
        try:
            parent = psutil.Process(pid)
            for child in parent.children(recursive=True):
                try:
                    child.kill()
                except psutil.Error:
                    pass
        except psutil.Error:
            pass
    try:
        process.terminate()
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass


def _creation_flags() -> int:
    if os.name == "nt":
        return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return 0


__all__ = [
    "DEFAULT_GUI_ADDRESS",
    "ManagedSyncthingSettings",
    "SyncthingManager",
    "parse_config",
]
