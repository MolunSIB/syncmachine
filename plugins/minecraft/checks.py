"""Проверки плагина Minecraft перед запуском и синхронизацией."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from core.i18n import tr
from core.plugin_base import Check, CheckResult, PluginContext

from .server_process import is_port_open
from .server_properties import effective_port, read_server_port, read_server_properties
from .settings import SCRIPT_SUFFIXES, is_host, text


def build_checks() -> tuple[Check, ...]:
    """Проверки в порядке показа пользователю."""
    return (
        Check("java", tr("plugin.minecraft.check.java.title"), _check_java),
        Check("files", tr("plugin.minecraft.check.files.title"), _check_files),
        Check(
            "properties",
            tr("plugin.minecraft.check.properties.title"),
            _check_properties,
        ),
        Check("port", tr("plugin.minecraft.check.port.title"), _check_port),
    )


def _check_java(context: PluginContext) -> CheckResult:
    if not is_host(context.folder_settings):
        return CheckResult(True)
    if text(context.folder_settings.get("start_script")):
        return CheckResult(True)

    java_path = text(context.folder_settings.get("java_path"))
    if java_path:
        path = Path(java_path).expanduser()
        if not path.is_file():
            return CheckResult(
                False,
                tr("plugin.minecraft.check.java.missing", path=path),
            )
        return CheckResult(True)

    if shutil.which("java") is None:
        return CheckResult(False, tr("plugin.minecraft.check.java.not_found"))
    return CheckResult(True)


def _check_files(context: PluginContext) -> CheckResult:
    if not is_host(context.folder_settings):
        return CheckResult(True)

    script = text(context.folder_settings.get("start_script"))
    if script:
        path = context.folder_path / script
        if not path.is_file():
            return CheckResult(
                False,
                tr("plugin.minecraft.check.files.script_missing", path=path),
            )
        suffix = path.suffix.lower()
        if suffix not in SCRIPT_SUFFIXES:
            return CheckResult(
                False,
                tr("plugin.minecraft.check.files.script_type", path=path),
            )
        if (suffix in (".bat", ".cmd") and os.name != "nt") or (
            suffix == ".sh" and os.name == "nt"
        ):
            return CheckResult(
                False,
                tr("plugin.minecraft.check.files.script_platform", path=path),
            )
        return CheckResult(True)

    jar = text(context.folder_settings.get("server_jar"))
    if not jar:
        return CheckResult(False, tr("plugin.minecraft.check.files.not_configured"))
    path = context.folder_path / jar
    if not path.is_file():
        return CheckResult(
            False,
            tr("plugin.minecraft.check.files.jar_missing", path=path),
        )
    return CheckResult(True)


def _check_properties(context: PluginContext) -> CheckResult:
    if not is_host(context.folder_settings):
        return CheckResult(True)

    path = context.folder_path / "server.properties"
    if not path.is_file():
        return CheckResult(True)

    properties = read_server_properties(context.folder_path)
    if "server-port" in properties and read_server_port(context.folder_path) is None:
        return CheckResult(
            False,
            tr("plugin.minecraft.check.properties.invalid", path=path),
        )
    return CheckResult(True)


def _check_port(context: PluginContext) -> CheckResult:
    if not is_host(context.folder_settings):
        return CheckResult(True)

    port = effective_port(context.folder_path, context.folder_settings.get("port"))
    if is_port_open(port):
        return CheckResult(
            False,
            tr("plugin.minecraft.check.port.busy", port=port),
        )
    return CheckResult(True)
