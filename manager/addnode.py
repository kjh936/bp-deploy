# ruff: noqa: E501  (Korean messages count as double width)
"""증설 (design "운영 중 서버 추가", "이미지 버전 관리와 증설"). Instruct and monitor only.

check()  reads the controller's /etc/bp-deploy/cluster-release.json over SSH and judges the chosen image:
         V-32 (BP version differs = ERROR, build number only = WARN), V-27 (paired role = ERROR), V-31 (placement WARN),
         plus the normal validator on the answer file with the new servers added.
start()  checks again, adds the new servers to the project, makes their VMs, waits for first-boot, then runs
         `bp-cluster-join --add-node <name>` on the controller for each and shows the log.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from . import catalogs, validation
from .deploy import DeployService
from .errors import ManagerError
from .jobs import ACTIVE, Job, JobContext
from .joinguard import guard_slot
from .ledger import is_open_add_node
from .project import Project, Server
from .state import AppState
from .vmssh import failure

RELEASE_PATH = "/etc/bp-deploy/cluster-release.json"
# Files for `bp-cluster-join --add-node ... --answer F --placement F` (bpdeploy/cli.py). The controller's own answer.yaml
# stays as it is; the grown answer file (no secrets) and the host -> physical host map go to separate files.
CURRENT_ANSWER_PATH = "/etc/bp-deploy/answer.yaml"  # the controller's own answer file: the grown file is made from it (D-78)
ANSWER_PATH = "/etc/bp-deploy/answer.add-node.yaml"
PLACEMENT_PATH = "/etc/bp-deploy/placement.add-node.yaml"
IMAGE_NAME_RE = re.compile(r"^bp-(?P<bp>.+)-ol(?P<os>\d+(?:\.\d+)*)-b(?P<build>\d+)\.(?:qcow2|ova)$")
LIVE = ("creating", "created", "delete_failed")
EXIT_OPERATOR = 7  # exit-codes.md: operator action needed (H&C), not an error


def parse_image_name(path: str) -> dict[str, str]:
    """bp-<BP version>-ol<OS>-b<build>.<ext> -> {"bp_version", "os_release", "build", "image_name"}."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    m = IMAGE_NAME_RE.match(name)
    if not m:
        raise ManagerError(
            422, "bad_image_name", "이미지 파일 이름에서 BP 버전과 빌드 번호를 읽을 수 없습니다.",
            "bp-<BP버전>-ol<OS>-b<빌드>.qcow2(또는 .ova) 형식의 이름을 쓰세요.",
        )  # fmt: skip
    return {
        "bp_version": m["bp"], "os_release": m["os"], "build": m["build"],
        "image_name": name.rsplit(".", 1)[0],
    }  # fmt: skip


def _cluster_names(cluster: Any) -> set[str]:
    """Every slot name that appears anywhere in the topology's cluster section (D-75: any role except the catalog's
    host_assignable_roles blocks an add-node; a template slot listed in the cluster section holds such a role)."""
    if isinstance(cluster, str):
        return {cluster}
    if isinstance(cluster, dict):
        return set().union(*(_cluster_names(v) for v in cluster.values())) if cluster else set()
    if isinstance(cluster, list):
        return set().union(*(_cluster_names(v) for v in cluster)) if cluster else set()
    return set()


class AddNodeService:
    def __init__(self, state: AppState) -> None:
        self.state = state
        self.deploy = DeployService(state)

    # ---- inputs ---------------------------------------------------------------------------------------------------
    def image_info(self, image_id: str | None, image_path: str | None) -> tuple[Path, dict[str, str]]:
        project = self.state.require_project()
        if image_path:
            path = Path(image_path)
        elif project.image and project.image.path and image_id in (None, "", "current", project.image.id):
            path = Path(project.image.path)
        else:
            raise ManagerError(404, "image_not_found", "증설에 쓸 이미지를 찾을 수 없습니다.", "3단계에서 이미지를 고르거나 이미지 경로를 지정하세요.")
        if not path.is_file():
            raise ManagerError(422, "no_image", "골든 이미지 파일을 찾을 수 없습니다.", "이미지 경로를 확인하세요.")
        return path, parse_image_name(str(path))

    def new_servers(self, project: Project, raw: list[Server]) -> list[Server]:
        """Fill template, size and checks for the servers to add. Returns copies; nothing is saved."""
        topo = validation.topology_def(project)
        slots = topo.get("slots") or {}
        sizes = catalogs.topologies().get("sizes") or {}
        resume = {s.slot: s for s in project.servers if s.slot in self.resumable_slots(project)}
        taken = {s.slot for s in project.servers} - set(resume)
        names = {s.hostname for s in project.servers if s.slot not in resume}
        if not raw:
            raise ManagerError(400, "no_servers", "추가할 서버가 없습니다.", "서버를 한 대 이상 입력하세요.")
        out: list[Server] = []
        for s in raw:
            s = s.model_copy(deep=True)
            old = resume.get(s.slot)
            if old is not None:
                # a new server whose add-node stopped half way: asking again for the same server continues it
                if (s.hostname, s.ip) != (old.hostname, old.ip):
                    raise ManagerError(
                        422, "bad_new_server", f"{s.slot}는 증설이 끝나지 않은 서버입니다. 호스트명과 IP를 바꿀 수 없습니다.",
                        f"같은 값({old.hostname}, {old.ip})으로 다시 시작하거나, [실패한 VM만 다시 만들기]로 지운 뒤 새로 입력하세요.",
                    )  # fmt: skip
                names.add(old.hostname)
                out.append(old.model_copy(deep=True))
                continue
            template = s.template or (re.sub(r"\d+$", "", s.slot) + "1")
            if template not in slots:
                raise ManagerError(
                    422, "unknown_template", f"{s.slot}가 따라 할 슬롯({template})을 토폴로지에서 찾을 수 없습니다.",
                    "template에 같은 역할의 기존 슬롯(예: rtp1)을 지정하세요.",
                )  # fmt: skip
            if s.slot in taken or s.hostname in names or not s.hostname or not s.ip:
                raise ManagerError(
                    422, "bad_new_server", f"{s.slot}의 슬롯 이름, 호스트명 또는 IP가 비었거나 이미 쓰고 있습니다.",
                    "새 서버마다 겹치지 않는 슬롯 이름(예: rtp3), 호스트명, IP를 입력하세요. 증설 도중 실패한 서버를 이어서 하려면 같은 값으로 다시 시작하세요.",
                )  # fmt: skip
            size = sizes.get((slots[template] or {}).get("size", "")) or {}
            s.vcpu = s.vcpu or int(size.get("vcpu", 0))
            s.memory_gb = s.memory_gb or int(size.get("memory_gb", 0))
            s.data_disk_gb = s.data_disk_gb or int((size.get("disk_gb") or {}).get("data", 0))
            s.template = template
            taken.add(s.slot)
            names.add(s.hostname)
            out.append(s)
        return out

    def resumable_slots(self, project: Project) -> set[str]:
        """Add-node servers (template set) that are in the project but not part of the cluster yet: no resource at all
        or only open ones (ledger added_by add_node, not add_node_done). Asking for them again continues the add-node."""
        data = self.deploy.ledger().read()
        if data is None:
            return set()
        live = [r for r in data["resources"] if r.get("state") in LIVE]
        return {
            s.slot for s in project.servers
            if s.template and all(is_open_add_node(r) for r in live if r.get("slot") == s.slot)
        }

    def read_release(self) -> dict[str, Any] | None:
        """cluster-release.json from the controller (state.md section 4). None when it is missing or unreadable."""
        srv = self.deploy.controller()
        key = self.deploy._need_key()  # noqa: SLF001
        conn = self.state.vm_connect(srv.ip, key)
        try:
            r = conn.run(["cat", RELEASE_PATH], timeout=30.0)
        finally:
            conn.close()
        if r.rc != 0:
            return None
        try:
            data = json.loads(r.out)
        except ValueError:
            return None
        return data if isinstance(data, dict) and data.get("bp_version") else None

    def read_current_answer(self) -> dict[str, Any]:
        """The controller's /etc/bp-deploy/answer.yaml (D-78). 502 when it cannot be read: a rebuilt answer would differ
        from it (wizard options, search_domain) and the controller's diff check (V-27) would always fail."""
        import yaml

        srv = self.deploy.controller()
        conn = self.state.vm_connect(srv.ip, self.deploy._need_key())  # noqa: SLF001
        try:
            r = conn.run(["cat", CURRENT_ANSWER_PATH], timeout=30.0)
        finally:
            conn.close()
        try:
            data = yaml.safe_load(r.out) if r.rc == 0 else None
        except yaml.YAMLError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("hosts") or data.get("clusters"), list):
            raise ManagerError(
                502, "no_controller_answer", f"컨트롤러({srv.hostname})의 {CURRENT_ANSWER_PATH}를 읽을 수 없습니다.",
                "컨트롤러에 접속되는지, 배포한 클러스터의 컨트롤러가 맞는지 확인하세요.",
            )  # fmt: skip
        return data

    def grown_answer(self, current: dict[str, Any], project: Project, news: list[Server]) -> dict[str, Any]:
        """The controller's answer.yaml with only the new hosts[] entries appended (or replaced, when a stopped add-node
        already put them there). Nothing else is taken from the manager's own build_answer."""
        import copy

        from bpdeploy.model import find_node_cluster

        names = {s.hostname for s in news}
        fresh = [h for h in validation.build_answer(project)["hosts"] if h["name"] in names]
        out = copy.deepcopy(current)
        holder: dict[str, Any] = out
        if isinstance(out.get("clusters"), list):  # schema v2: the new servers join the controller's cluster
            home = find_node_cluster(out, self.deploy.controller().hostname)
            holder = next((c for c in out["clusters"] if isinstance(c, dict) and c.get("name") == home), out["clusters"][0])
        holder["hosts"] = [h for h in holder.get("hosts") or [] if not (isinstance(h, dict) and h.get("name") in names)] + fresh
        return out

    # ---- check ----------------------------------------------------------------------------------------------------------
    def check(self, image_id: str | None, image_path: str | None, raw_servers: list[Server]) -> dict[str, Any]:
        project = self.state.require_project()
        _path, image = self.image_info(image_id, image_path)
        news = self.new_servers(project, raw_servers)
        release = self.read_release()
        try:
            current: dict[str, Any] | None = self.read_current_answer()
        except ManagerError:
            current = None
        findings = self.findings(project, news, image, release, current)
        merged = validation.merge({"schema_version": 1}, findings)
        merged["release"] = release
        merged["image"] = image
        merged["servers"] = [s.model_dump(mode="json") for s in news]
        merged["can_add"] = bool(merged["ok"] and self.state.passphrase is not None)
        return merged

    def findings(
        self, project: Project, news: list[Server], image: dict[str, str], release: dict[str, Any] | None,
        current: dict[str, Any] | None = None,
    ) -> list[validation.Finding]:
        out: list[validation.Finding] = []
        # V-32: image vs the running cluster
        if release is None:
            out.append(validation.finding(
                "V-32", "ERROR", "cluster-release.json",
                "컨트롤러에서 클러스터 릴리스 기록(cluster-release.json)을 읽을 수 없습니다.",
                "컨트롤러에서 'bp-deploy record-release'로 현재 BP 버전을 기록한 뒤 다시 검사하세요.",
            ))  # fmt: skip
        elif str(release.get("bp_version")) != image["bp_version"]:
            out.append(validation.finding(
                "V-32", "ERROR", "image.bp_version",
                f"이미지의 BP 버전({image['bp_version']})이 운영 중인 클러스터({release.get('bp_version')})와 다릅니다.",
                "클러스터와 같은 BP 버전의 이미지로 증설하세요. 버전을 올리려면 가이드의 업그레이드 절차를 먼저 마치세요.",
            ))  # fmt: skip
        elif _build_number(release.get("image_build")) != _build_number(image["build"]):
            out.append(validation.finding(
                "V-32", "WARN", "image.build",
                f"이미지 빌드 번호({image['build']})가 클러스터({release.get('image_build') or '알 수 없음'})와 다릅니다.",
                "OS 패치 수준이 다를 수 있습니다. 의도한 이미지인지 확인하세요.",
            ))  # fmt: skip
        # V-27 (D-75): only the catalog's host_assignable_roles may be added. A template slot named anywhere in the
        # topology's cluster section holds a cluster role (DB, Mongo, Redis, Config Server, Web, Users Auth, ...).
        cluster = validation.topology_def(project).get("cluster") or {}
        in_cluster = _cluster_names(cluster)
        blocked: set[str] = set()
        for s in news:
            if s.template in in_cluster:
                blocked.add(s.hostname)
                out.append(validation.finding(
                    "V-27", "ERROR", f"servers[{s.slot}]",
                    f"{s.hostname or s.slot}가 클러스터 역할(DB, Mongo, Redis, Config Server, Web 등)이 있는 슬롯({s.template})을 따라 하므로 증설할 수 없습니다.",
                    "RTP처럼 짝이 없는 서버만 증설합니다. DB·Mongo·Redis·Config Server·Web·VRRP는 대상이 아닙니다.",
                ))  # fmt: skip
        # the normal validator and the manager-only checks on the answer file with the new hosts
        grown = project.model_copy(deep=True)
        new_slots = {s.slot for s in news}
        grown.servers = [s for s in grown.servers if s.slot not in new_slots] + news
        for s in news:
            if not s.hypervisor_id or not any(h.id == s.hypervisor_id for h in grown.hypervisors):
                out.append(validation.finding("ENV-PLACE", "ERROR", f"servers[{s.slot}]", f"{s.slot}의 하이퍼바이저가 지정되지 않았습니다.", "새 서버를 놓을 하이퍼바이저를 고르세요."))
        if current is None:
            out.append(validation.finding(
                "ENV-ANSWER", "ERROR", "answer.yaml",
                "컨트롤러의 /etc/bp-deploy/answer.yaml을 읽을 수 없어 증설용 응답 파일을 만들 수 없습니다.",
                "컨트롤러에 접속되는지, 암호문구가 맞는지 확인한 뒤 다시 검사하세요.",
            ))  # fmt: skip
        else:
            grown_answer = self.grown_answer(current, grown, news)
            result = validation.run_validator(grown_answer)
            mine = {f["id"] for f in out if f["id"] in ("V-27", "V-32")}  # bpdeploy may report these too: keep one
            out += [f for f in result.get("findings", []) if f["id"] not in mine]
            resumed = [s.hostname for s in news if s.slot in self.resumable_slots(project)]
            out += self._bpdeploy_add_node(grown_answer, news, blocked, current, resumed, self.deploy.controller().hostname)
        out += validation.manager_findings(grown)
        return out

    @staticmethod
    def _bpdeploy_add_node(
        answer: dict[str, Any], news: list[Server], blocked: set[str], current: dict[str, Any] | None = None,
        pending: list[str] | None = None, controller: str | None = None,
    ) -> list[validation.Finding]:
        """bpdeploy.validate.validate_add_node (the same V-27 rule the VM and the playbook use) on the grown answer."""
        try:
            from bpdeploy.validate import validate_add_node
        except ImportError:
            return []
        out: list[validation.Finding] = []
        targets = [s.hostname for s in news if s.hostname not in blocked]
        for f in validate_add_node(answer, targets, current=current, controller=controller, pending=pending or ()):
            if getattr(f, "id", "") != "V-27":
                continue
            out.append(validation.finding("V-27", "ERROR", str(getattr(f, "path", "")), str(f.message), str(getattr(f, "hint", ""))))
        return out

    # ---- run -------------------------------------------------------------------------------------------------------------------
    def start(self, image_id: str | None, image_path: str | None, raw_servers: list[Server]) -> Job:
        result = self.check(image_id, image_path, raw_servers)
        if not result["ok"]:
            raise ManagerError(
                422, "cannot_add_node", "검증 오류가 있어 증설할 수 없습니다.", "오류를 고친 뒤 다시 시도하세요.", {"findings": result["findings"]}
            )  # fmt: skip
        if self.state.passphrase is None:
            raise ManagerError(409, "no_passphrase", "사이트 암호문구가 없어 컨트롤러에 접속할 수 없습니다.", "7단계에서 암호문구를 다시 입력하세요.")
        ledger = self.deploy.ledger()
        if ledger.read() is None:
            raise ManagerError(409, "no_deploy", "배포 기록이 없습니다.", "이 프로젝트로 배포한 클러스터에서만 증설할 수 있습니다.")
        project = self.state.require_project()
        news = self.new_servers(project, raw_servers)
        before = list(project.servers)
        new_slots = {s.slot for s in news}
        for slot in sorted(new_slots & self.resumable_slots(project)):
            guard_slot(self.state, slot, deleting=False)  # D-79: a server that already joined is not continued
        live = [r for r in ledger.live_resources() if r.get("slot") in new_slots]
        # N7: a slot counts as made only if every planned resource (VM, disks, seed ISO) is created; an abandoned one
        # (D-80) is never continued, its resources are cleaned first
        by_slot: dict[str, list[dict[str, Any]]] = {}
        for r in live:
            by_slot.setdefault(str(r["slot"]), []).append(r)
        made = {
            sl for sl, rs in by_slot.items()
            if any(r.get("kind") == "vm" for r in rs)
            and all(r.get("state") == "created" and not r.get("add_node_abandoned") for r in rs)
        }
        partial = sorted(set(by_slot) - made)
        if partial:
            raise ManagerError(
                409, "partial_resources", f"{', '.join(partial)}에 만들다 만 자원이 남아 있어 이어서 할 수 없습니다.",
                "10단계에서 [실패한 VM만 다시 만들기]로 지우고(증설 중 실패한 새 서버만 허용) 증설을 다시 시작하세요.",
            )  # fmt: skip
        with self.state.lock:
            project.servers = [s for s in before if s.slot not in new_slots] + news  # status, retry and cleanup see them
            try:
                self.deploy.check_ready()
            except ManagerError:
                project.servers = before
                raise
            self.state.save_project()
        slots = new_slots
        to_make = slots - made  # a VM that already exists (an earlier try) is not made again
        names = [s.hostname for s in news]

        def run(ctx: JobContext) -> dict[str, Any]:
            ctx.log(f"증설 대상: {', '.join(names)}")
            if made:
                ctx.log(f"이미 만들어 둔 VM은 건너뜁니다: {', '.join(sorted(made))}")
            if to_make:  # VM creation is the same code as a normal deploy; its ledger entries say added_by add_node
                self.deploy._run_deploy(ctx, to_make, "add_node")  # noqa: SLF001
            self._wait_firstboot(ctx, slots)
            self._send_inputs(ctx, slots)
            argv = ["bp-cluster-join"]
            for name in names:
                argv += ["--add-node", name]
            argv += ["--answer", ANSWER_PATH, "--placement", PLACEMENT_PATH]
            rc = self.deploy._controller_run(ctx, argv)  # noqa: SLF001
            if rc not in (0, EXIT_OPERATOR):
                raise failure(rc)
            ledger.mark_add_node_done(slots)  # from now on these VMs belong to the cluster: no slot cleanup (D-73)
            if rc == EXIT_OPERATOR:
                ctx.log("새 서버의 H&C 등록 체크리스트를 확인하고 Service Provider에서 등록하세요.")
            return {"added": names}

        return self.state.jobs.submit("add_node", run)

    # ---- abandon (D-80) --------------------------------------------------------------------------------------------
    def abandon(self, slot: str) -> dict[str, Any]:
        """Give up an unfinished add-node of one new server: `bp-cluster-join --abandon-add-node NAME` on the controller
        (it takes the host out of answer.yaml, inventory, group_vars, host_vars and the pending list), then the slot leaves
        project.servers. Its ledger resources stay, deletable through the normal confirm flow. Nothing is deleted here."""
        project = self.state.require_project()
        srv = next((s for s in project.servers if s.slot == slot), None)
        if srv is None or slot not in self.resumable_slots(project):
            raise ManagerError(
                404, "not_abandonable", f"{slot}는 증설이 끝나지 않은 새 서버가 아닙니다.",
                "증설 도중 멈춘 새 서버만 포기할 수 있습니다. 이미 클러스터에 들어간 서버는 포기할 수 없습니다.",
            )  # fmt: skip
        if any(j.kind in ("deploy", "vm_retry", "cluster_join", "hc_confirm", "cleanup", "add_node") and j.state in ACTIVE for j in self.state.jobs.list()):
            raise ManagerError(409, "job_running", "배포나 증설 작업이 진행 중입니다.", "작업이 끝난 뒤 다시 시도하세요.")
        guard_slot(self.state, slot, deleting=False)  # already joined: 409 already_joined
        ctl = self.deploy.controller()
        conn = self.state.vm_connect(ctl.ip, self.deploy._need_key())  # noqa: SLF001
        try:
            r = conn.run(["bp-cluster-join", "--abandon-add-node", srv.hostname], timeout=120.0)
        finally:
            conn.close()
        if r.rc != 0:
            raise ManagerError(
                409 if r.rc == 2 else 502, "abandon_refused", f"컨트롤러가 {srv.hostname}의 증설 포기를 받아들이지 않았습니다(종료 코드 {r.rc}).",
                "이미 클러스터에 들어갔거나 증설 대상 목록(pending)에 없는 서버일 수 있습니다. 컨트롤러의 출력을 확인하세요.",
                {"exit_code": r.rc, "output": (r.out or r.err or "")[-2000:]},
            )  # fmt: skip
        with self.state.lock:
            project.servers = [x for x in project.servers if x.slot != slot]
            self.state.save_project()
        self.deploy.ledger().mark_abandoned({slot})
        self.state.deploy_runtime.pop(slot, None)
        self.state.status_cache.pop(slot, None)
        return {"abandoned": slot, "hostname": srv.hostname}

    def _send_inputs(self, ctx: JobContext, slots: set[str]) -> None:
        """Put the grown answer file and the placement map on the controller (the file holds no secret)."""
        import yaml

        project = self.state.require_project()
        new_slots = slots
        news = [x for x in project.servers if x.slot in new_slots]
        answer = self.grown_answer(self.read_current_answer(), project, news)
        where: dict[str, str] = {}
        for s in project.servers:
            key = validation.physical_host(project, s)
            if key:
                where[s.hostname] = "/".join(key)
        srv = self.deploy.controller()
        conn = self.state.vm_connect(srv.ip, self.deploy._need_key())  # noqa: SLF001
        try:
            conn.put_bytes(yaml.safe_dump(answer, sort_keys=False, allow_unicode=True).encode("utf-8"), ANSWER_PATH)
            conn.put_bytes(yaml.safe_dump(where, sort_keys=False).encode("utf-8"), PLACEMENT_PATH)
        finally:
            conn.close()
        ctx.log(f"새 서버가 들어간 응답 파일을 컨트롤러({srv.hostname})에 올렸습니다.")

    def _wait_firstboot(self, ctx: JobContext, slots: set[str]) -> None:
        deadline = time.monotonic() + self.state.addnode_wait_timeout
        last = ""
        while not ctx.cancelled:
            status = self.deploy.status(fresh=True)
            mine = [v for v in status["vms"] if v["slot"] in slots]
            failed = [v for v in mine if v["stage"] == "failed"]
            if failed:
                v = failed[0]
                err = v.get("error") or {}
                raise ManagerError(
                    502, "firstboot_failed", f"{v['hostname']}의 first-boot가 실패했습니다: {err.get('message', '')}",
                    "10단계에서 새 서버의 [재시도] 또는 [실패한 VM만 다시 만들기]를 쓴 뒤, 증설 화면에서 같은 서버로 증설을 다시 시작하세요(이미 만든 VM은 건너뜁니다).",
                )  # fmt: skip
            line = ", ".join(f"{v['hostname']}={v['stage']}" for v in mine)
            if line != last:
                ctx.log(f"first-boot 대기: {line}")
                last = line
            if mine and all(v["stage"] == "done" for v in mine):
                return
            if time.monotonic() > deadline:
                raise ManagerError(504, "firstboot_timeout", "새 서버의 first-boot가 시간 안에 끝나지 않았습니다.", "VM 콘솔을 확인하고 10단계에서 상태를 보세요.")
            time.sleep(self.state.join_poll_interval)


def _build_number(text: Any) -> int | None:
    m = re.search(r"\d+", str(text or ""))
    return int(m.group()) if m else None
