# ruff: noqa: E501  (Korean messages count as double width)
"""deploy-ledger.json (docs/contracts/state.md section 6).

The manager records only what it created itself. Cleanup deletes only these entries, found by `ref`
(never by name, T-23). An entry is written as "creating" BEFORE the resource is made, so a crash in
between still leaves a trace.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import ManagerError
from .project import assert_no_secrets

LEDGER_NAME = "deploy-ledger.json"
KINDS = ("vm", "disk", "seed_iso", "image", "drs_rule")
STATES = ("creating", "created", "deleted", "delete_failed")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def bad_ledger() -> ManagerError:
    return ManagerError(
        500,
        "bad_ledger",
        "배포 기록 파일을 읽을 수 없습니다.",
        "deploy-ledger.json을 확인하세요. 파일을 직접 지우지 마세요.",
    )


class Ledger:
    def __init__(self, folder: Path, secret_values: Any = lambda: []) -> None:
        self.path = Path(folder) / LEDGER_NAME
        self._secret_values = secret_values
        self._lock = threading.RLock()

    # ---- read ---------------------------------------------------------------------------------
    def read(self) -> dict[str, Any] | None:
        with self._lock:
            if not self.path.exists():
                return None
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise bad_ledger() from None
            if not isinstance(data, dict) or not isinstance(data.get("resources", []), list):
                raise bad_ledger()
            data.setdefault("resources", [])
            return data

    def live_resources(self) -> list[dict[str, Any]]:
        data = self.read() or {}
        return [r for r in data.get("resources", []) if r.get("state") != "deleted"]

    # ---- write --------------------------------------------------------------------------------
    def _write(self, data: dict[str, Any]) -> None:
        assert_no_secrets(data, list(self._secret_values()))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".ledger-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def start(self, project_name: str) -> dict[str, Any]:
        """Begin a new deploy. Refuses to overwrite a ledger that still lists live resources."""
        with self._lock:
            if self.live_resources():
                raise ManagerError(
                    409,
                    "ledger_not_empty",
                    "이전 배포에서 만든 자원이 아직 기록에 남아 있습니다.",
                    "[이어서 하기] 또는 [정리]를 먼저 진행하세요. 기록을 지우면 만든 VM을 추적할 수 없습니다.",
                )
            now = datetime.now().astimezone()
            data = {
                "schema_version": 1,
                "project": project_name,
                "deploy_id": f"{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}",
                "created": now.isoformat(timespec="seconds"),
                "cluster_join_started": False,
                "resources": [],
            }
            self._write(data)
            return data

    def add(
        self, kind: str, hypervisor_id: str, name: str, ref: str, location: str, slot: str | None, state: str = "creating",
        added_by: str = "deploy", hostname: str | None = None, ip: str | None = None,
    ) -> str:
        if kind not in KINDS or state not in STATES:
            raise ValueError(kind)
        with self._lock:
            data = self.read()
            if data is None:
                raise bad_ledger()
            rid = f"r-{len(data['resources']) + 1:04d}"
            data["resources"].append({
                "id": rid, "kind": kind, "hypervisor_id": hypervisor_id, "name": name, "ref": ref,
                "location": location, "slot": slot, "created_at": _now(), "state": state, "added_by": added_by,
            } | ({"hostname": hostname, "ip": ip} if hostname or ip else {}))  # fmt: skip
            self._write(data)
            return rid

    def update(self, rid: str, **changes: Any) -> None:
        with self._lock:
            data = self.read()
            if data is None:
                raise bad_ledger()
            for r in data["resources"]:
                if r.get("id") == rid:
                    r.update(changes)
                    break
            else:
                raise KeyError(rid)
            self._write(data)

    def mark_add_node_done(self, slots: set[str]) -> None:
        """`bp-cluster-join --add-node` succeeded for these slots: their resources are part of the cluster now (D-73)."""
        with self._lock:
            data = self.read()
            if data is None:
                raise bad_ledger()
            for r in data["resources"]:
                if r.get("added_by") == "add_node" and r.get("slot") in slots:
                    r["add_node_done"] = True
            self._write(data)

    def mark_abandoned(self, slots: set[str]) -> None:
        """The add-node of these slots was abandoned on the controller (D-80): the resources stay listed so the normal
        cleanup can delete them, and nothing is left that could resume them."""
        with self._lock:
            data = self.read()
            if data is None:
                raise bad_ledger()
            for r in data["resources"]:
                if r.get("added_by") == "add_node" and r.get("slot") in slots:
                    r["add_node_abandoned"] = True
            self._write(data)

    def find(self, hypervisor_id: str, kind: str, name: str) -> dict[str, Any] | None:
        for r in reversed(self.live_resources()):
            if (r.get("hypervisor_id"), r.get("kind"), r.get("name")) == (hypervisor_id, kind, name):
                return r
        return None

    def set_cluster_join_started(self) -> None:
        with self._lock:
            data = self.read()
            if data is None:
                raise ManagerError(404, "no_ledger", "배포 기록이 없습니다.", "아직 배포하지 않았습니다.")
            data["cluster_join_started"] = True
            self._write(data)


def is_open_add_node(r: dict[str, Any]) -> bool:
    """Resource made by an add-node job whose join has not finished: the only kind a slot cleanup may touch after
    cluster-join started (D-73)."""
    return r.get("added_by") == "add_node" and not r.get("add_node_done")
