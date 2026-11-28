"""Общие фикстуры тестов."""

from __future__ import annotations

from pathlib import Path

import pytest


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
