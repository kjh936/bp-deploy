# ruff: noqa: E501  (Korean messages count as double width)
"""이미지 제작 메뉴 (design "이미지 제작 메뉴"). The exe is the control room, the build server is the production line.

Everything runs on the KVM build server over SSH: bp-image-build --check, packer (B10-B80 through bp-image-build and
bp-image-seal inside the build VM), tools/export-qcow2 and tools/export-ova (B90). Nothing is built on Windows and
no Ansible runs here; this module only sends instructions and reads the log.

The build runs under `systemd-run`, so closing the exe does not stop it. Progress is read from build.log on the
server, so a restarted exe shows the same state (status()).

State kept on the PC (non-secret) is <project folder>/imagebuild.json: build server id, uploaded materials, config.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shlex
import time
from pathlib import Path
from typing import Any

import yaml

from .addnode import parse_image_name
from .errors import ManagerError
from .jobs import Job, JobContext
from .project import ImageRef
from .sshconn import RunResult, SshConn
from .state import AppState

# TODO(환경 확인): where the bp-deploy tool tree and the build workspace live on the build server.
REPO_DIR = "/opt/bp-deploy"
BUILD_DIR = "/var/tmp/bp-image-build"
MIN_FREE_GB = 100  # [추정] design 이미지 제작 메뉴 step 1
STEPS = ["B10", "B20", "B30", "B40", "B50", "B60", "B70", "B80", "B90"]
SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
ROLES = ("iso", "core", "web", "users_auth", "list_api", "elasticsearch", "influxdb", "ffmpeg", "monit")
RPM_ROLES = ("core", "web", "users_auth", "list_api")
OPTIONAL = ("elasticsearch", "influxdb", "ffmpeg", "monit")
# TODO(BP 확인): the real RPM file names are not known; match on words in the file name.
RPM_HINTS = (("users_auth", ("users-auth", "users_auth", "usersauth")), ("list_api", ("list-api", "list_api", "listapi")), ("web", ("web",)), ("core", ("core",)))
STEP_LINE = re.compile(r"\b(B\d{2})\b.*?(단계 시작|단계 종료: *(\w+))")
MARK_STEP = re.compile(r"##BP-STEP (B\d{2})")
MARK_DONE = re.compile(r"##BP-DONE (\d+)")
TOOLS = ("virt-install", "virt-sysprep", "qemu-img", "xorriso", "packer")  # packer: the pipeline of packaging/packer


def _err(status: int, code: str, message: str, hint: str = "") -> ManagerError:
    return ManagerError(status, code, message, hint)


def sha256_local(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
    return h.hexdigest()


def guess_role(name: str) -> str | None:
    low = name.lower()
    if low.endswith(".iso"):
        return "iso"
    if low.endswith(".rpm"):
        for role, words in RPM_HINTS:
            if any(w in low for w in words):
                return role
        return None
    for opt in OPTIONAL:
        if opt in low:
            return opt
    return None


def version_from_rpm(name: str) -> str | None:
    """5.1.0 from servicepattern-core-5.1.0-1.x86_64.rpm. TODO(BP 확인): real naming."""
    m = re.search(r"-(\d+\.\d+\.\d+)(?:[-_.]|$)", name)
    return m.group(1) if m else None


def os_release_from_iso(name: str) -> str | None:
    """OracleLinux-R9-U6-x86_64-dvd.iso -> 9.6"""
    m = re.search(r"R(\d+)-U(\d+)", name)
    return f"{m.group(1)}.{m.group(2)}" if m else None


class ImageBuildService:
    def __init__(self, state: AppState) -> None:
        self.state = state

    # ---- local state file ---------------------------------------------------------------------------------------------
    def _file(self) -> Path:
        self.state.require_project()
        assert self.state.project_path is not None
        return self.state.project_path.parent / "imagebuild.json"

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._file().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, data: dict[str, Any]) -> None:
        tmp = self._file().with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._file())

    def _conn(self, data: dict[str, Any] | None = None) -> SshConn:
        data = data if data is not None else self.load()
        hv = data.get("hypervisor_id")
        if not hv:
            raise _err(409, "no_build_server", "빌드 서버를 아직 고르지 않았습니다.", "1단계에서 KVM 호스트를 고르고 [사전 점검]을 누르세요.")
        return self.state.ssh_connect(str(hv))

    @staticmethod
    def _sh(conn: SshConn, script: str, *args: str, timeout: float = 120.0) -> RunResult:
        """Run a fixed shell snippet; values only travel as positional arguments (quoted once by SshConn)."""
        return conn.run(["sh", "-c", script, "sh", *args], timeout=timeout)

    # ---- 1. build server ----------------------------------------------------------------------------------------------------
    def server_check(self, hypervisor_id: str) -> dict[str, Any]:
        data = self.load()
        data["hypervisor_id"] = hypervisor_id
        conn = self.state.ssh_connect(hypervisor_id)
        checks: list[dict[str, Any]] = []
        try:
            def add(name: str, ok: bool, detail: str) -> None:
                checks.append({"name": name, "ok": ok, "detail": detail})

            r = self._sh(conn, 'test -c /dev/kvm && virsh -c qemu:///system version >/dev/null 2>&1')
            add("kvm", r.rc == 0, "KVM을 쓸 수 있습니다." if r.rc == 0 else "/dev/kvm 또는 libvirt를 쓸 수 없습니다. 가상화 설정과 권한을 확인하세요.")
            for tool in TOOLS:
                r = self._sh(conn, 'command -v "$1"', tool)
                add(tool, r.rc == 0, r.out.strip() if r.rc == 0 else f"{tool}이(가) 설치되어 있지 않습니다.")
            r = self._sh(conn, 'mkdir -p "$1" 2>/dev/null; df -Pk "$1" | tail -1', BUILD_DIR)
            try:
                free_gb = int(r.out.split()[3]) // (1 << 20)
            except (IndexError, ValueError):
                free_gb = -1
            add("disk_free", free_gb >= MIN_FREE_GB, f"{BUILD_DIR}의 여유 공간 {free_gb}GB (필요 {MIN_FREE_GB}GB 이상)" if free_gb >= 0 else f"{BUILD_DIR}의 여유 공간을 알 수 없습니다.")
            r = self._sh(conn, 'curl -sI --max-time 5 -o /dev/null https://yum.oracle.com')
            add("repo", r.rc == 0, "인터넷 저장소(yum.oracle.com)에 닿습니다." if r.rc == 0 else "인터넷 저장소에 닿지 않습니다. 오프라인 저장소 모드로 만들고 RPM을 모두 올리세요.")
            r = self._sh(conn, 'test -x "$1/bin/bp-image-build" && test -d "$1/packaging/packer"', REPO_DIR)
            add("tools", r.rc == 0, f"{REPO_DIR}에 bp-deploy 도구가 있습니다." if r.rc == 0 else f"{REPO_DIR}에 bp-deploy 도구(bin/bp-image-build, packaging/packer)가 없습니다.")
        finally:
            conn.close()
        self.save(data)
        return {"checks": checks}

    # ---- 2. materials ----------------------------------------------------------------------------------------------------------
    def plan_materials(self, files: list[dict[str, str]] | None, paths: list[str] | None) -> list[dict[str, str]]:
        plan: list[dict[str, str]] = []
        for f in files or []:
            plan.append({"role": f.get("role", ""), "path": f.get("path", "")})
        for p in paths or []:
            role = guess_role(Path(p.replace("\\", "/")).name)
            if role is None:
                raise _err(422, "unknown_material", f"파일 종류를 알 수 없습니다: {Path(p.replace(chr(92), '/')).name}", "files에 role을 직접 지정하세요(iso, core, web, users_auth, list_api, elasticsearch, influxdb, ffmpeg, monit).")
            plan.append({"role": role, "path": p})
        if not plan:
            raise _err(400, "no_materials", "올릴 파일이 없습니다.", "OL9 ISO와 BP RPM 경로를 입력하세요.")
        for item in plan:
            name = Path(item["path"].replace("\\", "/")).name
            if item["role"] not in ROLES:
                raise _err(422, "bad_role", f"재료 종류가 올바르지 않습니다: {item['role']}", "iso, core, web, users_auth, list_api, elasticsearch, influxdb, ffmpeg, monit 중에서 고르세요.")
            if not SAFE.match(name):
                raise _err(422, "bad_material_name", f"파일 이름에 쓸 수 없는 문자가 있습니다: {name}", "영문, 숫자, . _ + - 만 쓰는 이름으로 바꾸세요.")
            if not Path(item["path"]).is_file():
                raise _err(422, "no_file", f"파일을 찾을 수 없습니다: {name}", "경로를 확인하세요.")
        return plan

    def upload_materials(self, files: list[dict[str, str]] | None, paths: list[str] | None) -> Job:
        plan = self.plan_materials(files, paths)
        data = self.load()
        conn_check = self._conn(data)
        conn_check.close()  # fail early (host key, login) before the job starts

        def run(ctx: JobContext) -> dict[str, Any]:
            conn = self._conn(data)
            try:
                self._sh(conn, 'mkdir -p "$1/materials"', BUILD_DIR)
                mats: dict[str, Any] = dict(self.load().get("materials") or {})
                for i, item in enumerate(plan):
                    local = Path(item["path"])
                    remote = f"{BUILD_DIR}/materials/{local.name}"
                    ctx.progress(100 * i // len(plan), f"{local.name}: 체크섬 계산")
                    sha = sha256_local(local)
                    r = self._sh(conn, 'sha256sum "$1" 2>/dev/null', remote)
                    if r.rc == 0 and r.out.split()[:1] == [sha]:
                        ctx.log(f"{local.name}: 빌드 서버에 같은 파일이 있어 건너뜁니다.")
                    else:
                        ctx.log(f"{local.name}: 올립니다.")
                        total = max(local.stat().st_size, 1)

                        def cb(sent: int, size: int, i: int = i, name: str = local.name, total: int = total) -> None:
                            if ctx.cancelled:
                                raise _err(409, "cancelled", "취소되었습니다.", "")
                            ctx.progress((100 * i + 100 * sent // max(size, total, 1)) // len(plan), f"{name}: 올리는 중")

                        conn.put_file(str(local), remote, cb)
                        r = self._sh(conn, 'sha256sum "$1"', remote)
                        if r.rc != 0 or r.out.split()[:1] != [sha]:
                            raise _err(502, "checksum_mismatch", f"{local.name}의 체크섬이 올린 뒤 달라졌습니다.", "네트워크와 디스크 상태를 확인하고 다시 올리세요.")
                    mats[item["role"]] = {"name": local.name, "sha256": sha, "remote": remote}
                    cur = self.load()
                    cur["materials"] = mats
                    self.save(cur)
                return {"uploaded": [p["role"] for p in plan]}
            finally:
                conn.close()

        return self.state.jobs.submit("imagebuild_upload", run)

    # ---- 3. config -> build.yaml ---------------------------------------------------------------------------------------------------
    def build_yaml(self, data: dict[str, Any]) -> dict[str, Any]:
        cfg = data.get("config") or {}
        mats = data.get("materials") or {}
        doc: dict[str, Any] = {"schema_version": 1, "bp_version": cfg.get("bp_version"), "build": cfg.get("build"), "repo_mode": cfg.get("repo_mode", "online")}
        iso = (mats.get("iso") or {}).get("name", "")
        if cfg.get("os_release") or os_release_from_iso(iso):
            doc["os_release"] = cfg.get("os_release") or os_release_from_iso(iso)
        doc["rpms"] = {role: mats[role]["remote"] for role in RPM_ROLES if role in mats}
        doc["packages"] = {k: bool((cfg.get("packages") or {}).get(k)) for k in OPTIONAL}
        doc["optional_rpms"] = {k: mats[k]["remote"] for k in OPTIONAL if k in mats}
        return doc

    def put_config(self, body: dict[str, Any]) -> dict[str, Any]:
        data = self.load()
        mats = data.get("materials") or {}
        version = body.get("bp_version") or version_from_rpm((mats.get("core") or {}).get("name", ""))
        if not version:
            raise _err(422, "no_bp_version", "BP 버전을 알 수 없습니다.", "BP 버전을 입력하거나 core RPM을 먼저 올리세요.")
        build = str(body.get("build") or "")
        if not re.match(r"^b?\d{1,3}$", build):
            raise _err(422, "bad_build", "빌드 번호가 올바르지 않습니다.", "예: b03")
        mode = body.get("repo_mode", "online")
        if mode not in ("online", "offline"):
            raise _err(422, "bad_repo_mode", "저장소 모드가 올바르지 않습니다.", "online 또는 offline 중에서 고르세요.")
        packages = {k: bool((body.get("packages") or {}).get(k)) for k in OPTIONAL}
        data["config"] = {"bp_version": version, "build": build, "repo_mode": mode, "packages": packages, "os_release": body.get("os_release")}
        text = yaml.safe_dump(self.build_yaml(data), sort_keys=False, allow_unicode=True)
        data["build_yaml"] = text
        self.save(data)
        return {"build_yaml": text}

    # ---- 4. check -----------------------------------------------------------------------------------------------------------------
    def check(self) -> dict[str, Any]:
        data = self.load()
        text = data.get("build_yaml")
        if not text:
            raise _err(409, "no_config", "빌드 설정이 없습니다.", "3단계에서 설정을 저장하세요.")
        conn = self._conn(data)
        try:
            conn.put_bytes(text.encode("utf-8"), f"{BUILD_DIR}/build.yaml")
            r = conn.run([f"{REPO_DIR}/bin/bp-image-build", "--check", "--json", f"{BUILD_DIR}/build.yaml"], timeout=120.0)
        finally:
            conn.close()
        try:
            res = json.loads(r.out)
            if not isinstance(res, dict) or "findings" not in res:
                raise ValueError
        except ValueError:
            res = None
        if res is None:
            first = (r.err.strip().splitlines() or r.out.strip().splitlines() or ["(출력 없음)"])[0][:200]
            raise _err(502, "check_failed", f"bp-image-build 점검 결과를 읽을 수 없습니다: {first}", f"{REPO_DIR}/bin/bp-image-build가 있는지, 파이썬이 동작하는지 확인하세요.")
        res.setdefault("schema_version", 1)
        res["ok"] = res.get("errors", 0) == 0 and r.rc == 0
        data["check_ok"] = bool(res["ok"])
        self.save(data)
        return res

    # ---- 5. build ---------------------------------------------------------------------------------------------------------------------
    def _unit_active(self, conn: SshConn, unit: str | None) -> bool:
        if not unit:
            return False
        return self._sh(conn, 'systemctl is-active --quiet "$1"', unit).rc == 0

    @staticmethod
    def _packer_init(cfg: dict[str, Any], packer_dir: str) -> list[str]:
        """`packer init` downloads plugins: never in an offline repo mode, and only when none are installed yet.

        `packer plugins installed` prints the installed plugin binaries (nothing when there are none).
        """
        if cfg.get("repo_mode") == "offline":
            return ["echo 'packer init 건너뜀: offline 저장소 모드에서는 Packer 플러그인을 내려받지 않습니다.'"]
        return [
            f'if [ -z "$(packer plugins installed 2>/dev/null)" ]; then packer init {packer_dir} || {{ echo "##BP-DONE 1"; echo 1 > build.rc; exit 1; }}; fi'
        ]

    def script(self, data: dict[str, Any], full: bool) -> str:
        cfg, mats = data["config"], data["materials"]
        q = shlex.quote
        os_rel = cfg.get("os_release") or os_release_from_iso(mats["iso"]["name"]) or "9.6"
        lines = [
            "#!/bin/bash", "set -u", f"cd {q(BUILD_DIR)}", "exec >> build.log 2>&1", "rm -f build.rc",
        ]  # fmt: skip
        if full:
            lines += [
                "echo '##BP-STEP B10 start'", "rm -rf work packer.rc",
                "test -f buildkey || ssh-keygen -q -t ed25519 -N '' -f buildkey",
                *self._packer_init(cfg, q(REPO_DIR + "/packaging/packer/")),
                "packer build"
                f" -var iso_url={q(mats['iso']['remote'])} -var iso_checksum={q('sha256:' + mats['iso']['sha256'])}"
                f" -var ssh_pubkey_file={q(BUILD_DIR + '/buildkey.pub')} -var ssh_private_key_file={q(BUILD_DIR + '/buildkey')}"
                f" -var build_yaml={q(BUILD_DIR + '/build.yaml')} -var output_dir={q(BUILD_DIR + '/work')}"
                f" {q(REPO_DIR + '/packaging/packer/')}",
                "prc=$?", "echo $prc > packer.rc",
                'if [ "$prc" -ne 0 ]; then echo "##BP-DONE $prc"; echo $prc > build.rc; exit $prc; fi',
            ]  # fmt: skip
        lines += [
            "echo '##BP-STEP B90 start'", "mkdir -p images",
            f"{q(REPO_DIR + '/tools/export-qcow2')} --src work/build.qcow2 --bp-version {q(cfg['bp_version'])}"
            f" --os-release {q(os_rel)} --build {q(str(cfg['build']))} --out-dir images"
            f" && {q(REPO_DIR + '/tools/export-ova')} --src work/build.qcow2 --bp-version {q(cfg['bp_version'])}"
            f" --os-release {q(os_rel)} --build {q(str(cfg['build']))} --out-dir images",
            "rc=$?", 'echo "##BP-DONE $rc"', "echo $rc > build.rc", "exit $rc",
        ]  # fmt: skip
        return "\n".join(lines) + "\n"

    def start(self, resume: bool) -> Job:
        data = self.load()
        if not data.get("config") or not data.get("materials", {}).get("iso"):
            raise _err(409, "no_config", "재료와 빌드 설정이 아직 없습니다.", "2~3단계를 먼저 마치세요.")
        res = self.check()  # [제작] needs a clean check, run again so a stale OK never counts
        if not res["ok"]:
            raise ManagerError(422, "check_failed", "빌드 점검에 오류가 있어 제작할 수 없습니다.", "4단계의 오류를 고친 뒤 다시 시도하세요.", {"findings": res["findings"]})
        data = self.load()
        conn = self._conn(data)
        try:
            if self._unit_active(conn, data.get("unit")):
                if resume:
                    return self.state.jobs.submit("imagebuild_run", lambda ctx: self._watch(ctx, data))  # attach to the running build
                raise _err(409, "build_running", "이미 이미지를 만드는 중입니다.", "진행 상태를 보거나, 끝난 뒤 다시 시작하세요.")
            full = True
            if resume:
                r = self._sh(conn, 'test "$(cat "$1/packer.rc" 2>/dev/null)" = 0 && test -f "$1/work/build.qcow2"', BUILD_DIR)
                full = r.rc != 0  # only the export (B90) can continue; Packer steps start over
            script = self.script(data, full)
            conn.put_bytes(script.encode("utf-8"), f"{BUILD_DIR}/run-build.sh")
            unit = f"bp-image-build-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
            r = conn.run(["systemd-run", f"--unit={unit}", "--collect", f"--working-directory={BUILD_DIR}", "/bin/bash", f"{BUILD_DIR}/run-build.sh"], timeout=60.0)
            if r.rc != 0:
                first = (r.err.strip().splitlines() or ["(출력 없음)"])[0][:200]
                raise _err(502, "systemd_run_failed", f"빌드를 시작하지 못했습니다: {first}", "root 권한(또는 systemd-run 허용)과 systemd 상태를 확인하세요.")
        finally:
            conn.close()
        data["unit"] = unit
        self.save(data)
        return self.state.jobs.submit("imagebuild_run", lambda ctx: self._watch(ctx, data))

    def _read_new(self, conn: SshConn, offset: int) -> tuple[list[str], int]:
        r = self._sh(conn, 'tail -c "+$1" "$2/build.log" 2>/dev/null', str(offset + 1), BUILD_DIR)
        text = r.out
        return text.splitlines(), offset + len(text.encode("utf-8"))

    def _watch(self, ctx: JobContext, data: dict[str, Any]) -> dict[str, Any]:
        """Follow build.log until build.rc appears or the unit disappears. Stopping the exe does not stop the build."""
        offset = 0
        unit = data.get("unit")
        while not ctx.cancelled:
            conn = self._conn(data)
            try:
                lines, offset = self._read_new(conn, offset)
                for line in lines:
                    ctx.log(line)
                snap = self._snapshot(conn, unit)
            finally:
                conn.close()
            done = sum(1 for v in snap["steps"].values() if v == "done")
            ctx.progress(100 * done // len(STEPS), snap["current_step"] or "")
            if snap["rc"] is not None:
                if snap["rc"] == 0:
                    return {"exit_code": 0}
                raise ManagerError(502, "build_failed", f"이미지 제작이 {snap['failed_step'] or '알 수 없는 단계'}에서 실패했습니다(종료 코드 {snap['rc']}).", "로그를 확인하고 원인을 고친 뒤 [이어서 하기]를 누르세요.", {"exit_code": snap["rc"]})
            if snap["interrupted"]:
                raise ManagerError(502, "build_interrupted", "빌드 서버에서 제작이 중단되었습니다(종료 기록 없음).", "빌드 서버의 systemd 상태와 디스크를 확인하고 [이어서 하기]를 누르세요.")
            time.sleep(self.state.imagebuild_poll_interval)
        return {"exit_code": None}

    def _snapshot(self, conn: SshConn, unit: str | None) -> dict[str, Any]:
        r = self._sh(conn, 'tail -c 2000000 "$1/build.log" 2>/dev/null', BUILD_DIR)
        steps = dict.fromkeys(STEPS, "pending")
        current: str | None = None
        for line in r.out.splitlines():
            if m := MARK_STEP.search(line):
                steps[m[1]] = "running"
                current = m[1]
            elif m := STEP_LINE.search(line):
                step = m[1]
                if step not in steps:
                    continue
                if m[2] == "단계 시작":
                    steps[step] = "running"
                    current = step
                else:
                    steps[step] = "failed" if m[3] == "failed" else "done"
        rc_text = self._sh(conn, 'cat "$1/build.rc" 2>/dev/null', BUILD_DIR).out.strip()
        rc = int(rc_text) if rc_text.isdigit() else None
        failed = next((s for s in STEPS if steps[s] == "failed"), None)
        if rc == 0:
            steps = dict.fromkeys(STEPS, "done")
        elif rc is not None:
            failed = failed or current
            if failed:
                steps[failed] = "failed"
        else:
            # a running step before the newest one has finished
            order = [s for s in STEPS if steps[s] != "pending"]
            for s in order[:-1]:
                if steps[s] == "running":
                    steps[s] = "done"
        active = self._unit_active(conn, unit)
        interrupted = rc is None and bool(unit) and not active
        return {"steps": steps, "current_step": current, "rc": rc, "failed_step": failed, "running": active, "interrupted": interrupted}

    def status(self) -> dict[str, Any]:
        data = self.load()
        job = next((j for j in reversed(self.state.jobs.list()) if j.kind == "imagebuild_run"), None)
        out: dict[str, Any] = {
            "job_id": job.id if job else None, "steps": dict.fromkeys(STEPS, "pending"), "current_step": None,
            "state": "not_started", "exit_code": None, "log_tail": [],
        }  # fmt: skip
        if not data.get("unit"):
            return out
        conn = self._conn(data)
        try:
            snap = self._snapshot(conn, data["unit"])
            tail = self._sh(conn, 'tail -n 30 "$1/build.log" 2>/dev/null', BUILD_DIR).out.splitlines()
        finally:
            conn.close()
        out.update(steps=snap["steps"], current_step=snap["current_step"], exit_code=snap["rc"], log_tail=tail)
        out["state"] = (
            "done" if snap["rc"] == 0 else "failed" if snap["rc"] is not None else "interrupted" if snap["interrupted"] else "running"
        )
        return out

    # ---- 6. release check ------------------------------------------------------------------------------------------------------------------
    def latest_outputs(self, conn: SshConn) -> list[dict[str, Any]]:
        r = self._sh(
            conn,
            'cd "$1/images" 2>/dev/null || exit 0; for f in *.qcow2 *.ova; do [ -f "$f" ] || continue; '
            'echo "$f $(stat -c %s "$f") $(cut -d" " -f1 "$f.sha256" 2>/dev/null)"; done',
            BUILD_DIR,
        )  # fmt: skip
        out = []
        for line in r.out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and SAFE.match(parts[0]):
                out.append({
                    "name": parts[0], "format": "ova" if parts[0].endswith(".ova") else "qcow2",
                    "sha256": parts[2] if len(parts) > 2 else "", "size_bytes": int(parts[1]),
                })  # fmt: skip
        return sorted(out, key=lambda o: o["name"])

    def outputs(self) -> list[dict[str, Any]]:
        conn = self._conn()
        try:
            return self.latest_outputs(conn)
        finally:
            conn.close()

    def release_check(self) -> dict[str, Any]:
        """The automatic items of "이미지 출고 전 검사": seal state (T-13, image side), services, checksum."""
        conn = self._conn()
        checks: list[dict[str, Any]] = []
        try:
            outs = self.latest_outputs(conn)
            qcows = [o for o in outs if o["format"] == "qcow2"]
            if not qcows:
                raise _err(409, "no_output", "검사할 결과물이 없습니다.", "이미지 제작을 먼저 끝내세요.")
            img = f"{BUILD_DIR}/images/{qcows[-1]['name']}"
            r = self._sh(conn, 'virt-cat -a "$1" /etc/machine-id 2>/dev/null', img, timeout=300.0)
            r2 = self._sh(conn, 'virt-ls -a "$1" /etc/ssh 2>/dev/null', img, timeout=300.0)
            keys = [x for x in r2.out.splitlines() if re.match(r"ssh_host_.*_key", x)]
            sealed = r2.rc == 0 and not r.out.strip() and not keys
            checks.append({"name": "T-13", "ok": sealed, "detail": "machine-id가 비어 있고 SSH 호스트 키가 없습니다. (두 번 띄워 server_id를 비교하는 항목은 사람이 확인합니다.)" if sealed else "봉인이 풀려 있습니다(machine-id 또는 SSH 호스트 키가 남음)."})
            enabled = self._sh(conn, 'virt-ls -a "$1" /etc/systemd/system/multi-user.target.wants 2>/dev/null', img, timeout=300.0)
            units = [u.strip() for u in enabled.out.splitlines()]
            banned = sorted(set(units) & _bp_services())
            ok = enabled.rc == 0 and "bp-firstboot.service" in units and not banned
            checks.append({"name": "services", "ok": ok, "detail": "BP·DB 서비스는 꺼져 있고 bp-firstboot만 켜져 있습니다." if ok else f"켜진 서비스를 확인하세요: {', '.join(banned) or 'bp-firstboot.service 없음'}"})
            bad: list[str] = []
            for o in outs:
                r = self._sh(conn, 'cd "$1/images" && sha256sum -c "$2.sha256" >/dev/null 2>&1', BUILD_DIR, o["name"], timeout=900.0)
                if r.rc != 0:
                    bad.append(o["name"])
            checks.append({"name": "checksum", "ok": not bad, "detail": "모든 결과물이 .sha256과 일치합니다." if not bad else f"체크섬이 다릅니다: {', '.join(bad)}"})
        finally:
            conn.close()
        return {"checks": checks}

    # ---- 7. outputs -----------------------------------------------------------------------------------------------------------------------------
    def download(self, name: str, folder: str) -> Job:
        if not SAFE.match(name):
            raise _err(400, "bad_name", "결과물 이름이 올바르지 않습니다.", "")
        if not (folder.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", folder)):
            raise _err(400, "bad_folder", "저장 폴더가 올바르지 않습니다.", "전체 경로를 입력하세요.")
        out = next((o for o in self.outputs() if o["name"] == name), None)
        if out is None:
            raise _err(404, "output_not_found", "그런 결과물이 없습니다.", "결과물 목록을 새로 고치세요.")
        data = self.load()

        def run(ctx: JobContext) -> dict[str, Any]:
            target = Path(folder) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            conn = self._conn(data)
            try:
                total = max(int(out["size_bytes"]), 1)
                ctx.log(f"{name}을(를) {folder}로 내려받습니다.")
                conn.get_file(f"{BUILD_DIR}/images/{name}", str(target), lambda sent, size: ctx.progress(95 * sent // max(size, total), name))
            finally:
                conn.close()
            ctx.progress(97, "체크섬 확인")
            if out["sha256"] and sha256_local(target) != out["sha256"]:
                target.unlink(missing_ok=True)
                raise _err(502, "checksum_mismatch", f"{name}의 체크섬이 서버 값과 다릅니다. 받은 파일을 지웠습니다.", "다시 내려받으세요.")
            cur = self.load()
            cur.setdefault("downloads", {})[name] = str(target)
            self.save(cur)
            return {"path": str(target)}

        return self.state.jobs.submit("image_upload", run, exclusive=False)

    def register(self, name: str) -> dict[str, Any]:
        if not SAFE.match(name):
            raise _err(400, "bad_name", "결과물 이름이 올바르지 않습니다.", "")
        data = self.load()
        local = (data.get("downloads") or {}).get(name)
        if not local or not Path(local).is_file():
            raise _err(409, "not_downloaded", "아직 PC로 내려받지 않은 결과물입니다.", "[PC로 내려받기]를 먼저 끝내세요.")
        info = parse_image_name(local)
        out = next((o for o in self.outputs() if o["name"] == name), None)
        sha = (out or {}).get("sha256") or sha256_local(Path(local))
        image = {
            "id": f"img-{sha[:8]}", "path": local, "format": "ova" if name.endswith(".ova") else "qcow2",
            "image_name": info["image_name"], "bp_version": info["bp_version"], "build": info["build"],
            "sha256": sha, "size_bytes": Path(local).stat().st_size, "verified": True, "uploads": [],
        }  # fmt: skip
        project = self.state.require_project()
        with self.state.lock:
            project.image = ImageRef(id=image["id"], path=local)
            self.state.save_project()
        return image


def _bp_services() -> set[str]:
    """Services that must not be enabled in a shipped image. From catalog/roles.yaml plus bp-firstboot's neighbors."""
    from . import catalogs

    names: set[str] = set()
    for role in (catalogs.load("roles").get("roles") or {}).values():
        for svc in role.get("services") or []:
            names.add(f"{svc}.service")
    return names - {"chronyd.service", "iptables.service"}  # base services stay on

