# Сторонние компоненты SyncMachine

SyncMachine использует следующие компоненты. Полные тексты лицензий,
требующие включения в поставку, лежат рядом с этим файлом.

## Syncthing

- Версия: 2.1.7 (закреплена при сборке).
- Назначение: передача и синхронизация файлов.
- Лицензия: Mozilla Public License 2.0, текст в `MPL-2.0.txt`.
- Исходный код: https://github.com/syncthing/syncthing

Двоичный файл Syncthing поставляется без изменений. При первом запуске
приложение копирует его в выбранный пользователем каталог.

## PySide6 и Qt

- Назначение: графический интерфейс.
- Лицензия: GNU Lesser General Public License v3.0, текст в `LGPL-3.0.txt`.
- Исходный код: https://code.qt.io/cgit/pyside/pyside-setup.git/

Пользователь вправе заменить библиотеки Qt/PySide6 на совместимые версии.
Сборка использует динамическую загрузку библиотек из поставки PyInstaller.

## Python

- Назначение: среда выполнения.
- Лицензия: Python Software Foundation License.
- Сайт: https://www.python.org/

## requests

- Назначение: HTTP-клиент для REST API Syncthing и GitHub.
- Лицензия: Apache License 2.0.
- Исходный код: https://github.com/psf/requests

## psutil

- Назначение: управление процессами.
- Лицензия: BSD 3-Clause.
- Исходный код: https://github.com/giampaolo/psutil

## cryptography

- Назначение: Ed25519-подписи плагинов.
- Лицензия: Apache License 2.0 / BSD 3-Clause.
- Исходный код: https://github.com/pyca/cryptography

## platformdirs

- Назначение: платформенные каталоги данных.
- Лицензия: MIT.
- Исходный код: https://github.com/platformdirs/platformdirs

## PyInstaller

- Назначение: сборка исполняемого файла (только этап сборки).
- Лицензия: GPL 2.0 с исключением для сборки приложений.
- Сайт: https://pyinstaller.org/

## Плагины

Плагины не входят в exe и распространяются отдельными zip-архивами.
Плагин Minecraft в релизе подписан ключом издателя SyncMachine; отпечаток
ключа публикуется вместе с релизом.
