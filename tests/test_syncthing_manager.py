"""Тесты управляемого процесса Syncthing."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from core import syncthing_manager
from core.errors import SyncthingProcessError
from core.syncthing_manager import SyncthingManager, parse_config

CONFIG_XML = """<?xml version="1.0" encoding="UTF-8"?>
<configuration version="37">
  <gui enabled="true">
    <address>127.0.0.1:9000</address>
    <apikey>secret-key</apikey>
  </gui>
</configuration>
"""


class FakeProcess:
    """Процесс с управляемым состоянием."""

    def __init__(self, pid: int = 1234, returncode: int | None = None) -> None:
        self.pid = pid
        self.returncode = returncode
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int | None:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


class FakeCompleted:
    """Результат subprocess.run."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def write_config(home: Path, api_key: str = "secret-key") -> Path:
    """Создаёт конфигурацию Syncthing в домашнем каталоге."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.xml"
    path.write_text(CONFIG_XML.replace("secret-key", api_key), encoding="utf-8")
    return path


def test_parse_config_reads_address_and_key(tmp_path: Path) -> None:
    """Адрес GUI и API-ключ читаются из config.xml."""
    settings = parse_config(write_config(tmp_path))

    assert settings.url == "http://127.0.0.1:9000"
    assert settings.address == "127.0.0.1:9000"
    assert settings.api_key == "secret-key"


def test_parse_config_accepts_legacy_root_key(tmp_path: Path) -> None:
    """Старый формат с ключом в корне тоже читается."""
    path = tmp_path / "config.xml"
    path.write_text(
        "<configuration><gui><address>127.0.0.1:9000</address></gui>"
        "<apikey>legacy</apikey></configuration>",
        encoding="utf-8",
    )

    assert parse_config(path).api_key == "legacy"


def test_parse_config_replaces_wildcard_address(tmp_path: Path) -> None:
    """Прослушивание всех интерфейсов заменяется локальным адресом."""
    path = tmp_path / "config.xml"
    path.write_text(CONFIG_XML.replace("127.0.0.1:9000", "0.0.0.0:8384"), encoding="utf-8")

    settings = parse_config(path)

    assert settings.address == syncthing_manager.DEFAULT_GUI_ADDRESS
    assert settings.url == f"http://{syncthing_manager.DEFAULT_GUI_ADDRESS}"


def test_parse_config_requires_api_key(tmp_path: Path) -> None:
    """Без API-ключа клиент работать не сможет."""
    path = tmp_path / "config.xml"
    path.write_text("<configuration><apikey> </apikey></configuration>", encoding="utf-8")

    with pytest.raises(SyncthingProcessError):
        parse_config(path)


def test_parse_config_reports_invalid_xml(tmp_path: Path) -> None:
    """Повреждённый XML не роняет приложение."""
    path = tmp_path / "config.xml"
    path.write_text("<configuration>", encoding="utf-8")

    with pytest.raises(SyncthingProcessError):
        parse_config(path)


def test_command_uses_managed_home(tmp_path: Path) -> None:
    """Процесс запускается с отдельным домашним каталогом и без браузера."""
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")

    command = manager.command()

    assert command[0].endswith("syncthing.exe")
    assert command[1] == "serve"
    assert f"--home={tmp_path}" in command
    assert "--no-browser" in command
    assert "--no-restart" in command
    assert "--no-upgrade" in command
    assert "--gui-address=127.0.0.1:8384" in command


def test_ensure_initialized_generates_config(tmp_path: Path) -> None:
    """При отсутствии конфигурации вызывается ``syncthing generate``."""
    calls: list[list[str]] = []

    def runner(command: list[str], **kwargs: object) -> FakeCompleted:
        calls.append(command)
        write_config(tmp_path)
        return FakeCompleted()

    manager = SyncthingManager(
        tmp_path,
        tmp_path / "syncthing.exe",
        runner=runner,
    )

    settings = manager.ensure_initialized()

    assert calls and calls[0][1] == "generate"
    assert settings.api_key == "secret-key"
    assert manager.settings == settings


def test_ensure_initialized_reuses_existing_config(tmp_path: Path) -> None:
    """Готовая конфигурация не пересоздаётся."""
    write_config(tmp_path)
    runner_calls: list[object] = []

    manager = SyncthingManager(
        tmp_path,
        tmp_path / "syncthing.exe",
        runner=lambda *args, **kwargs: runner_calls.append(args),
    )

    settings = manager.ensure_initialized()

    assert settings.api_key == "secret-key"
    assert runner_calls == []


def test_ensure_initialized_reports_generate_failure(tmp_path: Path) -> None:
    """Ненулевой код возврата generation не игнорируется."""
    manager = SyncthingManager(
        tmp_path,
        tmp_path / "syncthing.exe",
        runner=lambda *args, **kwargs: FakeCompleted(returncode=2, stderr="boom"),
    )

    with pytest.raises(SyncthingProcessError):
        manager.ensure_initialized()


def test_ensure_initialized_reports_missing_executable(tmp_path: Path) -> None:
    """Отсутствующий бинарник даёт доменную ошибку."""

    def runner(*args: object, **kwargs: object) -> FakeCompleted:
        raise FileNotFoundError("syncthing.exe")

    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe", runner=runner)

    with pytest.raises(SyncthingProcessError):
        manager.ensure_initialized()


def test_ensure_initialized_reports_timeout(tmp_path: Path) -> None:
    """Зависший generate не блокирует запуск навсегда."""

    def runner(*args: object, **kwargs: object) -> FakeCompleted:
        raise subprocess.TimeoutExpired("syncthing", 60)

    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe", runner=runner)

    with pytest.raises(SyncthingProcessError):
        manager.ensure_initialized()


def test_ensure_initialized_requires_created_file(tmp_path: Path) -> None:
    """Успешный код без файла конфигурации считается ошибкой."""
    manager = SyncthingManager(
        tmp_path,
        tmp_path / "syncthing.exe",
        runner=lambda *args, **kwargs: FakeCompleted(),
    )

    with pytest.raises(SyncthingProcessError):
        manager.ensure_initialized()


def test_app_config_maps_settings(tmp_path: Path) -> None:
    """Клиент получает URL, ключ и таймаут из менеджера."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe", request_timeout=3.0)

    config = manager.app_config()

    assert config.url == "http://127.0.0.1:9000"
    assert config.api_key == "secret-key"
    assert config.timeout == 3.0


def test_start_spawns_process_and_waits(tmp_path: Path) -> None:
    """Запуск создаёт процесс и ждёт готовности REST API."""
    write_config(tmp_path)
    processes: list[FakeProcess] = []
    popen_calls: list[tuple[list[str], dict[str, object]]] = []

    def popen(command: list[str], **kwargs: object) -> FakeProcess:
        process = FakeProcess()
        processes.append(process)
        popen_calls.append((command, kwargs))
        return process

    manager = SyncthingManager(
        tmp_path,
        tmp_path / "syncthing.exe",
        popen=popen,
    )
    manager._wait_until_ready = lambda *args, **kwargs: True  # type: ignore[method-assign]

    assert manager.start() is True
    assert manager.is_running()
    assert popen_calls and popen_calls[0][0][1] == "serve"
    assert manager.log_path.is_file()


def test_start_is_idempotent_for_running_process(tmp_path: Path) -> None:
    """Повторный запуск не создаёт второй процесс."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._process = FakeProcess()

    assert manager.start() is False


def test_start_reports_spawn_failure(tmp_path: Path) -> None:
    """Ошибка создания процесса превращается в доменную."""
    write_config(tmp_path)

    def popen(*args: object, **kwargs: object) -> FakeProcess:
        raise OSError("denied")

    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe", popen=popen)

    with pytest.raises(SyncthingProcessError):
        manager.start()


def test_start_times_out_and_stops_process(tmp_path: Path) -> None:
    """Неготовый Syncthing останавливается и даёт понятную ошибку."""
    write_config(tmp_path)
    process = FakeProcess()
    stopped: list[bool] = []

    manager = SyncthingManager(
        tmp_path,
        tmp_path / "syncthing.exe",
        popen=lambda *args, **kwargs: process,
        startup_timeout=0.01,
    )
    manager._wait_until_ready = lambda *args, **kwargs: False  # type: ignore[method-assign]
    manager.stop = lambda **kwargs: stopped.append(True)  # type: ignore[method-assign]

    with pytest.raises(SyncthingProcessError):
        manager.start()

    assert stopped == [True]


def test_wait_until_ready_polls_health_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Готовность определяется ответом ``/rest/noauth/health``."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._settings = parse_config(tmp_path / "config.xml")
    responses = iter([500, 200])

    def get(url: str, timeout: float) -> object:
        status = next(responses)
        return type("Response", (), {"status_code": status})()

    monkeypatch.setattr(syncthing_manager.requests, "get", get)
    monkeypatch.setattr(manager, "_sleep", lambda _seconds: None)

    assert manager._wait_until_ready(manager._settings, timeout=1) is True  # type: ignore[arg-type]


def test_wait_until_ready_stops_when_process_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Завершившийся процесс не может стать готовым."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._settings = parse_config(tmp_path / "config.xml")
    manager._process = FakeProcess(returncode=1)

    assert manager._wait_until_ready(manager._settings, timeout=1) is False  # type: ignore[arg-type]


def test_is_ready_checks_health_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Быстрая проверка готовности не ждёт и читает health один раз."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._settings = parse_config(tmp_path / "config.xml")
    calls: list[str] = []

    def get(url: str, timeout: float) -> object:
        calls.append(url)
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr(syncthing_manager.requests, "get", get)

    assert manager.is_ready() is True
    assert calls == ["http://127.0.0.1:9000/rest/noauth/health"]


def test_is_ready_is_false_when_process_exited(tmp_path: Path) -> None:
    """Завершившийся процесс не считается готовым."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._settings = parse_config(tmp_path / "config.xml")
    manager._process = FakeProcess(returncode=1)

    assert manager.is_ready() is False


def test_is_ready_is_false_without_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сетевая ошибка означает, что сервис ещё не готов."""
    write_config(tmp_path)
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._settings = parse_config(tmp_path / "config.xml")

    def get(url: str, timeout: float) -> object:
        raise syncthing_manager.requests.ConnectionError("offline")

    monkeypatch.setattr(syncthing_manager.requests, "get", get)

    assert manager.is_ready() is False


def test_stop_uses_api_and_terminates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Остановка сначала просит Syncthing завершиться через API."""
    write_config(tmp_path)
    process = FakeProcess()
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager._settings = parse_config(tmp_path / "config.xml")
    manager._process = process
    posted: list[str] = []

    def post(url: str, **kwargs: object) -> object:
        posted.append(url)
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr(syncthing_manager.requests, "post", post)

    manager.stop()

    assert posted == ["http://127.0.0.1:9000/rest/system/shutdown"]
    assert process.returncode == 0
    assert manager._process is None


def test_stop_without_process_is_safe(tmp_path: Path) -> None:
    """Остановка до запуска ничего не делает."""
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")

    manager.stop()


def test_restart_stops_and_starts(tmp_path: Path) -> None:
    """Перезапуск состоит из остановки и нового запуска."""
    write_config(tmp_path)
    calls: list[str] = []
    manager = SyncthingManager(tmp_path, tmp_path / "syncthing.exe")
    manager.stop = lambda **kwargs: calls.append("stop")  # type: ignore[method-assign]
    manager.start = lambda **kwargs: calls.append("start") or True  # type: ignore[method-assign]

    assert manager.restart() is True
    assert calls == ["stop", "start"]
