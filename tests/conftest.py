"""Общие фикстуры тестов."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from core import bootstrap, i18n

# Тесты не должны открывать настоящие окна.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolate_bootstrap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Уводит указатель каталогов из профиля пользователя во временный каталог."""
    profile = tmp_path / "profile"
    monkeypatch.setattr(
        bootstrap,
        "user_config_dir",
        lambda *_args, **_kwargs: str(profile / "config"),
    )
    monkeypatch.setattr(
        bootstrap,
        "user_data_dir",
        lambda *_args, **_kwargs: str(profile / "data"),
    )


@pytest.fixture(autouse=True)
def reset_locale() -> Iterator[None]:
    """Каждый тест начинает с языка по умолчанию."""
    i18n.set_user_locales_dir(None)
    i18n.reset()
    yield
    i18n.set_user_locales_dir(None)
    i18n.reset()


@pytest.fixture(autouse=True)
def reset_stylesheet() -> Iterator[None]:
    """Не даёт глобальной теме одного окна протечь в следующий тест."""
    yield
    app = QApplication.instance()
    if app is not None:
        app.setStyleSheet("")


@pytest.fixture
def project_root() -> Path:
    """Корень проекта."""
    return Path(__file__).resolve().parents[1]


@pytest.fixture
def app_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Изолированный каталог данных приложения.

    ``core.paths`` будет учитывать ``SYNCMACHINE_HOME``, поэтому тесты
    не трогают реальные ``identity.json`` и ``config.json`` пользователя.
    """
    home = tmp_path / "app_home"
    home.mkdir()
    monkeypatch.setenv("SYNCMACHINE_HOME", str(home))
    return home
