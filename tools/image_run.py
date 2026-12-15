"""Shared runner for bin/bp-image-build and bin/bp-image-seal.

Takes the lock, runs ansible-playbook with the bundled roles and collections and returns an exit code
from docs/contracts/exit-codes.md (0, 4, 5, 7). Python 3.9 compatible, standard library only.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANSIBLE_DIR = os.path.join(ROOT, "ansible")
LOCK_FILE = "/run/bp-deploy.lock"
LOG_DIR = "/var/log/bp-deploy"
REBOOT_MARKER = "/var/lib/bp-deploy/image-build/reboot-required"  # same as bp_image_os_reboot_marker

EXIT_OK = 0
EXIT_STEP_FAILED = 4
EXIT_LOCKED = 5
EXIT_OPERATOR = 7
EXIT_NEED_FORCE = 8  # "되돌리기 어려운 단계를 --force 없이 실행하려 함" (exit-codes.md)

# A VM that was already deployed has one of these. Sealing it would wipe live data.
DEPLOYED_MARKERS = ("/var/lib/bp-deploy/state/F90.json", "/etc/bp-deploy/answer.yaml")


class Lock:
    """Non-blocking exclusive lock shared with bp-firstboot (/run/bp-deploy.lock)."""

    def __init__(self, path: str = LOCK_FILE) -> None:
        self.path = path
        self._fh = None

    def acquire(self) -> bool:
        try:
            self._fh = open(self.path, "w")  # noqa: SIM115
            fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def release(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def guard_deployed(force: bool, markers: tuple[str, ...] | None = None) -> int:
    """Return 0 when it is safe to run image tools, EXIT_NEED_FORCE when this VM looks deployed."""
    found = [m for m in (DEPLOYED_MARKERS if markers is None else markers) if os.path.exists(m)]
    if not found or force:
        return EXIT_OK
    sys.stderr.write(
        "무엇이: 이 VM은 이미 배포된 서버로 보여 이미지 도구를 실행하지 않습니다 (발견: {}).\n"
        "왜: 봉인과 서비스 끄기는 DB 데이터, SSH 키, 네트워크 설정을 지워 운영 중인 서버를 망가뜨립니다.\n"
        "다음 할 일: 깨끗한 빌드 VM에서 실행하세요. 이 VM을 정말 이미지로 만들 때만 --force를 붙이세요.\n"
        .format(", ".join(found)))
    return EXIT_NEED_FORCE


def playbook_command(playbook: str, *, extra_vars: dict[str, str], tags: str | None = None,
                     dry_run: bool = False) -> list[str]:
    cmd = ["ansible-playbook", "-i", "localhost,", "-c", "local", os.path.join(ANSIBLE_DIR, "playbooks", playbook)]
    for key, value in extra_vars.items():
        cmd += ["-e", f"{key}={value}"]
    if tags:
        cmd += ["--tags", tags]
    if dry_run:
        cmd.append("--check")
    return cmd


def playbook_env(log_name: str) -> dict[str, str]:
    env = dict(os.environ)
    env["ANSIBLE_ROLES_PATH"] = os.path.join(ANSIBLE_DIR, "roles")
    env["ANSIBLE_COLLECTIONS_PATH"] = os.path.join(ANSIBLE_DIR, "collections")
    env.setdefault("ANSIBLE_FORCE_COLOR", "0")
    cfg = os.path.join(ANSIBLE_DIR, "ansible.cfg")
    if os.path.isfile(cfg):
        env["ANSIBLE_CONFIG"] = cfg
    if os.geteuid() == 0:
        os.makedirs(LOG_DIR, exist_ok=True)
        env["ANSIBLE_LOG_PATH"] = os.path.join(LOG_DIR, log_name)
    return env


def run_playbook(playbook: str, log_name: str, *, extra_vars: dict[str, str], tags: str | None = None,
                 dry_run: bool = False) -> int:
    """Return 0 on success, 5 when locked, 4 on failure. Reboot handling is up to the caller."""
    if shutil.which("ansible-playbook") is None:
        sys.stderr.write("무엇이: ansible-playbook이 없습니다.\n왜: 빌드 VM에 ansible-core가 필요합니다.\n"
                         "다음 할 일: 'dnf install ansible-core'로 설치한 뒤 다시 실행하세요.\n")
        return EXIT_STEP_FAILED
    lock = Lock()
    if not lock.acquire():
        sys.stderr.write(f"무엇이: 다른 bp-deploy 작업이 실행 중입니다.\n왜: {LOCK_FILE} 잠금이 잡혀 있습니다.\n"
                         "다음 할 일: 먼저 실행한 작업이 끝난 뒤 다시 실행하세요.\n")
        return EXIT_LOCKED
    try:
        cmd = playbook_command(playbook, extra_vars=extra_vars, tags=tags, dry_run=dry_run)
        rc = subprocess.run(cmd, check=False, cwd=ANSIBLE_DIR, env=playbook_env(log_name)).returncode  # noqa: S603
    finally:
        lock.release()
    if rc != 0:
        sys.stderr.write(
            f"무엇이: {playbook} 실행이 실패했습니다 (ansible 종료 코드 {rc}).\n"
            "왜: 위 출력의 마지막 실패 단계를 확인하세요.\n"
            "다음 할 일: 원인을 고친 뒤 같은 명령을 다시 실행하세요. 완료된 단계는 건너뜁니다.\n"
            f"로그: {LOG_DIR}/{log_name}\n"
        )
        return EXIT_STEP_FAILED
    return EXIT_OK
