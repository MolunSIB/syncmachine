"""Доменные исключения приложения.

Сообщения сразу пригодны для показа в UI: без технического шума и на русском.
"""

from __future__ import annotations


class SyncMachineError(Exception):
    """Базовая ошибка SyncMachine."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message


class IdentityError(SyncMachineError):
    """Файл идентификации отсутствует, повреждён или подменён."""


class ConfigError(SyncMachineError):
    """Конфигурация не читается или содержит недопустимые значения."""


class SyncEngineError(SyncMachineError):
    """Syncthing недоступен или вернул ошибку."""


class PluginError(SyncMachineError):
    """Плагин не загрузился или нарушил контракт."""


class ManifestError(SyncMachineError):
    """Манифест папки не удалось построить или сравнить."""


class LocalizationError(SyncMachineError):
    """Каталог локализации отсутствует, повреждён или не содержит ключ."""


class TrustError(SyncMachineError):
    """Операция с пиром противоречит правилам доверия."""


class SyncMetaError(SyncMachineError):
    """Метаданные папки в ``_syncmeta`` отсутствуют, повреждены или чужие."""


class InviteError(SyncMachineError):
    """Код приглашения пуст, повреждён или содержит чужие данные."""


class PluginPackageError(SyncMachineError):
    """Пакет плагина не прошёл проверку безопасности или манифеста."""


class PluginTrustError(SyncMachineError):
    """Хранилище доверия издателей плагинов повреждено или недоступно."""


class BootstrapError(SyncMachineError):
    """Указатель каталогов приложения отсутствует или повреждён."""


class SyncthingInstallError(SyncMachineError):
    """Не удалось установить или обновить двоичный файл Syncthing."""


class SyncthingProcessError(SyncMachineError):
    """Управляемый процесс Syncthing не запустился или не остановился."""


class ConflictError(SyncMachineError):
    """Конфликтную копию не удалось найти, проверить или разрешить."""


class VersionError(SyncMachineError):
    """Прежнюю версию файла не удалось найти, проверить или восстановить."""
