# ruff: noqa: E501  (Korean messages count as double width)
"""Deploy (screen 10), cluster-join (11) and H&C confirm (12). Instructions and monitoring only:
all server settings are made by Ansible inside the VMs.

Order of a deploy job: image checksum -> upload once per (hypervisor, pool) -> per VM: ledger "creating",
disks + seed ISO + define, power on. Afterwards the VMs are watched by status(): hypervisor state first, then
`bp-status --json` over SSH once the VM answers.
"""

from __future__ import annotations

import hashlib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import ovfprops, seediso, validation
from .errors import ManagerError
from .hypervisor.base import CreatedResource, Hypervisor, VmSpec
from .jobs import Job, JobContext
from .ledger import Ledger, is_open_add_node
from .project import Project, Server
from .state import AppState
from .vmssh import deploy_key_pem, error_of, failure, join_of, join_waiting_hc, read_status, stage_of

STAGES = ("pending", "disk", "power_on", "firstboot", "done", "failed")
STEP_RE = re.compile(r"^J\d{2}$")
LIVE = ("creating", "created", "delete_failed")


def _steps_from(step: str) -> list[str]:
    """first-boot steps from `step` to F90 (bp-firstboot --rerun takes a list; each run is idempotent)."""
    from bpdeploy.runner import FIRSTBOOT_STEPS

    return FIRSTBOOT_STEPS[FIRSTBOOT_STEPS.index(step) :] if step in FIRSTBOOT_STEPS else [step]


def sha256_file(path: Path, ctx: JobContext | None = None) -> str:
    h = hashlib.sha256()
    total = max(path.stat().st_size, 1)
    done, last = 0, -1
    with open(path, "rb") as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
            done += len(chunk)
            if ctx is not None and (pct := done * 10 // total) != last:
                last = pct
                ctx.progress(pct, "이미지 체크섬 계산")
    return h.hexdigest()


class DeployService:
    def __init__(self, state: AppState) -> None:
        self.state = state

    # ---- helpers ----------------------------------------------------------------------------------
    def project(self) -> Project:
        return self.state.require_project()

    def ledger(self) -> Ledger:
        self.project()
        assert self.state.project_path is not None
        return Ledger(self.state.project_path.parent, self.state.secret_values)

    def _need_key(self) -> str:
        master = self.state.master_key()
        if master is None:
            raise ManagerError(
                409, "no_passphrase", "사이트 암호문구가 없어 VM에 접속할 수 없습니다.", "7단계에서 암호문구를 다시 입력하세요."
            )
        return deploy_key_pem(master, self.project().site_name)

    # ---- start ----------------------------------------------------------------------------------------
    def check_ready(self) -> None:
        """Conditions the validator does not cover: where and what to deploy."""
        p = self.project()
        kinds: set[str] = set()
        for s in p.servers:
            hv = next((h for h in p.hypervisors if h.id == s.hypervisor_id), None)
            if hv is None:
                raise ManagerError(422, "no_hypervisor", f"{s.slot}에 하이퍼바이저가 지정되지 않았습니다.", "5단계에서 고르세요.")
            kinds.add("kvm" if hv.kind == "kvm" else "vmware")
        if len(kinds) > 1:
            raise ManagerError(
                422, "mixed_hypervisors", "KVM과 VMware를 한 번에 배포할 수 없습니다.",
                "이미지 형식(qcow2/OVA)이 달라서, 하이퍼바이저 종류별로 프로젝트를 나누세요.",
            )  # fmt: skip
        for s in p.servers:
            hv = next(h for h in p.hypervisors if h.id == s.hypervisor_id)
            ovfprops.input_mode_for(p, hv)  # raises for an impossible combination (ESXi + OVF properties)
            if hv.kind == "kvm":
                if not (s.placement.pool or s.placement.datastore) or not s.placement.network:
                    raise ManagerError(422, "no_placement", f"{s.slot}의 저장소 풀 또는 네트워크가 비어 있습니다.", "5단계에서 채우세요.")
            else:
                pl = s.placement
                if not pl.datastore or not pl.network or not (pl.host or pl.cluster or hv.kind == "esxi"):
                    raise ManagerError(
                        422, "no_placement", f"{s.slot}의 데이터스토어, 네트워크, 호스트(또는 클러스터)가 비어 있습니다.", "5단계에서 채우세요."
                    )  # fmt: skip
        path = Path(p.image.path) if p.image and p.image.path else None
        if path is None or not path.is_file():
            raise ManagerError(422, "no_image", "골든 이미지 파일을 찾을 수 없습니다.", "3단계에서 이미지 경로를 확인하세요.")
        if "kvm" in kinds and path.suffix.lower() != ".qcow2":
            raise ManagerError(422, "bad_image", "KVM에는 qcow2 이미지가 필요합니다.", "3단계에서 qcow2 파일을 고르세요.")
        if "vmware" in kinds and path.suffix.lower() != ".ova":
            raise ManagerError(422, "bad_image", "VMware에는 OVA 이미지가 필요합니다.", "3단계에서 .ova 파일을 고르세요.")

    def start(self) -> Job:
        self.check_ready()
        project = self.project()
        ledger = self.ledger()
        only = self.missing_slots(ledger)
        if only is None:
            ledger.start(project.name)  # 409 when an earlier deploy still has live resources
            self.state.deploy_runtime.clear()
        else:  # after "실패한 VM만 다시 만들기": the other VMs stay, only the slots without resources are made
            for slot in only:
                self.state.deploy_runtime.pop(slot, None)
        self.state.status_cache.clear()
        return self.state.jobs.submit("deploy", lambda ctx: self._run_deploy(ctx, only))

    def missing_slots(self, ledger: Ledger) -> set[str] | None:
        """Slots with no live resource at all, when other slots still have some (and no join has started).

        None means "start a fresh deploy" (empty ledger, or nothing missing so ledger.start() refuses with 409).
        """
        data = ledger.read()
        live = ledger.live_resources()
        if data is None or not live or data.get("cluster_join_started"):
            return None
        have = {r.get("slot") for r in live}
        missing = {s.slot for s in self.project().servers if s.slot not in have}
        return missing or None

    def retry(self, slot: str) -> Job:
        """"이어서 하기" for one VM: creation that never started, or the failed first-boot step."""
        project = self.project()
        srv = next((s for s in project.servers if s.slot == slot), None)
        ledger = self.ledger()
        data = ledger.read()
        if srv is None or data is None:
            raise ManagerError(404, "no_vm", f"{slot} VM을 찾을 수 없습니다.", "배포를 먼저 시작하세요.")
        mine = [r for r in ledger.live_resources() if r.get("slot") == slot]
        # D-73: after the join started only a new VM of a failed add-node may be retried
        scoped = bool(srv.template) and all(is_open_add_node(r) for r in mine)
        if data.get("cluster_join_started") and not scoped:
            raise ManagerError(
                409, "cluster_join_started", "클러스터 구성이 시작되어 VM 단위 재시도를 할 수 없습니다.",
                "11단계에서 실패 단계부터 [이어서 하기]를 쓰세요. 증설 도중 실패한 새 서버는 증설 화면에서 다시 시작합니다.",
            )  # fmt: skip
        if scoped and any(r.get("added_by") == "add_node" for r in mine):
            from .joinguard import guard_slot

            guard_slot(self.state, slot, deleting=False)  # D-79: never retry a server that is already in the cluster
        added_by = "add_node" if scoped and data.get("cluster_join_started") else "deploy"
        vm_made = any(r["kind"] == "vm" and r.get("state") == "created" for r in mine)
        if not vm_made:
            if mine:
                raise ManagerError(
                    409, "partial_resources", f"{slot}의 만들다 만 자원이 남아 있어 이어서 할 수 없습니다.",
                    "[실패한 VM만 다시 만들기]로 지우고 다시 만드세요. 지울 목록을 먼저 보여 드립니다.",
                )  # fmt: skip
            self.check_ready()
            self.state.deploy_runtime.pop(slot, None)
            self.state.status_cache.pop(slot, None)
            return self.state.jobs.submit("vm_retry", lambda ctx: self._run_deploy(ctx, {slot}, added_by))
        status = self.status(fresh=True)
        vm = next((v for v in status["vms"] if v["slot"] == slot), None)
        err = (vm or {}).get("error")
        step = (err or {}).get("step") or ""
        if vm is None or vm["stage"] != "failed" or not step:
            raise ManagerError(409, "nothing_to_retry", f"{slot}에 다시 할 실패 단계가 없습니다.", "이미 완료되었거나 아직 진행 중입니다.")
        key = self._need_key()
        steps = _steps_from(step)
        argv = ["bp-firstboot", "--rerun", ",".join(steps)]  # never --force: irreversible steps need a person (exit code 8)

        def run(ctx: JobContext) -> dict[str, Any]:
            ctx.log(f"{srv.hostname}({srv.ip})에서 {step} 단계부터 다시 실행: {' '.join(argv)}")
            conn = self.state.vm_connect(srv.ip, key)
            try:
                rc = conn.stream(argv, ctx.log, lambda: False)
            finally:
                conn.close()
            self.state.status_cache.pop(slot, None)
            if rc != 0:
                raise failure(rc)
            return {"exit_code": 0, "from_step": step}

        return self.state.jobs.submit("vm_retry", run)

    # ---- the job ---------------------------------------------------------------------------------------
    def _run_deploy(self, ctx: JobContext, only: set[str] | None = None, added_by: str = "deploy") -> dict[str, Any]:
        state, project, ledger = self.state, self.project(), self.ledger()
        servers = [s for s in project.servers if only is None or s.slot in only]
        answer = validation.build_answer(project)
        image_path = Path(project.image.path)  # type: ignore[union-attr]
        sha = sha256_file(image_path, ctx)
        hvs: dict[str, Hypervisor] = {}
        try:
            refs: dict[tuple[str, str], str] = {}  # (hypervisor id, pool) -> image path on that host
            for s in servers:
                assert s.hypervisor_id
                hv = hvs.get(s.hypervisor_id) or hvs.setdefault(s.hypervisor_id, state.hypervisor(s.hypervisor_id))
                pool = str(s.placement.pool or s.placement.datastore)
                if (s.hypervisor_id, pool) in refs:
                    continue
                if hv.uploads_image:
                    refs[(s.hypervisor_id, pool)] = self._ensure_image(ctx, hv, s.hypervisor_id, pool, image_path, sha, ledger, added_by)
                else:  # VMware: the OVA goes with every VM, nothing is left on the host
                    refs[(s.hypervisor_id, pool)] = hv.register_local_image(str(image_path), pool, sha)
            total = len(servers)
            vm_refs: dict[str, str] = {}
            for i, s in enumerate(servers):
                ctx.progress(40 + 60 * i // total, f"{s.hostname}: VM 만들기")
                hv = hvs[str(s.hypervisor_id)]
                hv.on_progress = lambda pct, step, i=i: ctx.progress(40 + 60 * (i * 100 + pct) // (total * 100), step)
                vm_refs[s.slot] = self._create_one(ctx, hv, s, answer, refs, ledger, added_by)
            ctx.log(f"VM {total}대를 만들고 전원을 켰습니다. first-boot가 진행됩니다.")
            if added_by == "deploy":  # an add-node server never belongs to a redundant pair (V-27)
                self._anti_affinity(ctx, hvs, project, vm_refs, ledger, only)
            return {"vms": total}
        finally:
            for hv in hvs.values():
                hv.close()

    def _ensure_image(
        self, ctx: JobContext, hv: Hypervisor, hv_id: str, pool: str, path: Path, sha: str, ledger: Ledger,
        added_by: str = "deploy",
    ) -> str:
        if hv.has_image(pool, sha):
            ctx.log(f"{hv_id}: 같은 이미지가 이미 {pool}에 있어 업로드를 건너뜁니다. (기록하지 않음)")
            return hv.image_location(pool, sha)
        rid = ledger.add("image", hv_id, path.name, hv.image_location(pool, sha), f"pool:{pool}", None, added_by=added_by)
        ctx.log(f"{hv_id}: 이미지를 {pool}에 올립니다.")

        def progress(pct: int, step: str) -> None:
            if ctx.cancelled:
                raise ManagerError(409, "cancelled", "취소되었습니다.", "")
            ctx.progress(10 + pct * 30 // 100, f"{hv_id}: {step}")

        res = hv.upload_image(str(path), pool, sha, progress)
        ledger.update(rid, state="created", ref=res.ref, name=res.name)
        return res.ref

    def _set_runtime(self, slot: str, stage: str, error: dict[str, Any] | None = None) -> None:
        self.state.deploy_runtime[slot] = {"stage": stage, "error": error}
        self.state.status_cache.pop(slot, None)

    def build_spec(self, s: Server, answer: dict, image_ref: str) -> VmSpec:
        """VmSpec for one server. KVM and VMware seed-ISO modes get an ISO; the others get property values."""
        project = self.project()
        entry = next(h for h in project.hypervisors if h.id == s.hypervisor_id)
        mode = ovfprops.input_mode_for(project, entry)
        spec = VmSpec(
            slot=s.slot, hostname=s.hostname, vcpu=s.vcpu, memory_gb=s.memory_gb, data_disk_gb=s.data_disk_gb,
            full_copy=s.full_copy, placement=s.placement.model_dump(), image_ref=image_ref,
            topology=project.topology or "", template=s.template or "", input_mode=mode,
        )  # fmt: skip
        if mode == "seed_iso":
            spec.seed_iso = seediso.build_seed_iso(s.hostname, answer, None, self.state.passphrase)
        else:
            spec.properties = ovfprops.vmware_properties(project, answer, s, mode, self.state.passphrase)
        return spec

    def _create_one(
        self, ctx: JobContext, hv: Hypervisor, s: Server, answer: dict, refs: dict[tuple[str, str], str], ledger: Ledger,
        added_by: str = "deploy",
    ) -> str:
        hv_id = str(s.hypervisor_id)
        pool = str(s.placement.pool or s.placement.datastore)
        self._set_runtime(s.slot, "disk")
        try:
            spec = self.build_spec(s, answer, refs[(hv_id, pool)])
            ids: dict[tuple[str, str], str] = {}
            for planned in hv.planned_resources(spec):  # written BEFORE anything is made
                ids[(planned.kind, planned.name)] = ledger.add(
                    planned.kind, hv_id, planned.name, planned.ref, planned.location, s.slot, added_by=added_by,
                    hostname=s.hostname, ip=s.ip,
                )  # the ledger keeps the name and address the join guard asks about (editable fields are not trusted)

            def on_created(res: CreatedResource) -> None:
                rid = ids.get((res.kind, res.name)) or ledger.add(res.kind, hv_id, res.name, res.ref, res.location, s.slot, added_by=added_by, hostname=s.hostname, ip=s.ip)
                extra = {"instance_uuid": res.instance_uuid} if res.instance_uuid else {}
                ledger.update(rid, state="created", ref=res.ref, location=res.location, **extra)
                ctx.log(f"{s.hostname}: {res.kind} {res.name} 생성")

            ref = hv.create_vm(spec, on_created)
            hv.power_on(ref)
            ctx.log(f"{s.hostname}: 전원을 켰습니다.")
            self._set_runtime(s.slot, "power_on")
            return ref
        except ManagerError as e:
            self._set_runtime(s.slot, "failed", {"code": e.code, "message": e.message, "hint": e.hint, "exit_code": None})
            raise
        except Exception:
            self._set_runtime(
                s.slot, "failed",
                {"code": "internal_error", "message": "VM 생성 중 내부 오류가 발생했습니다.", "hint": "로그를 확인하세요.", "exit_code": None},
            )  # fmt: skip
            raise

    def _anti_affinity(
        self, ctx: JobContext, hvs: dict[str, Hypervisor], project: Project, vm_refs: dict[str, str], ledger: Ledger,
        only: set[str] | None = None,
    ) -> None:
        """Optional DRS VM-VM rules for redundant pairs (default off). A failure here never fails the deploy.

        `only` is set after "실패한 VM만 다시 만들기": the other VMs keep their ledger refs, the rule that lists the
        recreated VM is edited (or made again) so the new VM is in it.
        """
        if not project.options.drs_anti_affinity:
            return
        cluster = (validation.topology_def(project) or {}).get("cluster")
        if not cluster:
            return
        if only is not None:  # members that were not made now: their refs come from the ledger
            for r in ledger.live_resources():
                if r.get("kind") == "vm" and r.get("state") == "created" and r.get("ref") and str(r.get("slot")) not in vm_refs:
                    vm_refs[str(r["slot"])] = str(r["ref"])
        by_slot = {s.slot: s for s in project.servers}
        for path, slots in validation.pair_groups(cluster):
            if only is not None and not (set(slots) & only):
                continue
            members = [by_slot[x] for x in slots if x in by_slot and x in vm_refs]
            for hv_id in sorted({str(m.hypervisor_id) for m in members}):
                hv = hvs.get(hv_id)
                same = [m for m in members if str(m.hypervisor_id) == hv_id and m.placement.cluster]
                if hv is None or not hv.supports_anti_affinity:
                    continue
                for cl in sorted({str(m.placement.cluster) for m in same}):
                    group = [m for m in same if m.placement.cluster == cl]
                    if len(group) < 2:
                        continue
                    name = f"bp-{project.site_name}-{path.removeprefix('cluster.').replace('.', '-').replace('_', '-')}"
                    known = next((r for r in ledger.live_resources() if r.get("kind") == "drs_rule" and r.get("name") == name and r.get("hypervisor_id") == hv_id), None)
                    rid = str(known["id"]) if known else ledger.add("drs_rule", hv_id, name, "", f"cluster:{cl}", None)
                    try:
                        res = hv.create_anti_affinity_rule(cl, name, [vm_refs[m.slot] for m in group])
                    except ManagerError as e:
                        ctx.log(f"DRS 규칙 {name}을(를) 만들지 못했습니다(배포는 계속): {e.message}")
                        continue
                    ledger.update(rid, state="created", ref=res.ref, location=res.location)
                    ctx.log(f"DRS anti-affinity 규칙 {name} {'수정' if known else '생성'} ({', '.join(m.hostname for m in group)})")

    # ---- status ------------------------------------------------------------------------------------------
    def status(self, fresh: bool = False) -> dict[str, Any]:
        project = self.project()
        data = self.ledger().read()
        if data is None:
            return {"deploy_id": None, "cluster_join_started": False, "vms": []}
        resources = [r for r in data["resources"] if r.get("state") != "deleted"]
        slots: list[tuple[str, str, Server | None]] = [(s.slot, s.hostname, s) for s in project.servers]
        known = {s for s, _h, _o in slots}
        for r in resources:
            if r.get("kind") == "vm" and r.get("slot") not in known:
                slots.append((str(r.get("slot")), str(r.get("name")), None))
        stages = self._hypervisor_stages(resources, fresh)
        key = self._key_or_none()
        now = time.monotonic()
        todo: list[tuple[str, str, Server | None]] = []
        out: dict[str, dict[str, Any]] = {}
        for slot, host, srv in slots:
            cached = self.state.status_cache.get(slot)
            if not fresh and cached and now - cached[0] < self.state.status_ttl:
                out[slot] = cached[1]
            else:
                todo.append((slot, host, srv))
        if todo:
            with ThreadPoolExecutor(max_workers=8) as pool:
                futs = {
                    slot: pool.submit(self._vm_status, slot, host, srv, resources, stages.get(slot), key)
                    for slot, host, srv in todo
                }
                for slot, fut in futs.items():
                    out[slot] = fut.result()
                    self.state.status_cache[slot] = (now, out[slot])
        return {
            "deploy_id": data.get("deploy_id"),
            "cluster_join_started": bool(data.get("cluster_join_started")),
            "vms": [out[slot] for slot, _h, _o in slots],
        }

    def _key_or_none(self) -> str | None:
        try:
            return self._need_key()
        except ManagerError:
            return None

    def _hypervisor_stages(self, resources: list[dict[str, Any]], fresh: bool) -> dict[str, str]:
        """slot -> stage seen by the hypervisor (virsh domstate). One connection per hypervisor."""
        by_hv: dict[str, list[dict[str, Any]]] = {}
        for r in resources:
            if r.get("kind") == "vm" and r.get("state") == "created" and r.get("ref"):
                by_hv.setdefault(str(r.get("hypervisor_id")), []).append(r)
        stages: dict[str, str] = {}
        for hv_id, vms in by_hv.items():
            try:
                hv = self.state.hypervisor(hv_id)
            except ManagerError:
                continue
            try:
                for r in vms:
                    stages[str(r["slot"])] = hv.vm_stage(str(r["ref"]))
            except ManagerError:
                pass  # unreachable host: keep the last known stage
            finally:
                hv.close()
        return stages

    def _vm_status(
        self, slot: str, host: str, srv: Server | None, resources: list[dict[str, Any]], hv_stage: str | None, key: str | None
    ) -> dict[str, Any]:
        out: dict[str, Any] = {"slot": slot, "hostname": host, "stage": "pending", "firstboot": None, "error": None, "join": None}
        rt = self.state.deploy_runtime.get(slot)
        mine = [r for r in resources if r.get("slot") == slot]
        if rt and rt["stage"] == "failed":
            out.update(stage="failed", error=rt["error"])
            return out
        if mine:
            out["stage"] = "disk"
        vm = next((r for r in mine if r["kind"] == "vm" and r.get("state") == "created"), None)
        if vm is None:
            return out
        out["stage"] = hv_stage or (rt["stage"] if rt else "power_on")
        if out["stage"] in ("power_on", "firstboot") and key is not None and srv is not None and srv.ip:
            status = self._read_vm_status(srv.ip, key)
            if status is not None:
                out.update(stage=stage_of(status), firstboot=status, error=error_of(status), join=join_of(status))
        return out

    def _read_vm_status(self, ip: str, key: str) -> dict[str, Any] | None:
        try:
            conn = self.state.vm_connect(ip, key)
        except ManagerError:
            return None  # not up yet
        try:
            return read_status(conn)
        except ManagerError:
            return None
        finally:
            conn.close()

    # ---- cluster-join (screen 11) and H&C confirm (12) ---------------------------------------------------------
    def controller(self) -> Server:
        from bpdeploy.model import effective_cluster

        project = self.project()
        answer = validation.build_answer(project)
        names = [h["name"] for h in answer["hosts"]]
        name = effective_cluster(answer, names, answer["site"]["mode"]).get("controller")
        srv = next((s for s in project.servers if s.hostname == name), None)
        if srv is None or not srv.ip:
            raise ManagerError(422, "no_controller", "컨트롤러 서버를 찾을 수 없습니다.", "응답 파일의 cluster.controller를 확인하세요.")
        return srv

    def _controller_run(self, ctx: JobContext, argv: list[str]) -> int:
        srv, key = self.controller(), self._need_key()
        ctx.log(f"컨트롤러 {srv.hostname}({srv.ip})에서 실행: {' '.join(argv)}")
        conn = self.state.vm_connect(srv.ip, key)
        try:
            return conn.stream(argv, ctx.log, lambda: False)
        finally:
            conn.close()

    def cluster_join(self, from_step: str | None) -> Job:
        project = self.project()
        ledger = self.ledger()
        if ledger.read() is None:
            raise ManagerError(409, "no_deploy", "배포 기록이 없습니다.", "먼저 10단계에서 배포하세요.")
        if from_step is not None and not STEP_RE.match(from_step):
            raise ManagerError(400, "bad_step", "시작 단계가 올바르지 않습니다.", "J00~J90 중에서 고르세요.")
        self.controller()
        self._need_key()
        status = self.status(fresh=True)
        waiting = [v["hostname"] or v["slot"] for v in status["vms"] if v["stage"] != "done"]
        if not status["vms"] or waiting:
            raise ManagerError(
                409, "vms_not_done", f"first-boot가 끝나지 않은 VM이 있습니다: {', '.join(waiting) or '없음'}",
                "모든 VM이 [완료]가 된 뒤 다시 누르세요.",
            )  # fmt: skip
        argv = ["bp-cluster-join"]
        single = project.topology == "single"
        if single:
            argv.append("--local")  # D-50: safe to repeat, it ends with 7 when J70 already waits
        if from_step:
            argv += ["--from", from_step]
        if single and not from_step and not self._join_failed():
            # bp-cluster-join-local.service runs the join by itself after F90: only watch bp-status (D-42)
            job = self.state.jobs.submit("cluster_join", self._watch_local_join)
        else:
            job = self.state.jobs.submit("cluster_join", lambda ctx: self._run_join(ctx, argv))
        ledger.set_cluster_join_started()  # from now on "전체 정리" is blocked
        return job

    def _run_join(self, ctx: JobContext, argv: list[str]) -> dict[str, Any]:
        rc = self._controller_run(ctx, argv)
        if rc == 0:
            return {"exit_code": 0}
        if rc == 7:  # J70 stopped for the person: not an error
            ctx.log("H&C 등록을 기다립니다. Service Provider에서 등록한 뒤 12단계에서 [등록 완료]를 누르세요.")
            ctx.set_state("waiting_operator")
            return {"exit_code": 7}
        raise failure(rc)

    def _controller_status(self) -> dict[str, Any] | None:
        return self._read_vm_status(self.controller().ip, self._need_key())

    def _join_failed(self) -> bool:
        status = self._controller_status()
        return bool(status and status.get("phase") == "cluster-join" and status["overall"] == "failed")

    def _watch_local_join(self, ctx: JobContext) -> dict[str, Any]:
        """single: follow the join that bp-cluster-join-local.service runs, through bp-status polling."""
        deadline = time.monotonic() + self.state.join_watch_timeout
        last = ""
        while not ctx.cancelled and time.monotonic() < deadline:
            status = self._controller_status()
            if status is not None and status.get("phase") != "firstboot":
                line = f"클러스터 구성: {status['overall']} {status.get('current_step') or ''}".strip()
                if line != last:
                    ctx.log(line)
                    last = line
                if status["overall"] == "done":
                    return {"exit_code": 0}
                if status["overall"] == "waiting_operator":
                    ctx.log("H&C 등록을 기다립니다. Service Provider에서 등록한 뒤 12단계에서 [등록 완료]를 누르세요.")
                    ctx.set_state("waiting_operator")
                    return {"exit_code": 7}
                if status["overall"] == "failed":
                    code = (join_of(status) or {}).get("exit_code")
                    raise failure(code if isinstance(code, int) else 4)
            time.sleep(self.state.join_poll_interval)
        if ctx.cancelled:
            return {"exit_code": None}
        raise ManagerError(
            504, "join_watch_timeout", "클러스터 구성이 시작되지 않았거나 끝나지 않았습니다.",
            "VM에서 'systemctl status bp-cluster-join-local'을 확인하고 [이어서 하기]를 누르세요.",
        )  # fmt: skip

    def hc_confirm(self) -> Job:
        self._need_key()
        waiting = [j for j in self.state.jobs.list() if j.kind == "cluster_join" and j.state == "waiting_operator"]
        if waiting:
            target: Job | None = waiting[-1]
        else:
            # no job (single: the join ran from systemd, or the manager restarted): trust bp-status instead
            status = self._controller_status()
            if status is None or not join_waiting_hc(status):
                raise ManagerError(
                    409, "not_waiting", "H&C 등록을 기다리는 클러스터 구성 작업이 없습니다.", "11단계에서 클러스터 구성을 먼저 실행하세요."
                )  # fmt: skip
            target = None

        project = self.project()
        argv = ["bp-cluster-join", "--local", "--confirm", "hc"] if project.topology == "single" else ["bp-cluster-join", "--confirm", "hc"]

        def run(ctx: JobContext) -> dict[str, Any]:
            rc = self._controller_run(ctx, argv)
            if rc != 0:
                raise failure(rc)
            if target is not None:
                self.state.jobs.resolve(target.id, "succeeded")
            return {"exit_code": 0}

        job = self.state.jobs.submit("hc_confirm", run)
        self.ledger().set_cluster_join_started()
        return job
