"""Тесты диалога пиров и приглашений (шаг 11)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot

from core.config import SyncthingConfig
from core.errors import InviteError, SyncEngineError
from core.identity import Identity, generate_identity
from core.invite import Invite, decode_invite, encode_invite
from core.peer_store import Peer, PeerStatus, PeerStore
from ui.peers_dialog import AddPeerDialog, InviteCodeDialog, PeersDialog, PeersPanel

DEVICE_A = "A" * 56
DEVICE_B = "B" * 56
DEVICE_LOCAL = "C" * 56


class FakeClient:
    """Клиент Syncthing с заданным device ID или ошибкой."""

    def __init__(self, device_id: str = DEVICE_LOCAL, error: str | None = None) -> None:
        self._device_id = device_id
        self._error = error
        self.removed: list[str] = []

    def my_device_id(self) -> str:
        if self._error is not None:
            raise SyncEngineError(self._error)
        return self._device_id

    def remove_device(self, device_id: str) -> None:
        self.removed.append(device_id)


def add_peer(
    store: PeerStore,
    hostname: str,
    device_id: str,
    *,
    trusted: bool = False,
) -> tuple[Peer, Identity]:
    """Регистрирует пира с настоящей парой ключей."""
    identity = generate_identity()
    peer = store.register(identity.login, identity.public_key, hostname, device_id)
    if trusted:
        peer = store.trust(peer.login)
    return peer, identity


def make_dialog(
    store: PeerStore,
    identity: Identity | None = None,
    *,
    client: FakeClient | None = None,
) -> PeersDialog:
    """Диалог с поддельным Syncthing."""
    fake = client or FakeClient()
    return PeersDialog(
        store,
        identity or generate_identity(),
        SyncthingConfig(),
        client_factory=lambda _config: fake,
    )


def find_row(dialog: PeersDialog | PeersPanel, login: str) -> int:
    """Строка таблицы для логина."""
    for row in range(dialog.table.rowCount()):
        item = dialog.table.item(row, 1)
        if item is not None and item.text() == login:
            return row
    raise AssertionError(f"нет пира {login}")


def test_table_lists_peers(qtbot: QtBot, tmp_path: Path) -> None:
    """Имя идёт первым, затем логин, компьютер, статус и device ID."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted, _ = add_peer(store, "PC-A", DEVICE_A, trusted=True)
    pending, _ = add_peer(store, "PC-B", DEVICE_B)
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)

    assert dialog.table.rowCount() == 2
    row = find_row(dialog, trusted.login)
    assert dialog.table.item(row, 0).text() == "PC-A"
    assert dialog.table.item(row, 2).text() == "PC-A"
    assert dialog.table.item(row, 3).text() == "Доверенный"
    assert dialog.table.item(row, 4).text() == DEVICE_A
    assert find_row(dialog, pending.login) >= 0


def test_nickname_is_first_column(qtbot: QtBot, tmp_path: Path) -> None:
    """Заданный никнейм виден в первой колонке вместо имени компьютера."""
    store = PeerStore(tmp_path / "peer_store.json")
    peer, _ = add_peer(store, "PC-A", DEVICE_A)
    store.set_nickname(peer.login, "Друг")
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)

    row = find_row(dialog, peer.login)
    assert dialog.table.item(row, 0).text() == "Друг"
    assert dialog.table.item(row, 2).text() == "PC-A"


def test_network_column_marks_connections(qtbot: QtBot, tmp_path: Path) -> None:
    """Колонка «Сеть» показывает подключение и прочерк без данных."""
    store = PeerStore(tmp_path / "peer_store.json")
    trusted, _ = add_peer(store, "PC-A", DEVICE_A, trusted=True)
    panel = PeersPanel(store, generate_identity())
    qtbot.addWidget(panel)

    panel.set_connections({DEVICE_A: True})
    row = find_row(panel, trusted.login)
    assert panel.table.item(row, 5).text() == "в сети"

    panel.set_connections({DEVICE_A: False})
    assert panel.table.item(row, 5).text() == "не в сети"

    panel.set_connections(None)
    assert panel.table.item(row, 5).text() == "—"


def test_empty_store_placeholder(qtbot: QtBot, tmp_path: Path) -> None:
    """Пустое хранилище показывает заглушку."""
    dialog = make_dialog(PeerStore(tmp_path / "peer_store.json"))
    qtbot.addWidget(dialog)

    assert dialog.table.rowCount() == 0
    assert dialog.status_label.text() == "Пока нет пиров"


def test_trust_selected_peer(qtbot: QtBot, tmp_path: Path) -> None:
    """Кнопка «Доверять» меняет статус в фоне."""
    store = PeerStore(tmp_path / "peer_store.json")
    peer, _ = add_peer(store, "PC-A", DEVICE_A)
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(find_row(dialog, peer.login))

    dialog.trust_button.click()

    qtbot.waitUntil(
        lambda: (
            store.get(peer.login) is not None
            and store.get(peer.login).status is PeerStatus.TRUSTED
            and dialog.revoke_button.isEnabled()
        ),
        timeout=5000,
    )
    assert peer.login in dialog.status_label.text()
    assert not dialog.trust_button.isEnabled()


def test_reject_and_revoke(qtbot: QtBot, tmp_path: Path) -> None:
    """«Отклонить» решает запрос, «Отозвать доверие» снимает уже выданное."""
    store = PeerStore(tmp_path / "peer_store.json")
    peer, _ = add_peer(store, "PC-A", DEVICE_A)
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)
    dialog.table.selectRow(find_row(dialog, peer.login))

    dialog.reject_button.click()
    qtbot.waitUntil(
        lambda: (
            store.get(peer.login) is not None
            and store.get(peer.login).status is PeerStatus.REJECTED
        ),
        timeout=5000,
    )
    assert not dialog.revoke_button.isEnabled()

    dialog.trust_button.click()
    qtbot.waitUntil(
        lambda: (
            store.get(peer.login) is not None
            and store.get(peer.login).status is PeerStatus.TRUSTED
            and dialog.revoke_button.isEnabled()
        ),
        timeout=5000,
    )

    dialog.revoke_button.click()
    qtbot.waitUntil(
        lambda: (
            store.get(peer.login) is not None and store.get(peer.login).status is PeerStatus.PENDING
        ),
        timeout=5000,
    )


def test_action_without_selection(qtbot: QtBot, tmp_path: Path) -> None:
    """Без выбранной строки кнопки решений недоступны."""
    store = PeerStore(tmp_path / "peer_store.json")
    add_peer(store, "PC-A", DEVICE_A)
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)
    dialog.table.clearSelection()

    assert not dialog.trust_button.isEnabled()
    assert not dialog.reject_button.isEnabled()
    assert not dialog.revoke_button.isEnabled()
    assert not dialog.rename_button.isEnabled()


def test_remove_selected_peer(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Удаление пира убирает запись и устройство из Syncthing."""
    store = PeerStore(tmp_path / "peer_store.json")
    peer, _ = add_peer(store, "PC-A", DEVICE_A, trusted=True)
    fake = FakeClient()
    dialog = make_dialog(store, client=fake)
    qtbot.addWidget(dialog)
    monkeypatch.setattr("ui.peers_dialog.confirm", lambda *args, **kwargs: True)

    dialog.table.selectRow(find_row(dialog, peer.login))
    dialog.remove_button.click()

    qtbot.waitUntil(lambda: store.get(peer.login) is None, timeout=5000)
    qtbot.waitUntil(lambda: dialog.table.rowCount() == 0, timeout=5000)
    assert fake.removed == [DEVICE_A]
    assert store.peers() == []


def test_remove_peer_can_be_cancelled(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отказ от подтверждения оставляет пира на месте."""
    store = PeerStore(tmp_path / "peer_store.json")
    peer, _ = add_peer(store, "PC-A", DEVICE_A, trusted=True)
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)
    monkeypatch.setattr("ui.peers_dialog.confirm", lambda *args, **kwargs: False)

    dialog.table.selectRow(find_row(dialog, peer.login))
    dialog.remove_button.click()

    assert store.get(peer.login) is not None
    assert dialog.table.rowCount() == 1


def test_invite_code_contains_local_identity(qtbot: QtBot, tmp_path: Path) -> None:
    """Код приглашения подписан логином и ключом этого узла."""
    identity = generate_identity()
    dialog = make_dialog(PeerStore(tmp_path / "peer_store.json"), identity)
    qtbot.addWidget(dialog)

    decoded = decode_invite(dialog.invite_code(DEVICE_LOCAL))

    assert decoded.login == identity.login
    assert decoded.public_key == identity.public_key
    assert decoded.device_id.startswith("CCCCCCC")
    assert decoded.hostname


def test_add_peer_by_code(qtbot: QtBot, tmp_path: Path) -> None:
    """Код другого узла регистрирует нового пира."""
    store = PeerStore(tmp_path / "peer_store.json")
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)
    remote = generate_identity()
    code = encode_invite(
        Invite(
            device_id=DEVICE_B,
            login=remote.login,
            public_key=remote.public_key,
            hostname="Remote-PC",
        )
    )

    peer = dialog.add_peer_by_code(code, "Другой ПК")

    assert peer.login == remote.login
    assert peer.display_name == "Другой ПК"
    assert store.get(remote.login) is not None
    assert store.get(remote.login).hostname == "Remote-PC"
    assert store.get(remote.login).nickname == "Другой ПК"
    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, 0).text() == "Другой ПК"


def test_invalid_code_rejected(qtbot: QtBot, tmp_path: Path) -> None:
    """Повреждённый код не создаёт пира."""
    store = PeerStore(tmp_path / "peer_store.json")
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)

    with pytest.raises(InviteError):
        dialog.add_peer_by_code("bad-code")
    assert store.peers() == []


def test_invite_button_shows_code(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка «Пригласить» получает device ID и открывает код."""
    captured: list[str] = []

    class FakeInviteDialog:
        def __init__(self, code: str, parent: object = None) -> None:
            captured.append(code)

        def exec(self) -> QDialog.DialogCode:
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("ui.peers_dialog.InviteCodeDialog", FakeInviteDialog)
    identity = generate_identity()
    dialog = make_dialog(PeerStore(tmp_path / "peer_store.json"), identity)
    qtbot.addWidget(dialog)

    dialog.invite_button.click()

    qtbot.waitUntil(lambda: bool(captured), timeout=5000)
    decoded = decode_invite(captured[0])
    assert decoded.login == identity.login
    assert dialog.invite_button.isEnabled()


def test_invite_without_syncthing(qtbot: QtBot, tmp_path: Path) -> None:
    """Без Syncthing код не создаётся, ошибка видна."""
    dialog = make_dialog(
        PeerStore(tmp_path / "peer_store.json"),
        client=FakeClient(error="нет связи"),
    )
    qtbot.addWidget(dialog)

    dialog.invite_button.click()

    qtbot.waitUntil(lambda: "нет связи" in dialog.status_label.text(), timeout=5000)


def test_add_by_code_button(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Кнопка «Добавить по коду» регистрирует пира в фоне."""
    store = PeerStore(tmp_path / "peer_store.json")
    remote = generate_identity()
    code = encode_invite(
        Invite(
            device_id=DEVICE_B,
            login=remote.login,
            public_key=remote.public_key,
            hostname="Remote-PC",
        )
    )

    class FakeAddDialog:
        def __init__(self, parent: object = None) -> None:
            pass

        def exec(self) -> QDialog.DialogCode:
            return QDialog.DialogCode.Accepted

        def code(self) -> str:
            return code

        def nickname(self) -> str:
            return ""

    monkeypatch.setattr("ui.peers_dialog.AddPeerDialog", FakeAddDialog)
    dialog = make_dialog(store)
    qtbot.addWidget(dialog)

    dialog.add_button.click()

    qtbot.waitUntil(lambda: store.get(remote.login) is not None, timeout=5000)
    assert remote.login in dialog.status_label.text()


def test_add_peer_dialog_suggests_hostname(qtbot: QtBot) -> None:
    """Поле имени подсказывает автоматическое имя компьютера из кода."""
    remote = generate_identity()
    code = encode_invite(
        Invite(
            device_id=DEVICE_B,
            login=remote.login,
            public_key=remote.public_key,
            hostname="Remote-PC",
        )
    )
    dialog = AddPeerDialog()
    qtbot.addWidget(dialog)

    dialog.code_edit.setPlainText(code)

    assert dialog.ok_button.isEnabled()
    assert dialog.name_edit.placeholderText() == "Remote-PC"
    assert "Remote-PC" in dialog.name_hint.text()
    assert dialog.nickname() == ""


def test_invite_code_dialog_copy(qtbot: QtBot) -> None:
    """Кнопка копирования кладёт код в буфер обмена."""
    code = "SM1.example"
    dialog = InviteCodeDialog(code)
    qtbot.addWidget(dialog)

    dialog.copy_button.click()

    assert QGuiApplication.clipboard().text() == code
    assert dialog.status_label.text() == "Код скопирован в буфер обмена."
