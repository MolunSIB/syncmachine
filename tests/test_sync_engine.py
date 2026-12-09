"""Тесты клиента Syncthing API на фейковом сервере (шаг 6)."""

from __future__ import annotations

import pytest
import requests

from core.config import SyncthingConfig
from core.errors import SyncEngineError
from core.sync_engine import (
    FolderType,
    SyncState,
    SyncthingClient,
    SyncthingFolder,
    SyncthingVersioning,
    normalize_device_id,
)
from tests.fakes.fake_syncthing import DEFAULT_DEVICE_ID, FakeResponse, FakeSyncthing

REMOTE_DEVICE = "-".join(["BBBBBBB"] * 8)
FOLDER_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def fake() -> FakeSyncthing:
    """Пустой фейковый Syncthing."""
    return FakeSyncthing()


@pytest.fixture
def client(fake: FakeSyncthing) -> SyncthingClient:
    """Клиент, работающий с фейковым Syncthing."""
    config = SyncthingConfig(url="http://127.0.0.1:8384", api_key="test-key", timeout=5)
    return SyncthingClient(config, session=fake)


class FailingSession:
    """Сессия, которая всегда падает заданным исключением."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def request(self, *args: object, **kwargs: object) -> None:
        raise self._error


class StaticSession:
    """Сессия, которая всегда возвращает один и тот же ответ."""

    def __init__(self, response: FakeResponse) -> None:
        self._response = response

    def request(self, *args: object, **kwargs: object) -> FakeResponse:
        return self._response


def test_my_device_id(client: SyncthingClient) -> None:
    """Клиент читает собственный device ID."""
    assert client.my_device_id() == DEFAULT_DEVICE_ID


def test_api_key_header_is_sent(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Каждый запрос содержит X-API-Key."""
    client.my_device_id()
    assert fake.requests
    assert all(item["headers"]["X-API-Key"] == "test-key" for item in fake.requests)


def test_list_folders_empty(client: SyncthingClient) -> None:
    """Пустой Syncthing отдаёт пустой список."""
    assert client.list_folders() == []


def test_ensure_folder_includes_self_and_remote(
    client: SyncthingClient, fake: FakeSyncthing
) -> None:
    """Новая папка содержит локальное устройство и пира."""
    folder = client.ensure_folder(
        FOLDER_ID,
        "Сервер",
        "D:/mc",
        FolderType.SEND_ONLY,
        (REMOTE_DEVICE,),
    )
    assert folder.devices == (DEFAULT_DEVICE_ID, REMOTE_DEVICE)
    stored = fake.folders[FOLDER_ID]
    assert stored["type"] == "sendonly"
    assert stored["devices"] == [
        {"deviceID": DEFAULT_DEVICE_ID},
        {"deviceID": REMOTE_DEVICE},
    ]


def test_upsert_patches_existing_folder(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Обновление не стирает незнакомые Syncthing поля."""
    fake.folders[FOLDER_ID] = {
        "id": FOLDER_ID,
        "label": "old",
        "path": "D:/old",
        "type": "sendreceive",
        "devices": [{"deviceID": DEFAULT_DEVICE_ID}],
        "fsWatcherEnabled": True,
    }

    client.ensure_folder(FOLDER_ID, "new", "D:/new", FolderType.SEND_ONLY, ())
    stored = fake.folders[FOLDER_ID]
    assert stored["label"] == "new"
    assert stored["type"] == "sendonly"
    assert stored["fsWatcherEnabled"] is True


def test_ensure_folder_disables_versioning_by_default(
    client: SyncthingClient,
    fake: FakeSyncthing,
) -> None:
    """Без политики отправляется пустой объект, снимающий прежнюю настройку."""
    client.ensure_folder(FOLDER_ID, "Сервер", "D:/mc", FolderType.SEND_RECEIVE, ())

    assert fake.folders[FOLDER_ID]["versioning"] == {
        "type": "",
        "params": {},
        "cleanupIntervalS": 0,
    }


def test_ensure_folder_sends_versioning(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Политика версионирования попадает в тело запроса."""
    versioning = SyncthingVersioning(
        type="simple",
        params={"keep": "7", "cleanupIntervalS": "3600"},
        cleanup_interval_s=3600,
    )

    client.ensure_folder(
        FOLDER_ID,
        "Сервер",
        "D:/mc",
        FolderType.SEND_RECEIVE,
        (),
        versioning,
    )

    assert fake.folders[FOLDER_ID]["versioning"] == {
        "type": "simple",
        "params": {"keep": "7", "cleanupIntervalS": "3600"},
        "cleanupIntervalS": 3600,
    }


def test_folder_from_dict_reads_versioning() -> None:
    """Версионирование читается из ответа Syncthing."""
    folder = SyncthingFolder.from_dict(
        {
            "id": FOLDER_ID,
            "path": "D:/mc",
            "devices": [{"deviceID": DEFAULT_DEVICE_ID}],
            "versioning": {
                "type": "staggered",
                "params": {"maxAgeS": "86400"},
                "cleanupIntervalS": 3600,
            },
        }
    )

    assert folder.versioning.type == "staggered"
    assert folder.versioning.params == {"maxAgeS": "86400"}
    assert folder.versioning.cleanup_interval_s == 3600


def test_invalid_versioning_rejected() -> None:
    """Некорректное описание версионирования не принимается."""
    with pytest.raises(SyncEngineError, match="версионирования"):
        SyncthingVersioning.from_dict({"type": 5})
    with pytest.raises(SyncEngineError, match="версионирования"):
        SyncthingVersioning.from_dict({"params": {"keep": 5}})
    with pytest.raises(SyncEngineError, match="очистки"):
        SyncthingVersioning.from_dict({"cleanupIntervalS": -1})


def test_get_missing_folder_returns_none(client: SyncthingClient) -> None:
    """Отсутствующая папка — это None, а не исключение."""
    assert client.get_folder(FOLDER_ID) is None


def test_remove_folder_is_idempotent(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Повторное удаление не падает."""
    client.ensure_folder(FOLDER_ID, "Сервер", "D:/mc", FolderType.SEND_ONLY, ())
    client.remove_folder(FOLDER_ID)
    client.remove_folder(FOLDER_ID)
    assert FOLDER_ID not in fake.folders


def test_ensure_device_creates_and_renames(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Устройство создаётся один раз, имя обновляется."""
    client.ensure_device(REMOTE_DEVICE, "PC-1")
    client.ensure_device(REMOTE_DEVICE, "PC-2")
    assert len(fake.devices) == 1
    assert fake.devices[REMOTE_DEVICE]["name"] == "PC-2"


def test_list_devices(client: SyncthingClient) -> None:
    """Список устройств читается из конфигурации."""
    client.ensure_device(REMOTE_DEVICE, "PC-1")
    devices = client.list_devices()
    assert [device.device_id for device in devices] == [REMOTE_DEVICE]
    assert devices[0].name == "PC-1"


@pytest.mark.parametrize(
    ("state", "need_bytes", "errors", "expected"),
    [
        ("idle", 0, 0, SyncState.UP_TO_DATE),
        ("syncing", 100, 0, SyncState.SYNCING),
        ("scanning", 0, 0, SyncState.SYNCING),
        ("idle", 100, 0, SyncState.OUT_OF_SYNC),
        ("error", 0, 0, SyncState.ERROR),
        ("idle", 0, 1, SyncState.ERROR),
    ],
)
def test_folder_status_mapping(
    client: SyncthingClient,
    fake: FakeSyncthing,
    state: str,
    need_bytes: int,
    errors: int,
    expected: SyncState,
) -> None:
    """Состояния Syncthing переводятся в статусы приложения."""
    fake.folders[FOLDER_ID] = {"id": FOLDER_ID, "path": "D:/mc", "devices": []}
    fake.folder_states[FOLDER_ID] = {
        "state": state,
        "needBytes": need_bytes,
        "errors": errors,
    }
    assert client.folder_status(FOLDER_ID).app_state() is expected


def test_folder_status_error_message(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Текст ошибки Syncthing делает статус ошибочным."""
    fake.folders[FOLDER_ID] = {"id": FOLDER_ID, "path": "D:/mc", "devices": []}
    fake.folder_states[FOLDER_ID] = {"state": "idle", "error": "нет места"}
    assert client.folder_status(FOLDER_ID).app_state() is SyncState.ERROR


def test_folder_status_missing_raises(client: SyncthingClient) -> None:
    """Статус неизвестной папки — ошибка."""
    with pytest.raises(SyncEngineError, match="HTTP 404"):
        client.folder_status("ffffffffffffffffffffffffffffffff")


def test_connections(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Подключения устройств читаются из system/connections."""
    fake.connections = {
        DEFAULT_DEVICE_ID: {"connected": True},
        REMOTE_DEVICE: {"connected": False},
    }
    assert client.connections() == {DEFAULT_DEVICE_ID: True, REMOTE_DEVICE: False}
    assert client.is_device_connected(REMOTE_DEVICE) is False


def test_bad_api_key(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Неверный ключ даёт понятное сообщение."""
    fake.api_key = "other"
    with pytest.raises(SyncEngineError, match="API-ключ"):
        client.my_device_id()


def test_http_error_contains_status(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """HTTP-ошибка содержит код и тело ответа."""
    fake.fail_status = 500
    with pytest.raises(SyncEngineError, match="HTTP 500"):
        client.my_device_id()


def test_connection_error_message() -> None:
    """Недоступный Syncthing объясняется по-русски."""
    config = SyncthingConfig(url="http://127.0.0.1:1", api_key="key")
    client = SyncthingClient(config, session=FailingSession(requests.ConnectionError("refused")))
    with pytest.raises(SyncEngineError, match="недоступен"):
        client.my_device_id()


def test_timeout_message() -> None:
    """Таймаут объясняется по-русски."""
    config = SyncthingConfig(url="http://127.0.0.1:1", api_key="key", timeout=2)
    client = SyncthingClient(config, session=FailingSession(requests.Timeout("slow")))
    with pytest.raises(SyncEngineError, match="не ответил"):
        client.my_device_id()


def test_is_available(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Проверка доступности не выбрасывает исключение."""
    assert client.is_available() is True
    fake.fail_status = 500
    assert client.is_available() is False


def test_device_id_normalization() -> None:
    """Device ID принимается без дефисов и в нижнем регистре."""
    compact = REMOTE_DEVICE.replace("-", "").lower()
    assert normalize_device_id(compact) == REMOTE_DEVICE
    with pytest.raises(SyncEngineError, match="device ID"):
        normalize_device_id("not-a-device")


def test_invalid_folder_id(client: SyncthingClient) -> None:
    """Идентификатор папки с разделителем пути запрещён."""
    with pytest.raises(SyncEngineError, match="идентификатор папки"):
        client.get_folder("bad/id")


def test_bad_folder_type() -> None:
    """Неизвестный тип папки отклоняется."""
    with pytest.raises(SyncEngineError, match="неизвестный тип"):
        SyncthingFolder.from_dict(
            {"id": FOLDER_ID, "path": "D:/mc", "type": "weird", "devices": []}
        )


def test_empty_devices_rejected() -> None:
    """Папка без устройств не создаётся."""
    folder = SyncthingFolder(
        id=FOLDER_ID,
        label="x",
        path="D:/mc",
        type=FolderType.SEND_ONLY,
        devices=(),
    )
    with pytest.raises(SyncEngineError, match="ни одного устройства"):
        folder.validate()


def test_scan_folder(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Сканирование вызывает нужный эндпоинт."""
    client.scan_folder(FOLDER_ID)
    last = fake.requests[-1]
    assert last["method"] == "POST"
    assert last["path"] == "/rest/db/scan"
    assert last["query"]["folder"] == [FOLDER_ID]


def test_override_and_revert(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Отправка и отмена изменений используют свои эндпоинты."""
    client.override_folder(FOLDER_ID)
    client.revert_folder(FOLDER_ID)

    calls = [(item["method"], item["path"]) for item in fake.requests]
    assert ("POST", "/rest/db/override") in calls
    assert ("POST", "/rest/db/revert") in calls


def test_empty_success_body_is_accepted() -> None:
    """Syncthing 2.x подтверждает команды пустым ответом 200."""
    config = SyncthingConfig(url="http://127.0.0.1:8384", api_key="key", timeout=5)
    client = SyncthingClient(config, session=StaticSession(FakeResponse(200)))

    assert client.scan_folder(FOLDER_ID) is None


def test_non_json_success_body_reports_endpoint() -> None:
    """Не-JSON ответ остаётся ошибкой и показывает проблемный адрес."""
    config = SyncthingConfig(url="http://127.0.0.1:8384", api_key="key", timeout=5)
    response = FakeResponse(200, body_text="<html>not json</html>")
    client = SyncthingClient(config, session=StaticSession(response))

    with pytest.raises(SyncEngineError, match="/rest/db/scan"):
        client.scan_folder(FOLDER_ID)


def test_empty_get_body_is_still_an_error() -> None:
    """Пустой ответ на чтение не маскируется под успех."""
    config = SyncthingConfig(url="http://127.0.0.1:8384", api_key="key", timeout=5)
    client = SyncthingClient(config, session=StaticSession(FakeResponse(200)))

    with pytest.raises(SyncEngineError, match="/rest/system/status"):
        client.my_device_id()


def test_receive_only_changes_make_out_of_sync(
    client: SyncthingClient,
    fake: FakeSyncthing,
) -> None:
    """Локальные изменения в receiveonly считаются расхождением."""
    fake.folders[FOLDER_ID] = {"id": FOLDER_ID, "path": "D:/mc", "devices": []}
    fake.folder_states[FOLDER_ID] = {"state": "idle", "receiveOnlyChangedFiles": 2}

    status = client.folder_status(FOLDER_ID)

    assert status.receive_only_changed_files == 2
    assert status.has_pending_changes() is True
    assert status.app_state() is SyncState.OUT_OF_SYNC


def test_send_only_need_files_make_out_of_sync(
    client: SyncthingClient,
    fake: FakeSyncthing,
) -> None:
    """Непринятые изменения sendonly видны как расхождение."""
    fake.folders[FOLDER_ID] = {"id": FOLDER_ID, "path": "D:/mc", "devices": []}
    fake.folder_states[FOLDER_ID] = {"state": "idle", "needFiles": 3, "needBytes": 0}

    status = client.folder_status(FOLDER_ID)

    assert status.need_files == 3
    assert status.has_pending_changes() is True
    assert status.app_state() is SyncState.OUT_OF_SYNC


def test_ensure_folder_sets_paused(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Пауза папки передаётся в конфигурацию Syncthing."""
    client.ensure_folder(
        FOLDER_ID,
        "Сервер",
        "D:/mc",
        FolderType.SEND_RECEIVE,
        (),
        paused=True,
    )

    assert fake.folders[FOLDER_ID]["paused"] is True


def test_set_folder_paused(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Отдельный вызов меняет только флаг paused."""
    client.ensure_folder(FOLDER_ID, "Сервер", "D:/mc", FolderType.SEND_RECEIVE, ())

    client.set_folder_paused(FOLDER_ID, True)

    assert fake.folders[FOLDER_ID]["paused"] is True
    assert fake.requests[-1]["method"] == "PATCH"


def test_pending_devices_and_dismiss(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Ожидающие устройства читаются и удаляются по device ID."""
    fake.pending_devices[REMOTE_DEVICE] = {
        "time": "2024-01-01T00:00:00Z",
        "name": "Friend",
        "address": "10.0.0.2:22000",
    }

    pending = client.pending_devices()

    assert [item.device_id for item in pending] == [REMOTE_DEVICE]
    assert pending[0].display_name == "Friend"

    client.dismiss_pending_device(REMOTE_DEVICE)

    assert fake.pending_devices == {}


def test_pending_folders_and_dismiss(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Предложенные папки и их отправители читаются, отклоняются точечно."""
    fake.pending_folders["cpkn4-57ysy"] = {
        "offeredBy": {
            REMOTE_DEVICE: {
                "time": "2024-01-01T00:00:00Z",
                "label": "Мир",
                "receiveEncrypted": False,
                "remoteEncrypted": False,
            }
        }
    }

    pending = client.pending_folders()

    assert len(pending) == 1
    assert pending[0].folder_id == "cpkn4-57ysy"
    assert pending[0].label == "Мир"
    assert pending[0].offerer_ids == (REMOTE_DEVICE,)

    client.dismiss_pending_folder("cpkn4-57ysy", REMOTE_DEVICE)

    assert fake.pending_folders == {}


def test_folder_need(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Очередь файлов делится на передаваемые и ожидающие."""
    fake.folders[FOLDER_ID] = {"id": FOLDER_ID, "path": "D:/mc", "devices": []}
    fake.need[FOLDER_ID] = {
        "progress": [{"name": "world/level.dat", "size": 1024}],
        "queued": [{"name": "world/region/r.0.0.mca", "size": 2048}],
    }

    need = client.folder_need(FOLDER_ID)

    assert [item.name for item in need.progress] == ["world/level.dat"]
    assert [item.name for item in need.queued] == ["world/region/r.0.0.mca"]
    assert need.queued_bytes == 3072
    assert need.files[0].is_progress is True


def test_connection_stats(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Подробные подключения содержат адрес, версию и счётчики."""
    fake.connections[REMOTE_DEVICE] = {
        "connected": True,
        "paused": False,
        "address": "10.0.0.2:22000",
        "clientVersion": "v2.0.0",
        "inBytesTotal": 100,
        "outBytesTotal": 200,
    }
    fake.totals = {"inBytesTotal": 100, "outBytesTotal": 200}

    stats = client.connection_stats()

    info = stats.devices[REMOTE_DEVICE]
    assert info.connected is True
    assert info.address == "10.0.0.2:22000"
    assert info.client_version == "v2.0.0"
    assert stats.total_in_bytes == 100
    assert stats.total_out_bytes == 200


def test_pause_and_resume(client: SyncthingClient, fake: FakeSyncthing) -> None:
    """Глобальная пауза и возобновление идут в system/pause|resume."""
    client.pause_device()
    assert fake.requests[-1]["path"] == "/rest/system/pause"
    assert fake.requests[-1]["query"] == {}

    client.resume_device(REMOTE_DEVICE)
    assert fake.requests[-1]["path"] == "/rest/system/resume"
    assert fake.requests[-1]["query"]["device"] == [REMOTE_DEVICE]
