"""Background jobs (contract section 1). State goes to <project folder>/jobs/<id>.json."""

from __future__ import annotations

import json
import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import ManagerError

KINDS = {
    "image_register", "image_upload", "deploy", "vm_retry", "cluster_join", "hc_confirm",
    "cleanup", "add_node", "imagebuild_upload", "imagebuild_run",
}  # fmt: skip
# kinds that change the cluster or its VMs: none may overlap an abandon (D-80) and an abandon waits for them
CLUSTER_KINDS = ("deploy", "vm_retry", "cluster_join", "hc_confirm", "cleanup", "add_node")
ACTIVE = ("queued", "running", "waiting_operator")
CANCELLABLE = {"image_upload", "imagebuild_upload"}


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def redact(text: str, secrets_in_memory: list[str]) -> str:
    for s in secrets_in_memory:
        if s:
            text = text.replace(s, "***")
    return text


@dataclass
class Job:
    id: str
    kind: str
    state: str = "queued"
    progress: int = 0
    step: str = ""
    started: str | None = None
    finished: str | None = None
    error: dict[str, Any] | None = None
    result: Any = None
    cancel_requested: bool = field(default=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "state": self.state, "progress": self.progress,
            "step": self.step, "started": self.started, "finished": self.finished,
            "error": self.error, "result": self.result,
        }  # fmt: skip


class JobContext:
    def __init__(self, store: JobStore, job: Job) -> None:
        self._store, self.job = store, job

    def progress(self, percent: int, step: str = "") -> None:
        self.job.progress = max(0, min(100, percent))
        if step:
            self.job.step = step
        self._store._persist(self.job)

    def log(self, line: str) -> None:
        self._store._append_log(self.job.id, line)

    def set_state(self, state: str) -> None:
        self.job.state = state
        self._store._persist(self.job)

    @property
    def cancelled(self) -> bool:
        return self.job.cancel_requested


class JobStore:
    def __init__(self, folder: Callable[[], Path | None], secret_values: Callable[[], list[str]]) -> None:
        self._folder = folder  # returns the project folder or None
        self._secret_values = secret_values
        self._jobs: dict[str, Job] = {}
        self._holds: set[str] = set()
        self._logs: dict[str, list[str]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def _dir(self) -> Path | None:
        base = self._folder()
        return None if base is None else base / "jobs"

    def _persist(self, job: Job) -> None:
        d = self._dir()
        if d is None:
            return
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / f"{job.id}.json.tmp"
        tmp.write_text(json.dumps(job.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(d / f"{job.id}.json")

    def _append_log(self, job_id: str, line: str) -> None:
        line = redact(line, self._secret_values())
        with self._lock:
            self._logs.setdefault(job_id, []).append(line)
        d = self._dir()
        if d is not None:
            d.mkdir(parents=True, exist_ok=True)
            with open(d / f"{job_id}.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def submit(self, kind: str, fn: Callable[[JobContext], Any], exclusive: bool = True) -> Job:
        if kind not in KINDS:
            raise ValueError(kind)
        with self._lock:
            if exclusive and any(j.kind == kind and j.state in ACTIVE for j in self._jobs.values()):
                raise ManagerError(
                    409, "job_running", "같은 종류의 작업이 이미 실행 중입니다.", "끝난 뒤 다시 시도하세요."
                )
            if kind in CLUSTER_KINDS and self._holds:
                raise ManagerError(409, "job_running", "증설 포기가 진행 중입니다.", "끝난 뒤 다시 시도하세요.")
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            job = Job(id=f"job-{stamp}-{secrets.token_hex(2)}", kind=kind)
            self._jobs[job.id] = job
        ctx = JobContext(self, job)

        def run() -> None:
            job.state, job.started = "running", now_iso()
            self._persist(job)
            try:
                job.result = fn(ctx)
                if job.state == "running":
                    job.state = "cancelled" if job.cancel_requested else "succeeded"
                    job.progress = 100 if job.state == "succeeded" else job.progress
            except ManagerError as e:
                job.state, job.error = (
                    "failed",
                    {"code": e.code, "message": e.message, "hint": e.hint, "exit_code": e.extra.get("exit_code")},
                )
            except Exception:  # noqa: BLE001 - never leak details; the log has the type only
                job.state = "failed"
                job.error = {
                    "code": "internal_error",
                    "message": "내부 오류가 발생했습니다.",
                    "hint": "로그를 확인하세요.",
                    "exit_code": None,
                }
            job.finished = now_iso()
            self._persist(job)

        t = threading.Thread(target=run, name=job.id, daemon=True)
        self._threads[job.id] = t
        self._persist(job)
        t.start()
        return job

    def wait(self, job_id: str, timeout: float = 10.0) -> Job:
        t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)
        return self.get(job_id)

    def get(self, job_id: str) -> Job:
        job = self._jobs.get(job_id)
        if job is None:
            job = self._load(job_id)
        if job is None:
            raise ManagerError(404, "job_not_found", "작업을 찾을 수 없습니다.", "작업 목록을 새로 고치세요.")
        return job

    def _load(self, job_id: str) -> Job | None:
        d = self._dir()
        if d is None or not job_id.replace("-", "").isalnum():
            return None
        try:
            data = json.loads((d / f"{job_id}.json").read_text(encoding="utf-8"))
            return Job(
                **{
                    k: data[k]
                    for k in ("id", "kind", "state", "progress", "step", "started", "finished", "error", "result")
                }
            )
        except (OSError, ValueError, KeyError):
            return None

    def list(self) -> list[Job]:
        jobs = dict(self._jobs)
        d = self._dir()
        if d is not None and d.is_dir():
            for p in sorted(d.glob("job-*.json")):
                if p.stem not in jobs and (j := self._load(p.stem)) is not None:
                    # A job that was running when the exe closed cannot continue in this process.
                    if j.state in ("queued", "running"):
                        j.state = "failed"
                        j.error = {
                            "code": "interrupted",
                            "message": "배포 관리자가 꺼져 작업이 중단되었습니다.",
                            "hint": "이어서 하기로 다시 시작하세요.",
                            "exit_code": None,
                        }
                    jobs[j.id] = j
        return sorted(jobs.values(), key=lambda j: j.id)

    def log(self, job_id: str, offset: int) -> dict[str, Any]:
        job = self.get(job_id)
        with self._lock:
            lines = self._logs.get(job_id)
        if lines is None:
            d = self._dir()
            p = None if d is None else d / f"{job_id}.log"
            lines = p.read_text(encoding="utf-8").splitlines() if p is not None and p.exists() else []
        offset = max(0, offset)
        chunk = lines[offset:]
        return {"offset": offset + len(chunk), "lines": chunk, "eof": job.state not in ACTIVE}

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.kind not in CANCELLABLE or job.state not in ACTIVE:
            raise ManagerError(
                409, "not_cancellable", "취소할 수 없는 작업입니다.", "업로드 작업만 취소할 수 있습니다."
            )
        job.cancel_requested = True
        return job

    def resolve(self, job_id: str, state: str) -> Job:
        """Close a job that stayed in waiting_operator (the person did the manual step)."""
        job = self.get(job_id)
        if job.state != "waiting_operator" or state not in ("succeeded", "failed", "cancelled"):
            raise ManagerError(409, "not_waiting", "사람의 확인을 기다리는 작업이 아닙니다.", "")
        job.state, job.finished = state, now_iso()
        if state == "succeeded":
            job.progress = 100
        self._persist(job)
        return job

    @contextmanager
    def hold(self, name: str = "abandon") -> Iterator[None]:
        """A synchronous action that blocks cluster jobs while it runs (not a listed job: the job list follows the
        contract). It refuses to start next to a cluster job or another hold."""
        with self._lock:
            busy = any(j.kind in CLUSTER_KINDS and j.state in ACTIVE for j in self._jobs.values())
            if busy or self._holds:
                raise ManagerError(409, "job_running", "배포나 증설 작업이 진행 중입니다.", "끝난 뒤 다시 시도하세요.")
            self._holds.add(name)
        try:
            yield
        finally:
            with self._lock:
                self._holds.discard(name)

    def any_active(self) -> bool:
        return bool(self._holds) or any(j.state in ACTIVE for j in self._jobs.values())
