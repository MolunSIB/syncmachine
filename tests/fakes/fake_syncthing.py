"""Фейковый Syncthing REST API для тестов без реального демона."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_DEVICE_ID = "-".join(["AAAAAAA"] * 8)


@dataclass
class FakeResponse:
    """Ответ, повторяющий нужные поля requests.Response."""

    status_code: int
    payload: Any = None
    body_text: str = ""

    @property
    def text(self) -> str:
        if self.body_text:
            return self.body_text
        if self.payload is None:
            return ""
        return json.dumps(self.payload, ensure_ascii=False)

    def json(self) -> Any:
        if self.payload is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self.payload


class FakeSyncthing:
    """Хранит папки и устройства в памяти и отвечает как Syncthing."""

    def __init__(
        self,
        device_id: str = DEFAULT_DEVICE_ID,
        api_key: str = "test-key",
    ) -> None:
        self.device_id = device_id
        self.api_key = api_key
        self.folders: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, dict[str, Any]] = {}
        self.folder_states: dict[str, dict[str, Any]] = {}
        self.connections: dict[str, dict[str, Any]] = {}
        self.pending_devices: dict[str, dict[str, Any]] = {}
        self.pending_folders: dict[str, dict[str, Any]] = {}
        self.need: dict[str, dict[str, Any]] = {}
        self.totals: dict[str, int] = {"inBytesTotal": 0, "outBytesTotal": 0}
        self.requests: list[dict[str, Any]] = []
        self.fail_status: int | None = None

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        for key, value in (kwargs.get("params") or {}).items():
            query[key] = [str(value)]
        headers = kwargs.get("headers") or {}
        self.requests.append(
            {
                "method": method,
                "path": parsed.path,
                "query": query,
                "json": kwargs.get("json"),
                "headers": headers,
            }
        )

        if headers.get("X-API-Key") != self.api_key:
            return FakeResponse(403, {"error": "Forbidden"})
        if self.fail_status is not None:
            return FakeResponse(self.fail_status, {"error": "boom"})

        path = parsed.path
        segments = [segment for segment in path.split("/") if segment]

        if method == "GET" and path == "/rest/system/status":
            return FakeResponse(200, {"myID": self.device_id, "uptime": 1})
        if method == "GET" and path == "/rest/config/folders":
            return FakeResponse(200, list(self.folders.values()))
        if path.startswith("/rest/config/folders/") and len(segments) == 4:
            return self._folder(method, segments[3], kwargs.get("json"))
        if method == "GET" and path == "/rest/config/devices":
            return FakeResponse(200, list(self.devices.values()))
        if path.startswith("/rest/config/devices/") and len(segments) == 4:
            return self._device(method, segments[3], kwargs.get("json"))
        if method == "GET" and path == "/rest/db/status":
            folder_id = (query.get("folder") or [""])[0]
            if folder_id not in self.folders:
                return FakeResponse(404, {"error": "no such folder"})
            state: dict[str, Any] = {
                "state": "idle",
                "needBytes": 0,
                "globalBytes": 0,
                "errors": 0,
            }
            state.update(self.folder_states.get(folder_id, {}))
            return FakeResponse(200, state)
        if method == "GET" and path == "/rest/db/need":
            folder_id = (query.get("folder") or [""])[0]
            if folder_id not in self.folders:
                return FakeResponse(404, {"error": "no such folder"})
            payload: dict[str, Any] = {"progress": [], "queued": [], "rest": []}
            payload.update(self.need.get(folder_id, {}))
            return FakeResponse(200, payload)
        if method == "GET" and path == "/rest/system/connections":
            return FakeResponse(200, {"connections": self.connections, "total": self.totals})
        if method == "POST" and path in ("/rest/system/pause", "/rest/system/resume"):
            paused = path.endswith("pause")
            device = (query.get("device") or [None])[0]
            targets = [device] if device is not None else list(self.connections.keys())
            for target in targets:
                if target in self.connections:
                    self.connections[target]["paused"] = paused
            return FakeResponse(200)
        if method == "GET" and path == "/rest/cluster/pending/devices":
            return FakeResponse(200, self.pending_devices)
        if method == "DELETE" and path == "/rest/cluster/pending/devices":
            device = (query.get("device") or [""])[0]
            if device not in self.pending_devices:
                return FakeResponse(404, {"error": "no such device"})
            del self.pending_devices[device]
            return FakeResponse(200)
        if method == "GET" and path == "/rest/cluster/pending/folders":
            device = (query.get("device") or [None])[0]
            if device is None:
                return FakeResponse(200, self.pending_folders)
            filtered: dict[str, Any] = {}
            for folder_id, info in self.pending_folders.items():
                offers = info.get("offeredBy", {})
                if device in offers:
                    filtered[folder_id] = {"offeredBy": {device: offers[device]}}
            return FakeResponse(200, filtered)
        if method == "DELETE" and path == "/rest/cluster/pending/folders":
            folder_id = (query.get("folder") or [""])[0]
            device = (query.get("device") or [""])[0]
            info = self.pending_folders.get(folder_id)
            if info is None or device not in info.get("offeredBy", {}):
                return FakeResponse(404, {"error": "no such folder"})
            info["offeredBy"].pop(device)
            if not info["offeredBy"]:
                del self.pending_folders[folder_id]
            return FakeResponse(200)
        if method == "POST" and path in (
            "/rest/db/scan",
            "/rest/db/override",
            "/rest/db/revert",
        ):
            # Syncthing 2.x подтверждает команды ответом 200 без тела.
            return FakeResponse(200)
        return FakeResponse(404, {"error": "not found"})

    def _folder(self, method: str, folder_id: str, body: Any) -> FakeResponse:
        if method == "GET":
            folder = self.folders.get(folder_id)
            if folder is None:
                return FakeResponse(404, {"error": "no such folder"})
            return FakeResponse(200, folder)
        if method == "PUT":
            payload = dict(body or {})
            payload["id"] = folder_id
            self.folders[folder_id] = payload
            return FakeResponse(200)
        if method == "PATCH":
            folder = self.folders.get(folder_id)
            if folder is None:
                return FakeResponse(404, {"error": "no such folder"})
            folder.update(body or {})
            return FakeResponse(200)
        if method == "DELETE":
            if folder_id not in self.folders:
                return FakeResponse(404, {"error": "no such folder"})
            del self.folders[folder_id]
            return FakeResponse(200)
        return FakeResponse(405, {"error": "method not allowed"})

    def _device(self, method: str, device_id: str, body: Any) -> FakeResponse:
        if method == "GET":
            device = self.devices.get(device_id)
            if device is None:
                return FakeResponse(404, {"error": "no such device"})
            return FakeResponse(200, device)
        if method == "PUT":
            payload = dict(body or {})
            payload["deviceID"] = device_id
            self.devices[device_id] = payload
            return FakeResponse(200)
        if method == "PATCH":
            device = self.devices.get(device_id)
            if device is None:
                return FakeResponse(404, {"error": "no such device"})
            device.update(body or {})
            return FakeResponse(200)
        if method == "DELETE":
            if device_id not in self.devices:
                return FakeResponse(404, {"error": "no such device"})
            del self.devices[device_id]
            return FakeResponse(200)
        return FakeResponse(405, {"error": "method not allowed"})
