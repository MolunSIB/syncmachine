"""Тесты хранилища пиров и правил доверия (шаг 3)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from core.errors import TrustError
from core.identity import generate_identity
from core.logging_setup import AUDIT_LOGGER_NAME, setup_logging, shutdown_logging
from core.peer_store import PeerCheck, PeerStatus, PeerStore


@pytest.fixture
def store(tmp_path: Path) -> PeerStore:
    """Пустое хранилище во временном каталоге."""
    return PeerStore(tmp_path / "peer_store.json")


def test_unknown_peer_is_new(store: PeerStore) -> None:
    """Незнакомый узел требует решения пользователя."""
    identity = generate_identity()
    assert store.inspect(identity.login, identity.public_key) is PeerCheck.NEW


def test_register_creates_pending_peer(store: PeerStore) -> None:
    """Новый пир добавляется в ожидании решения."""
    identity = generate_identity()
    peer = store.register(identity.login, identity.public_key, "PC-1", "DEVICE-1")
    assert peer.status is PeerStatus.PENDING
    assert peer.trusted is False
    assert store.inspect(identity.login, identity.public_key) is PeerCheck.PENDING
    assert store.get_by_device_id("device-1") == peer


def test_register_rejects_login_key_mismatch(store: PeerStore) -> None:
    """Логин, не совпадающий с ключом, отклоняется сразу."""
    identity = generate_identity()
    stranger = generate_identity()
    with pytest.raises(TrustError, match="не соответствует"):
        store.register(identity.login, stranger.public_key, "PC-1")
    assert store.get(identity.login) is None
    assert store.peers() == []


def test_trust_and_inspect(store: PeerStore) -> None:
    """После разрешения пир считается доверенным."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    peer = store.trust(identity.login)
    assert peer.trusted is True
    assert peer.status is PeerStatus.TRUSTED
    assert peer.trusted_at is not None
    assert store.inspect(identity.login, identity.public_key) is PeerCheck.TRUSTED


def test_reject_and_revoke(store: PeerStore) -> None:
    """Отклонение запоминается, отзыв возвращает в ожидание."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")

    rejected = store.reject(identity.login)
    assert rejected.status is PeerStatus.REJECTED
    assert store.inspect(identity.login, identity.public_key) is PeerCheck.REJECTED

    pending = store.revoke(identity.login)
    assert pending.status is PeerStatus.PENDING
    assert pending.trusted is False


def test_register_keeps_existing_decision(store: PeerStore) -> None:
    """Повторная регистрация не сбрасывает доверие."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    store.trust(identity.login)

    again = store.register(identity.login, identity.public_key, "PC-1-renamed", "DEV-1")
    assert again.status is PeerStatus.TRUSTED
    assert again.trusted is True
    assert again.hostname == "PC-1-renamed"
    assert again.syncthing_device_id == "DEV-1"


def test_persistence_roundtrip(tmp_path: Path) -> None:
    """Решение сохраняется между запусками."""
    identity = generate_identity()
    path = tmp_path / "peer_store.json"

    first = PeerStore(path)
    first.register(identity.login, identity.public_key, "PC-1")
    first.trust(identity.login)

    loaded = PeerStore(path).get(identity.login)
    assert loaded is not None
    assert loaded.trusted is True
    assert loaded.public_key == identity.public_key


def test_device_id_is_unique(store: PeerStore) -> None:
    """Один device ID не может принадлежать двум пирам."""
    first = generate_identity()
    second = generate_identity()
    store.register(first.login, first.public_key, "PC-1", "DEV-1")
    with pytest.raises(TrustError, match="уже привязан"):
        store.register(second.login, second.public_key, "PC-2", "dev-1")


def test_set_device_id_updates_peer(store: PeerStore) -> None:
    """Device ID можно привязать позже."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    peer = store.set_device_id(identity.login, "DEV-9")
    assert peer.syncthing_device_id == "DEV-9"


def test_touch_updates_last_seen(store: PeerStore) -> None:
    """Обновление связи не меняет статус доверия."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    peer = store.touch(
        identity.login,
        hostname="PC-2",
        last_seen="2026-01-01T00:00:00+00:00",
    )
    assert peer.hostname == "PC-2"
    assert peer.last_seen == "2026-01-01T00:00:00+00:00"
    assert peer.status is PeerStatus.PENDING


def test_remove_forgets_peer(store: PeerStore) -> None:
    """Удалённый пир снова считается новым."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    store.remove(identity.login)
    assert store.get(identity.login) is None
    assert store.inspect(identity.login, identity.public_key) is PeerCheck.NEW


def test_inspect_rejects_malformed_key(store: PeerStore) -> None:
    """Нечитаемый ключ считается несовпадением, а не падением."""
    assert store.inspect("0" * 16, "не ключ") is PeerCheck.KEY_MISMATCH


def test_corrupted_json_rejected(tmp_path: Path) -> None:
    """Битый файл хранилища не роняет приложение."""
    path = tmp_path / "peer_store.json"
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(TrustError, match="JSON"):
        PeerStore(path).load()


def test_unknown_version_rejected(tmp_path: Path) -> None:
    """Версия хранилища проверяется."""
    path = tmp_path / "peer_store.json"
    path.write_text(json.dumps({"version": 99, "peers": {}}), encoding="utf-8")
    with pytest.raises(TrustError, match="версия"):
        PeerStore(path).load()


def test_trust_invariant_rejected(tmp_path: Path) -> None:
    """Флаг доверия и статус не могут противоречить друг другу."""
    identity = generate_identity()
    peer = {
        "login": identity.login,
        "public_key": identity.public_key,
        "hostname": "PC-1",
        "added_at": "2026-01-01T00:00:00+00:00",
        "status": "pending",
        "trusted": True,
        "last_seen": None,
        "syncthing_device_id": None,
        "trusted_at": None,
    }
    path = tmp_path / "peer_store.json"
    path.write_text(
        json.dumps({"version": 1, "peers": {identity.login: peer}}),
        encoding="utf-8",
    )
    with pytest.raises(TrustError, match="доверия"):
        PeerStore(path).load()


def test_duplicate_device_ids_rejected(tmp_path: Path) -> None:
    """Повтор device ID в файле обнаруживается при загрузке."""
    peers: dict[str, dict[str, object]] = {}
    for identity in (generate_identity(), generate_identity()):
        peers[identity.login] = {
            "login": identity.login,
            "public_key": identity.public_key,
            "hostname": "PC",
            "added_at": "2026-01-01T00:00:00+00:00",
            "status": "pending",
            "trusted": False,
            "syncthing_device_id": "DEV-1",
        }
    path = tmp_path / "peer_store.json"
    path.write_text(json.dumps({"version": 1, "peers": peers}), encoding="utf-8")
    with pytest.raises(TrustError, match="Device ID"):
        PeerStore(path).load()


def test_store_uses_app_home_by_default(app_home: Path) -> None:
    """Без явного пути файл создаётся в каталоге приложения."""
    identity = generate_identity()
    store = PeerStore()
    store.register(identity.login, identity.public_key, "PC-1")
    assert (app_home / "peer_store.json").is_file()


def test_trust_writes_audit_log(tmp_path: Path) -> None:
    """Решение по доверию попадает в audit.log."""
    identity = generate_identity()
    store = PeerStore(tmp_path / "peer_store.json")
    store.register(identity.login, identity.public_key, "PC-1")

    log_dir = setup_logging(log_dir=tmp_path / "logs")
    try:
        store.trust(identity.login)
        for handler in logging.getLogger(AUDIT_LOGGER_NAME).handlers:
            handler.flush()
    finally:
        shutdown_logging()

    events = [
        json.loads(line)
        for line in (log_dir / "audit.log").read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event["event"] == "peer_trust_changed" and event["status"] == "trusted" for event in events
    )


def test_nickname_overrides_display_name(store: PeerStore) -> None:
    """Никнейм используется в интерфейсе вместо имени компьютера."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")

    peer = store.set_nickname(identity.login, "  Друг  ")

    assert peer.nickname == "Друг"
    assert peer.display_name == "Друг"
    assert store.get(identity.login).display_name == "Друг"


def test_empty_nickname_clears_override(store: PeerStore) -> None:
    """Пустой никнейм возвращает имя компьютера."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    store.set_nickname(identity.login, "Друг")

    peer = store.set_nickname(identity.login, "   ")

    assert peer.nickname is None
    assert peer.display_name == "PC-1"


def test_nickname_survives_reload(tmp_path: Path) -> None:
    """Никнейм сохраняется в peer_store.json."""
    path = tmp_path / "peer_store.json"
    store = PeerStore(path)
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")
    store.set_nickname(identity.login, "Друг")

    reloaded = PeerStore(path)

    assert reloaded.get(identity.login).nickname == "Друг"


def test_too_long_nickname_rejected(store: PeerStore) -> None:
    """Слишком длинный никнейм не принимается."""
    identity = generate_identity()
    store.register(identity.login, identity.public_key, "PC-1")

    with pytest.raises(TrustError, match="длиннее"):
        store.set_nickname(identity.login, "x" * 100)
