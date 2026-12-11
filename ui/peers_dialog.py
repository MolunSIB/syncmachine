"""Управление пирами: таблица, доверие и коды приглашения.

``PeersPanel`` — самостоятельная панель, которую показывает левая вкладка
«Пиры». ``PeersDialog`` оставлен как обёртка для прежнего сценария открытия
отдельным окном. Все сетевые операции и записи хранилища идут в фоне, чтобы
интерфейс оставался отзывчивым.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Mapping
from typing import Protocol

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.config import SyncthingConfig
from core.errors import SyncMachineError
from core.i18n import tr
from core.identity import Identity
from core.invite import Invite, decode_invite, encode_invite
from core.peer_store import Peer, PeerStatus, PeerStore
from core.sync_engine import SyncthingClient
from ui.async_task import TaskRunner
from ui.notifications import confirm
from ui.table_sizing import configure_table_sizing, fit_table_columns

_STATUS_KEYS = {
    PeerStatus.PENDING: "ui.peer_status.pending",
    PeerStatus.TRUSTED: "ui.peer_status.trusted",
    PeerStatus.REJECTED: "ui.peer_status.rejected",
}

_STATUS_OPERATIONS = {
    "trust": "ui.peers.trusted",
    "reject": "ui.peers.rejected",
    "revoke": "ui.peers.revoked",
}


class DeviceIdClient(Protocol):
    """Минимальный клиент Syncthing для получения device ID."""

    def my_device_id(self) -> str:
        """Возвращает device ID локального Syncthing."""


ClientFactory = Callable[[SyncthingConfig], DeviceIdClient]


def _device_key(device_id: str) -> str:
    """Приводит device ID к виду без разделителей для сравнения."""
    return device_id.strip().replace("-", "").replace(" ", "").upper()


class PeersPanel(QWidget):
    """Таблица известных пиров и решения по доверию."""

    changed = Signal()
    removed = Signal(object)

    def __init__(
        self,
        store: PeerStore,
        identity: Identity,
        syncthing: SyncthingConfig | None = None,
        parent: QWidget | None = None,
        *,
        client_factory: ClientFactory = SyncthingClient,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._identity = identity
        self._syncthing = syncthing or SyncthingConfig()
        self._client_factory = client_factory
        self._runner = TaskRunner(self)
        self._connections: dict[str, bool] | None = None
        self._busy = False
        self._columns_user_sized = False
        self._fitting_columns = False

        self.table = QTableWidget(0, 7, self)
        self.table.setHorizontalHeaderLabels(
            [
                tr("ui.peers.display_name"),
                tr("ui.peers.login"),
                tr("ui.peers.hostname"),
                tr("ui.peers.status"),
                tr("ui.peers.device_id"),
                tr("ui.peers.network"),
                tr("ui.peers.direction"),
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        configure_table_sizing(
            self.table,
            widths={0: 160, 1: 160, 2: 150, 3: 120, 4: 220, 5: 100, 6: 150},
            minimum_section=64,
        )
        self.table.horizontalHeader().sectionResized.connect(self._column_resized)
        self.table.itemDoubleClicked.connect(self._on_double_click)
        self.table.itemSelectionChanged.connect(self._update_actions)

        self.trust_button = QPushButton(tr("ui.peers.trust"), self)
        self.reject_button = QPushButton(tr("ui.peers.reject"), self)
        self.revoke_button = QPushButton(tr("ui.peers.revoke"), self)
        self.rename_button = QPushButton(tr("ui.peers.rename"), self)
        self.remove_button = QPushButton(tr("ui.peers.remove"), self)
        self.invite_button = QPushButton(tr("ui.peers.invite"), self)
        self.add_button = QPushButton(tr("ui.peers.add_by_code"), self)
        self.trust_button.setToolTip(tr("ui.peers.trust_hint"))
        self.reject_button.setToolTip(tr("ui.peers.reject_hint"))
        self.revoke_button.setToolTip(tr("ui.peers.revoke_hint"))
        self.rename_button.setToolTip(tr("ui.peers.rename_hint_button"))
        self.remove_button.setToolTip(tr("ui.peers.remove_hint"))
        self.trust_button.clicked.connect(lambda: self._change_status("trust"))
        self.reject_button.clicked.connect(lambda: self._change_status("reject"))
        self.revoke_button.clicked.connect(lambda: self._change_status("revoke"))
        self.rename_button.clicked.connect(self._rename_selected)
        self.remove_button.clicked.connect(self._remove_selected)
        self.invite_button.clicked.connect(self._invite)
        self.add_button.clicked.connect(self._add_by_code)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)

        buttons = QHBoxLayout()
        for button in (
            self.trust_button,
            self.reject_button,
            self.revoke_button,
            self.rename_button,
            self.remove_button,
        ):
            buttons.addWidget(button)
        buttons.addStretch(1)
        buttons.addWidget(self.invite_button)
        buttons.addWidget(self.add_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status_label)
        layout.addLayout(buttons)

        self.refresh()

    def set_syncthing(self, syncthing: SyncthingConfig) -> None:
        """Обновляет параметры Syncthing для приглашений."""
        self._syncthing = syncthing

    def set_connections(self, connections: Mapping[str, bool] | None) -> None:
        """Запоминает состояние сети и обновляет отметки в таблице.

        ``None`` означает, что данных ещё нет; в этом случае колонка «Сеть»
        показывает прочерк, а не ложное «не в сети».
        """
        self._connections = (
            {_device_key(key): bool(value) for key, value in connections.items()}
            if connections is not None
            else None
        )
        self.refresh()

    def refresh(self) -> None:
        """Перечитывает пиров и заполняет таблицу."""
        selected = self.selected_login()
        peers = self._store.peers()
        self.table.setRowCount(len(peers))
        for row, peer in enumerate(peers):
            name_item = QTableWidgetItem(peer.display_name)
            name_item.setData(Qt.ItemDataRole.UserRole, peer.login)
            name_item.setToolTip(tr("ui.peers.rename_hint"))
            self.table.setItem(row, 0, name_item)
            login_item = QTableWidgetItem(peer.login)
            login_item.setData(Qt.ItemDataRole.UserRole, peer.login)
            login_item.setToolTip(peer.login)
            self.table.setItem(row, 1, login_item)
            hostname_item = QTableWidgetItem(peer.hostname)
            hostname_item.setToolTip(peer.hostname)
            self.table.setItem(row, 2, hostname_item)
            self.table.setItem(
                row,
                3,
                QTableWidgetItem(tr(_STATUS_KEYS.get(peer.status, "ui.status.unknown"))),
            )
            device_item = QTableWidgetItem(peer.syncthing_device_id or "")
            device_item.setToolTip(peer.syncthing_device_id or "")
            self.table.setItem(row, 4, device_item)
            self.table.setItem(row, 5, QTableWidgetItem(self._network_text(peer)))
            self.table.setItem(row, 6, QTableWidgetItem(self._direction_text(peer)))
        self._fit_columns()
        matched = False
        if selected is not None:
            for row, peer in enumerate(peers):
                if peer.login == selected:
                    self.table.selectRow(row)
                    matched = True
                    break
        if not matched:
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        if not peers:
            self._show_status(tr("ui.peers.empty"))
        elif self.status_label.text() == tr("ui.peers.empty"):
            self._show_status("")
        self._update_actions()

    def selected_login(self) -> str | None:
        """Логин выбранного пира или ``None``."""
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 1) or self.table.item(row, 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else item.text()

    def _column_resized(self, *_args: object) -> None:
        """Запоминает, что пользователь сам выставил ширину столбцов."""
        if not self._fitting_columns:
            self._columns_user_sized = True

    def _fit_columns(self) -> None:
        """Подбирает ширину столбцов, пока пользователь её не менял."""
        if self._columns_user_sized:
            return
        self._fitting_columns = True
        try:
            fit_table_columns(self.table, minimum=64, maximum=420)
            self.table.setColumnWidth(3, max(self.table.columnWidth(3), 120))
        finally:
            self._fitting_columns = False

    def _update_actions(self) -> None:
        """Включает только операции, подходящие для состояния выбранного пира."""
        peer = self._store.get(login) if (login := self.selected_login()) else None
        ready = not self._busy and peer is not None
        self.table.setEnabled(not self._busy)
        self.invite_button.setEnabled(not self._busy)
        self.add_button.setEnabled(not self._busy)
        self.trust_button.setEnabled(
            ready and peer is not None and peer.status is not PeerStatus.TRUSTED
        )
        self.reject_button.setEnabled(
            ready and peer is not None and peer.status is PeerStatus.PENDING
        )
        self.revoke_button.setEnabled(
            ready and peer is not None and peer.status is PeerStatus.TRUSTED
        )
        self.rename_button.setEnabled(ready)
        self.remove_button.setEnabled(ready)

    def invite_code(self, device_id: str) -> str:
        """Собирает код приглашения для этого узла."""
        invite = Invite(
            device_id=device_id,
            login=self._identity.login,
            public_key=self._identity.public_key,
            hostname=socket.gethostname().strip() or tr("ui.peers.unknown_host"),
        )
        return encode_invite(invite)

    def add_peer_by_code(self, code: str, nickname: str = "") -> Peer:
        """Разбирает код, регистрирует пира и сразу задаёт никнейм."""
        invite = decode_invite(code)
        peer = self._store.register(
            invite.login,
            invite.public_key,
            invite.hostname,
            invite.device_id,
        )
        if nickname.strip():
            peer = self._store.set_nickname(peer.login, nickname)
        self.refresh()
        return peer

    def _network_text(self, peer: Peer) -> str:
        if self._connections is None or not peer.syncthing_device_id:
            return tr("ui.peers.network_unknown")
        connected = self._connections.get(_device_key(peer.syncthing_device_id))
        if connected is None:
            return tr("ui.peers.network_unknown")
        key = "ui.peers.network_online" if connected else "ui.peers.network_offline"
        return tr(key)

    def _direction_text(self, peer: Peer) -> str:
        """Показывает, кто кого добавил: обмен, ожидание или отказ."""
        if peer.status is PeerStatus.TRUSTED:
            connected = (
                self._connections is not None
                and peer.syncthing_device_id is not None
                and self._connections.get(_device_key(peer.syncthing_device_id), False)
            )
            key = "ui.peers.direction_mutual" if connected else "ui.peers.direction_trusted"
            return tr(key)
        if peer.status is PeerStatus.REJECTED:
            return tr("ui.peers.direction_rejected")
        return tr("ui.peers.direction_pending")

    def _on_double_click(self, item: QTableWidgetItem) -> None:
        if item.column() == 0:
            self._rename_selected()

    def _rename_selected(self) -> None:
        login = self.selected_login()
        if login is None:
            self._show_status(tr("ui.peers.select"), error=True)
            return
        peer = self._store.get(login)
        current = peer.nickname if peer is not None and peer.nickname else ""
        nickname, accepted = QInputDialog.getText(
            self,
            tr("ui.peers.rename_title"),
            tr("ui.peers.rename_prompt", login=login),
            text=current,
        )
        if not accepted:
            return
        self.set_nickname(login, nickname)

    def set_nickname(self, login: str, nickname: str) -> None:
        """Сохраняет никнейм пира в фоне."""
        self._set_busy(True)
        self._runner.run(
            lambda: self._store.set_nickname(login, nickname),
            on_success=self._nickname_changed,
            on_error=self._nickname_failed,
        )

    def _nickname_changed(self, peer: object) -> None:
        self._set_busy(False)
        self.refresh()
        login = peer.login if isinstance(peer, Peer) else ""
        self._show_status(tr("ui.peers.renamed", login=login))
        self.changed.emit()

    def _nickname_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message, error=True)

    def _change_status(self, operation: str) -> None:
        login = self.selected_login()
        if login is None:
            self._show_status(tr("ui.peers.select"), error=True)
            return
        self._set_busy(True)
        self._runner.run(
            lambda: self._apply_status(operation, login),
            on_success=lambda peer: self._status_changed(peer, operation),
            on_error=self._failed,
        )

    def _apply_status(self, operation: str, login: str) -> Peer:
        if operation == "trust":
            return self._store.trust(login)
        if operation == "reject":
            return self._store.reject(login)
        return self._store.revoke(login)

    def _status_changed(self, peer: object, operation: str) -> None:
        self._set_busy(False)
        self.refresh()
        login = peer.login if isinstance(peer, Peer) else ""
        key = _STATUS_OPERATIONS.get(operation, "ui.common.ok")
        self._show_status(tr(key, login=login))
        self.changed.emit()

    def _remove_selected(self) -> None:
        """Удаляет выбранного пира после подтверждения."""
        login = self.selected_login()
        if login is None:
            self._show_status(tr("ui.peers.select"), error=True)
            return
        peer = self._store.get(login)
        if peer is None:
            return
        message = tr(
            "ui.peers.remove_confirm",
            name=peer.display_name,
            login=peer.login,
        )
        if not confirm(self, message):
            return
        self._set_busy(True)
        self._runner.run(
            lambda: self._delete_peer(peer),
            on_success=self._peer_removed,
            on_error=self._failed,
        )

    def _delete_peer(self, peer: Peer) -> tuple[Peer, str | None]:
        """Убирает устройство из Syncthing и запись о пире из хранилища.

        Если Syncthing недоступен, пир всё равно удаляется локально: иначе
        пользователь не смог бы убрать ненужную запись без запущенного
        демона. Предупреждение возвращается в интерфейс отдельно.
        """
        warning: str | None = None
        if peer.syncthing_device_id:
            try:
                client = self._client_factory(self._syncthing)
                remove = getattr(client, "remove_device", None)
                if callable(remove):
                    remove(peer.syncthing_device_id)
            except SyncMachineError as exc:
                warning = str(exc)
            except OSError as exc:
                warning = str(exc)
        self._store.remove(peer.login)
        return peer, warning

    def _peer_removed(self, result: object) -> None:
        self._set_busy(False)
        peer: Peer | None = None
        warning: str | None = None
        if isinstance(result, tuple) and len(result) == 2:
            candidate, note = result
            if isinstance(candidate, Peer):
                peer = candidate
            if isinstance(note, str) and note:
                warning = note
        self.refresh()
        login = peer.login if peer is not None else ""
        if warning is not None:
            self._show_status(
                tr("ui.peers.removed_with_warning", login=login, error=warning),
                error=True,
            )
        else:
            self._show_status(tr("ui.peers.removed", login=login))
        if peer is not None:
            self.removed.emit(peer)
        self.changed.emit()

    def _invite(self) -> None:
        self._set_busy(True)
        self._show_status(tr("ui.peers.loading"))
        client = self._client_factory(self._syncthing)
        self._runner.run(
            client.my_device_id,
            on_success=self._show_invite,
            on_error=self._invite_failed,
        )

    def _show_invite(self, device_id: object) -> None:
        self._set_busy(False)
        try:
            code = self.invite_code(str(device_id))
        except SyncMachineError as exc:
            self._show_status(str(exc), error=True)
            return
        InviteCodeDialog(code, self).exec()

    def _invite_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(tr("ui.peers.no_device", error=message), error=True)

    def _add_by_code(self) -> None:
        dialog = AddPeerDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        code = dialog.code()
        if not code:
            return
        nickname = dialog.nickname()
        self._set_busy(True)
        self._runner.run(
            lambda: self.add_peer_by_code(code, nickname),
            on_success=self._peer_added,
            on_error=self._add_failed,
        )

    def _peer_added(self, peer: object) -> None:
        self._set_busy(False)
        login = peer.login if isinstance(peer, Peer) else ""
        self._show_status(tr("ui.peers.added", login=login))
        self.changed.emit()

    def _add_failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(tr("ui.peers.add_failed", error=message), error=True)

    def _failed(self, message: str) -> None:
        self._set_busy(False)
        self._show_status(message, error=True)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._update_actions()

    def _show_status(self, message: str, *, error: bool = False) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #b00020;" if error else "")


class PeersDialog(QDialog):
    """Отдельное окно с той же панелью пиров."""

    def __init__(
        self,
        store: PeerStore,
        identity: Identity,
        syncthing: SyncthingConfig | None = None,
        parent: QWidget | None = None,
        *,
        client_factory: ClientFactory = SyncthingClient,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("ui.peers.title"))
        self.setMinimumSize(680, 360)

        self.panel = PeersPanel(
            store,
            identity,
            syncthing,
            self,
            client_factory=client_factory,
        )
        # Публичные поля сохраняют прежний интерфейс диалога для внешнего кода.
        self.table = self.panel.table
        self.trust_button = self.panel.trust_button
        self.reject_button = self.panel.reject_button
        self.revoke_button = self.panel.revoke_button
        self.rename_button = self.panel.rename_button
        self.remove_button = self.panel.remove_button
        self.invite_button = self.panel.invite_button
        self.add_button = self.panel.add_button
        self.status_label = self.panel.status_label

        self.close_button = QPushButton(tr("ui.common.close"), self)
        self.close_button.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.panel, 1)
        layout.addLayout(buttons)

    def refresh(self) -> None:
        """Перечитывает пиров и заполняет таблицу."""
        self.panel.refresh()

    def selected_login(self) -> str | None:
        """Логин выбранного пира или ``None``."""
        return self.panel.selected_login()

    def invite_code(self, device_id: str) -> str:
        """Собирает код приглашения для этого узла."""
        return self.panel.invite_code(device_id)

    def add_peer_by_code(self, code: str, nickname: str = "") -> Peer:
        """Разбирает код и регистрирует пира."""
        return self.panel.add_peer_by_code(code, nickname)


class InviteCodeDialog(QDialog):
    """Показывает готовый код приглашения и копирует его."""

    def __init__(self, code: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("ui.peers.invite_title"))
        self.setMinimumWidth(560)

        hint = QLabel(tr("ui.peers.invite_hint"), self)
        hint.setWordWrap(True)
        self.code_edit = QPlainTextEdit(code, self)
        self.code_edit.setReadOnly(True)
        self.code_edit.setMinimumHeight(120)

        self.status_label = QLabel("", self)
        self.copy_button = QPushButton(tr("ui.peers.copy"), self)
        close_button = QPushButton(tr("ui.common.close"), self)
        self.copy_button.clicked.connect(lambda: self._copy(code))
        close_button.clicked.connect(self.accept)

        buttons = QHBoxLayout()
        buttons.addWidget(self.status_label)
        buttons.addStretch(1)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(close_button)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.code_edit)
        layout.addLayout(buttons)

    def _copy(self, code: str) -> None:
        QGuiApplication.clipboard().setText(code)
        self.status_label.setText(tr("ui.peers.copied"))


class AddPeerDialog(QDialog):
    """Ввод кода приглашения другого компьютера."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("ui.peers.add_title"))
        self.setMinimumWidth(560)

        hint = QLabel(tr("ui.peers.code_hint"), self)
        hint.setWordWrap(True)
        self.code_edit = QPlainTextEdit(self)
        self.code_edit.setPlaceholderText(tr("ui.peers.code"))
        self.code_edit.setMinimumHeight(120)

        self.name_label = QLabel(tr("ui.peers.name_optional"), self)
        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText(tr("ui.peers.name_placeholder"))
        self.name_hint = QLabel(tr("ui.peers.name_placeholder"), self)
        self.name_hint.setWordWrap(True)
        self.name_hint.setObjectName("hint")

        self.ok_button = QPushButton(tr("ui.common.ok"), self)
        self.ok_button.setEnabled(False)
        self.cancel_button = QPushButton(tr("ui.common.cancel"), self)
        self.code_edit.textChanged.connect(self._update_ok)
        self.ok_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.addWidget(hint)
        layout.addWidget(self.code_edit)
        layout.addWidget(self.name_label)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.name_hint)
        layout.addLayout(buttons)

    def code(self) -> str:
        """Введённый код без пробелов по краям."""
        return self.code_edit.toPlainText().strip()

    def nickname(self) -> str:
        """Необязательный никнейм нового пира."""
        return self.name_edit.text().strip()

    def _update_ok(self) -> None:
        code = self.code()
        self.ok_button.setEnabled(bool(code))
        hostname = ""
        if code:
            try:
                hostname = decode_invite(code).hostname.strip()
            except SyncMachineError:
                hostname = ""
        if hostname:
            self.name_edit.setPlaceholderText(hostname)
            self.name_hint.setText(tr("ui.peers.name_hint", hostname=hostname))
        else:
            self.name_edit.setPlaceholderText(tr("ui.peers.name_placeholder"))
            self.name_hint.setText(tr("ui.peers.name_placeholder"))


__all__ = ["AddPeerDialog", "InviteCodeDialog", "PeersDialog", "PeersPanel"]
