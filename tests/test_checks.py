"""Тесты реестра проверок и оркестратора (шаг 8)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from core.checks import (
    CheckError,
    CheckRegistry,
    require_checks,
    run_checks,
)
from core.errors import PluginError
from core.i18n import tr
from core.plugin_base import Check, CheckResult, FieldSpec, FolderPlugin, PluginContext


class ChecksPlugin(FolderPlugin):
    """Плагин с заданным набором проверок."""

    plugin_id = "checks_demo"
    title = "Проверки"

    def __init__(self, checks: Sequence[Check]) -> None:
        self._checks = tuple(checks)

    def folder_schema(self) -> Sequence[FieldSpec]:
        return ()

    def register_checks(self) -> Sequence[Check]:
        return self._checks


def make_context(tmp_path: Path) -> PluginContext:
    """Контекст папки для проверок."""
    return PluginContext(folder_id="a" * 32, folder_path=tmp_path)


def test_all_checks_pass(tmp_path: Path) -> None:
    """Порядок проверок сохраняется, успешный отчёт не содержит ошибок."""
    plugin = ChecksPlugin(
        (
            Check("first", "Первая", lambda context: CheckResult(True)),
            Check("second", "Вторая", lambda context: CheckResult(True)),
        )
    )

    report = run_checks(plugin, make_context(tmp_path))

    assert report.ok
    assert [outcome.check_id for outcome in report.outcomes] == ["first", "second"]
    assert report.failures == ()
    assert report.summary() == tr("check.report.ok")


def test_failed_check(tmp_path: Path) -> None:
    """Провал одной проверки не мешает выполнить остальные."""
    plugin = ChecksPlugin(
        (
            Check("first", "Первая", lambda context: CheckResult(True)),
            Check("second", "Вторая", lambda context: CheckResult(False, "нет порта")),
            Check("third", "Третья", lambda context: CheckResult(True)),
        )
    )

    report = run_checks(plugin, make_context(tmp_path))

    assert not report.ok
    assert len(report.outcomes) == 3
    assert report.failures[0].check_id == "second"
    assert report.failures[0].message == "нет порта"
    assert "1" in report.summary()


def test_failed_check_without_message(tmp_path: Path) -> None:
    """Провал без пояснения получает понятный текст по умолчанию."""
    plugin = ChecksPlugin((Check("second", "Вторая", lambda context: CheckResult(False)),))

    report = run_checks(plugin, make_context(tmp_path))

    assert report.failures[0].message == tr("check.no_message", title="Вторая")


def test_exception_is_isolated(tmp_path: Path) -> None:
    """Исключение внутри проверки не прерывает остальные проверки."""
    plugin = ChecksPlugin(
        (
            Check("broken", "Сломанная", lambda context: _raise("boom")),
            Check("second", "Вторая", lambda context: CheckResult(True)),
        )
    )

    report = run_checks(plugin, make_context(tmp_path))

    assert not report.ok
    assert len(report.outcomes) == 2
    assert "boom" in report.outcomes[0].message
    assert report.outcomes[1].ok


def test_invalid_result(tmp_path: Path) -> None:
    """Проверка обязана вернуть CheckResult."""
    plugin = ChecksPlugin(
        (Check("broken", "Сломанная", lambda context: None),)  # type: ignore[arg-type,return-value]
    )

    report = run_checks(plugin, make_context(tmp_path))

    assert not report.ok
    assert report.failures[0].message == tr("check.invalid_result", title="Сломанная")


def test_empty_check_list(tmp_path: Path) -> None:
    """Плагин без проверок не блокирует действие."""
    report = run_checks(ChecksPlugin(()), make_context(tmp_path))

    assert report.ok
    assert report.outcomes == ()
    assert report.summary() == tr("check.report.ok")


def test_registry_lookup(tmp_path: Path) -> None:
    """Реестр отдаёт проверки по идентификатору."""
    plugin = ChecksPlugin((Check("first", "Первая", lambda context: CheckResult(True)),))
    registry = CheckRegistry(plugin)

    assert [check.check_id for check in registry.checks] == ["first"]
    assert registry.get("first") is not None
    assert registry.get("missing") is None


def test_only_selected_checks(tmp_path: Path) -> None:
    """Можно выполнить только выбранные проверки в заданном порядке."""
    plugin = ChecksPlugin(
        (
            Check("first", "Первая", lambda context: CheckResult(True)),
            Check("second", "Вторая", lambda context: CheckResult(True)),
            Check("third", "Третья", lambda context: CheckResult(True)),
        )
    )

    report = run_checks(plugin, make_context(tmp_path), only=("third", "first"))

    assert [outcome.check_id for outcome in report.outcomes] == ["third", "first"]


def test_unknown_check_in_only(tmp_path: Path) -> None:
    """Неизвестный идентификатор в фильтре — ошибка программиста."""
    plugin = ChecksPlugin((Check("first", "Первая", lambda context: CheckResult(True)),))

    with pytest.raises(PluginError):
        run_checks(plugin, make_context(tmp_path), only=("missing",))


def test_require_checks_raises(tmp_path: Path) -> None:
    """require_checks запрещает действие и сохраняет отчёт."""
    plugin = ChecksPlugin(
        (Check("first", "Первая", lambda context: CheckResult(False, "нет порта")),)
    )

    with pytest.raises(CheckError) as error:
        require_checks(plugin, make_context(tmp_path))

    assert not error.value.report.ok
    assert error.value.report.failures[0].message == "нет порта"
    assert str(error.value) == error.value.report.summary()


def test_require_checks_returns_report(tmp_path: Path) -> None:
    """Успешные проверки возвращают отчёт."""
    plugin = ChecksPlugin((Check("first", "Первая", lambda context: CheckResult(True)),))

    report = require_checks(plugin, make_context(tmp_path))

    assert report.ok


def test_context_is_passed(tmp_path: Path) -> None:
    """Проверка получает контекст папки и её настройки."""
    seen: list[PluginContext] = []

    def remember(context: PluginContext) -> CheckResult:
        seen.append(context)
        return CheckResult(True)

    plugin = ChecksPlugin((Check("first", "Первая", remember),))
    context = PluginContext(
        folder_id="b" * 32,
        folder_path=tmp_path,
        folder_settings={"world": "world"},
    )

    run_checks(plugin, context)

    assert seen == [context]


def test_duplicate_check_ids_rejected(tmp_path: Path) -> None:
    """Реестр не принимает две проверки с одним идентификатором."""
    plugin = ChecksPlugin(
        (
            Check("first", "Первая", lambda context: CheckResult(True)),
            Check("first", "Снова первая", lambda context: CheckResult(True)),
        )
    )

    with pytest.raises(PluginError):
        CheckRegistry(plugin)


def _raise(message: str) -> CheckResult:
    raise RuntimeError(message)
