"""Точка входа приложения SyncMachine.

Реальная инициализация (логирование, конфиг, реестр плагинов, главное окно)
появится на шаге 14. Сейчас модуль только подтверждает, что каркас собран.
"""

from __future__ import annotations

import sys

from core import __version__


def main() -> int:
    """Печатает версию каркаса и завершается успешно."""
    print(f"SyncMachine {__version__} — каркас готов (шаг 1)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
