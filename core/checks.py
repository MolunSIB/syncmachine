"""Реестр проверок плагина и оркестратор их выполнения перед действиями.

Проверки выполняются по порядку и не прерываются на первой ошибке: интерфейс
должен показать все причины, по которым действие запрещено.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from core.errors import PluginError, SyncMachineError
from core.i18n import tr
from core.plugin_base import Check, CheckResult, FolderPlugin, PluginContext

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckOutcome:
    """Результат одной проверки."""

    check_id: str
    title: str
    ok: bool
    message: str


@dataclass(frozen=True)
class CheckReport:
    """Итог выполнения набора проверок для папки."""

    folder_id: str
    outcomes: tuple[CheckOutcome, ...]

    @property
    def ok(self) -> bool:
        """Все проверки пройдены."""
        return all(outcome.ok for outcome in self.outcomes)

    @property
    def failures(self) -> tuple[CheckOutcome, ...]:
        """Только непройденные проверки."""
        return tuple(outcome for outcome in self.outcomes if not outcome.ok)

    def summary(self) -> str:
        """Короткая строка для интерфейса."""
        if self.ok:
            return tr("check.report.ok")
        return tr("check.report.failed", count=len(self.failures))


class CheckError(SyncMachineError):
    """Проверки не пройдены, действие запрещено."""

    def __init__(self, report: CheckReport) -> None:
        super().__init__(report.summary())
        self.report = report


class CheckRegistry:
    """Проверки одного плагина, доступные по идентификатору."""

    def __init__(self, plugin: FolderPlugin) -> None:
        self._checks: dict[str, Check] = {}
        for check in plugin.register_checks():
            if check.check_id in self._checks:
                raise PluginError(
                    tr(
                        "error.plugin.check_duplicate",
                        plugin_id=plugin.plugin_id,
                        entry_id=check.check_id,
                    )
                )
            self._checks[check.check_id] = check

    @property
    def checks(self) -> tuple[Check, ...]:
        """Все проверки плагина в порядке объявления."""
        return tuple(self._checks.values())

    def get(self, check_id: str) -> Check | None:
        """Проверка по идентификатору."""
        return self._checks.get(check_id)

    def run(
        self,
        context: PluginContext,
        *,
        only: Sequence[str] | None = None,
    ) -> CheckReport:
        """Выполняет все проверки или только перечисленные."""
        checks = self.checks
        if only is not None:
            unknown = [check_id for check_id in only if check_id not in self._checks]
            if unknown:
                raise PluginError(tr("error.check.unknown", checks=", ".join(unknown)))
            checks = tuple(self._checks[check_id] for check_id in only)

        outcomes = tuple(_run_check(check, context) for check in checks)
        report = CheckReport(folder_id=context.folder_id, outcomes=outcomes)
        if not report.ok:
            logger.warning(
                tr(
                    "log.check.failed",
                    folder_id=context.folder_id,
                    checks=", ".join(outcome.check_id for outcome in report.failures),
                )
            )
        return report


def run_checks(
    plugin: FolderPlugin,
    context: PluginContext,
    *,
    only: Sequence[str] | None = None,
) -> CheckReport:
    """Создаёт реестр плагина и выполняет проверки."""
    return CheckRegistry(plugin).run(context, only=only)


def require_checks(
    plugin: FolderPlugin,
    context: PluginContext,
    *,
    only: Sequence[str] | None = None,
) -> CheckReport:
    """Выполняет проверки и запрещает действие при провале."""
    report = run_checks(plugin, context, only=only)
    if not report.ok:
        raise CheckError(report)
    return report


def _run_check(check: Check, context: PluginContext) -> CheckOutcome:
    try:
        result = check.run(context)
    except Exception as exc:
        logger.exception(tr("log.check.exception", title=check.title))
        return CheckOutcome(
            check_id=check.check_id,
            title=check.title,
            ok=False,
            message=tr("check.exception", title=check.title, error=exc),
        )

    if not isinstance(result, CheckResult):
        return CheckOutcome(
            check_id=check.check_id,
            title=check.title,
            ok=False,
            message=tr("check.invalid_result", title=check.title),
        )

    message = result.message.strip()
    if not result.ok and not message:
        message = tr("check.no_message", title=check.title)
    return CheckOutcome(
        check_id=check.check_id,
        title=check.title,
        ok=result.ok,
        message=message,
    )
