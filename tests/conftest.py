"""Общие фикстуры тестов."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from core import i18n


@pytest.fixture(autouse=True)
def reset_locale() -> Iterator[None]:
    """Каждый тест начинает с языка по умолчанию."""
    i18n.reset()
    yield
    i18n.reset()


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
