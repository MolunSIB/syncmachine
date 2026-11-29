"""Точка входа приложения SyncMachine.

Реальная инициализация (логирование, конфиг, реестр плагинов, главное окно)
появится на шаге 14. Сейчас модуль только подтверждает, что каркас собран.
"""

from __future__ import annotations

import sys

from core import __version__
from core.i18n import tr


def main() -> int:
    """Печатает версию каркаса и завершается успешно."""
    print(f"SyncMachine {__version__} — {tr('app.stub_ready')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
