"use strict";
// Static UI, no build tools. All text is Korean. Server data is always inserted with textContent.

const STEPS = [
  "프로젝트", "하이퍼바이저", "이미지", "토폴로지", "서버별 설정", "공통 네트워크·시간",
  "보안", "선택 기능", "검토", "배포 진행", "클러스터 구성", "H&C 등록",
];
const state = { step: 0, project: null, catalog: null, maxStep: 0, timer: null, tool: null };
const tools = [];  // extra screens (이미지 제작, 증설) registered by manager/web/imagebuild and addnode

// ---- token and API ----------------------------------------------------------------------
(function initToken() {
  const url = new URL(location.href);
  const t = url.searchParams.get("token");
  if (t) {
    sessionStorage.setItem("bp-token", t);
    url.searchParams.delete("token");
    history.replaceState(null, "", url.pathname);
  }
})();

async function api(method, path, body) {
  const opt = { method, headers: { "X-BP-Token": sessionStorage.getItem("bp-token") || "" } };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json; charset=utf-8";
    opt.body = JSON.stringify(body);
  }
  const res = await fetch(path, opt);
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const e = data.error || { message: "요청에 실패했습니다.", hint: "" };
    const err = new Error(e.message);
    err.hint = e.hint; err.code = e.code; err.findings = data.findings; err.status = res.status;
    throw err;
  }
  return data;
}

// ---- tiny DOM helpers ---------------------------------------------------------------------
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid ?? "")));
  return el;
}
function say(text, kind, hint) {
  const m = document.getElementById("message");
  m.replaceChildren(h("span", { class: kind === "ok" ? "msg-ok" : "msg-error" }, text, hint ? " → " + hint : ""));
}
async function guard(fn) {
  try { await fn(); } catch (e) { say(e.message, "error", e.hint); }
}
function field(label, input, hint) {
  return h("div", {}, h("label", {}, label), input, hint ? h("div", { class: "hint" }, hint) : "");
}
function findingsTable(findings) {
  if (!findings || !findings.length) return h("p", { class: "msg-ok" }, "검증 결과: 문제 없음");
  return h("table", {}, h("tr", {}, h("th", {}, "등급"), h("th", {}, "ID"), h("th", {}, "위치"), h("th", {}, "내용"), h("th", {}, "다음 할 일")),
    findings.map((f) => h("tr", {}, h("td", { class: "lvl-" + f.level }, f.level), h("td", {}, f.id), h("td", {}, f.path), h("td", {}, f.message), h("td", {}, f.hint))));
}
const list = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);

// preview -> the person reads the list -> explicit [삭제 확인] -> job. Nothing is deleted before the confirmation.
async function runCleanupFlow(box, mode, slot) {
  const r = await api("POST", "/api/deploy/cleanup/preview", { mode, slot });
  const info = h("p"), log = h("pre", { class: "log" });
  const title = { all: "삭제할 목록 (이번 배포 전체)", recreate_vm: `삭제할 목록 (${slot} VM)`, seed_iso: "삭제할 목록 (seed ISO, VM은 그대로)" }[mode];
  box.replaceChildren(h("div", { class: "card" },
    h("h3", {}, title),
    h("table", {}, h("tr", {}, ["종류", "이름", "위치", "상태"].map((t) => h("th", {}, t))),
      r.resources.map((x) => h("tr", {}, h("td", {}, x.kind), h("td", {}, x.name), h("td", {}, x.location), h("td", {}, x.state)))),
    h("p", { class: "msg-error" }, "위 자원이 영구히 삭제됩니다. 목록에 없는 VM은 이름이 같아도 지우지 않습니다."),
    h("button", { class: "primary", onclick: () => guard(async () => {
      const j = await api("POST", "/api/deploy/cleanup", { confirm_id: r.confirm_id });
      watch(j.job_id, info, log, () => setTimeout(render, 1500));
    }) }, "삭제 확인"), " ",
    h("button", { class: "secondary", onclick: () => box.replaceChildren() }, "취소"), info, log));
}

// ---- screens ------------------------------------------------------------------------------
const screens = [
  async function projectScreen(root) {
    const name = h("input", { placeholder: "예: acme-seoul" });
    const folder = h("input", { placeholder: "예: C:\\Users\\me\\bp" });
    const path = h("input", { placeholder: "예: C:\\Users\\me\\bp\\acme-seoul.bpproj" });
    root.append(
      h("div", { class: "card" }, h("h3", {}, "새 프로젝트"), field("이름", name), field("저장 폴더", folder),
        h("button", { class: "primary", onclick: () => guard(async () => { setProject(await api("POST", "/api/projects", { name: name.value, folder: folder.value })); say("프로젝트를 만들었습니다.", "ok"); render(); }) }, "만들기")),
      h("div", { class: "card" }, h("h3", {}, "프로젝트 파일 열기"), field("파일 경로", path, "비밀번호와 암호문구는 파일에 저장되지 않으므로 열 때마다 다시 입력합니다."),
        h("button", { class: "primary", onclick: () => guard(async () => { setProject(await api("POST", "/api/projects/open", { path: path.value })); say("프로젝트를 열었습니다.", "ok"); render(); }) }, "열기")),
      h("div", { class: "card" }, h("h3", {}, "설치 정보 시트(CSV)"), h("p", { class: "hint" }, "시트 가져오기는 다음 단계에서 제공됩니다.")),
    );
  },
  async function hypervisorScreen(root) {
    const kind = h("select", {}, ["kvm", "esxi", "vcenter"].map((k) => h("option", { value: k }, k === "kvm" ? "KVM" : k === "esxi" ? "ESXi" : "vCenter")));
    const address = h("input"), port = h("input", { type: "number", placeholder: "비우면 기본값" }), user = h("input"), pw = h("input", { type: "password", autocomplete: "off" });
    const hvs = await api("GET", "/api/hypervisors");
    const rows = hvs.map((hv) => h("tr", {}, h("td", {}, hv.id), h("td", {}, hv.kind), h("td", {}, hv.address + ":" + hv.port), h("td", {}, hv.username),
      h("td", {}, hv.password_set ? "입력됨" : "다시 입력 필요"), h("td", {}, hv.trusted ? "확인됨" : "미확인"),
      h("td", {},
        h("button", { class: "secondary", onclick: () => guard(async () => {
          const r = await api("POST", `/api/hypervisors/${hv.id}/test`);
          say(`연결 성공. 지문(${r.fingerprint_kind}): ${r.fingerprint}`, "ok");
          if (!r.trusted && confirm(`지문이 맞는지 확인하세요.\n${r.fingerprint}\n\n이 하이퍼바이저를 신뢰합니까?`)) {
            await api("POST", `/api/hypervisors/${hv.id}/trust`, { fingerprint: r.fingerprint });
            render();
          }
        }) }, "연결 테스트"), " ",
        h("button", { class: "secondary", onclick: () => guard(async () => { await api("DELETE", `/api/hypervisors/${hv.id}`); render(); }) }, "삭제"))));
    root.append(
      h("table", {}, h("tr", {}, ["ID", "종류", "주소", "계정", "비밀번호", "지문", ""].map((t) => h("th", {}, t))), rows),
      h("div", { class: "card" }, h("h3", {}, "하이퍼바이저 추가"), field("종류", kind), field("주소", address), field("포트", port), field("계정", user), field("비밀번호", pw, "메모리에만 보관하고 파일에 저장하지 않습니다."),
        h("button", { class: "primary", onclick: () => guard(async () => {
          await api("POST", "/api/hypervisors", { kind: kind.value, address: address.value, port: port.value ? Number(port.value) : null, username: user.value, password: pw.value || null });
          render();
        }) }, "추가")));
  },
  async function imageScreen(root) {
    const path = h("input", { placeholder: "예: D:\\images\\bp-5.x.y-ol9.6-b03.qcow2" });
    root.append(h("div", { class: "card" }, h("h3", {}, "골든 이미지"), field("이미지 파일 경로", path, "체크섬 확인과 업로드는 다음 단계에서 제공됩니다."),
      h("button", { class: "primary", onclick: () => guard(async () => { setProject(await api("PUT", "/api/project", { image: { path: path.value } })); say("이미지 경로를 저장했습니다.", "ok"); }) }, "저장")));
    if (state.project.image && state.project.image.path) root.append(h("p", {}, "현재: " + state.project.image.path));
  },
  async function topologyScreen(root) {
    const topos = state.catalog.topologies.topologies;
    const sel = h("select", {}, Object.entries(topos).map(([id, t]) => h("option", { value: id, selected: id === state.project.topology }, `${id} - ${t.label}`)));
    const slot = h("select", {}, ["aio", "aio-full"].map((s) => h("option", { value: s, selected: s === state.project.single_slot }, s)));
    root.append(h("div", { class: "card" }, field("토폴로지", sel), field("single 슬롯", slot, "single을 고를 때만 사용합니다."),
      h("button", { class: "primary", onclick: () => guard(async () => { setProject(await api("PUT", "/api/project/topology", { topology: sel.value, single_slot: sel.value === "single" ? slot.value : null })); say("서버 목록(슬롯)을 만들었습니다.", "ok"); render(); }) }, "적용")));
    if (state.project.servers.length) root.append(h("p", {}, "슬롯: " + state.project.servers.map((s) => s.slot).join(", ")));
  },
  async function serversScreen(root) {
    const hvs = await api("GET", "/api/hypervisors");
    const rows = state.project.servers.map((s) => {
      const f = {
        hostname: h("input", { value: s.hostname }), ip: h("input", { value: s.ip }),
        hv: h("select", {}, h("option", { value: "" }, "(선택)"), hvs.map((x) => h("option", { value: x.id, selected: x.id === s.hypervisor_id }, x.id))),
        host: h("input", { value: s.placement.host || "" }), datastore: h("input", { value: s.placement.datastore || s.placement.pool || "" }), network: h("input", { value: s.placement.network || "" }),
        vcpu: h("input", { type: "number", value: s.vcpu }), mem: h("input", { type: "number", value: s.memory_gb }), disk: h("input", { type: "number", value: s.data_disk_gb }),
        full: h("input", { type: "checkbox", checked: s.full_copy, style: "min-width:0" }),
      };
      return { s, f, tr: h("tr", {}, h("td", {}, s.slot), Object.values(f).map((i) => h("td", {}, i))) };
    });
    root.append(
      h("p", { class: "hint" }, "사양은 기본값이 채워져 있고 직접 바꿀 수 있습니다. 권장 최소치보다 작으면 경고(V-26)가 나옵니다."),
      h("table", {}, h("tr", {}, ["슬롯", "호스트명", "IP", "하이퍼바이저", "물리 호스트", "데이터스토어/풀", "네트워크", "vCPU", "메모리(GB)", "데이터 디스크(GB)", "전체 복사"].map((t) => h("th", {}, t))), rows.map((r) => r.tr)),
      h("button", { class: "primary", onclick: () => guard(async () => {
        const body = rows.map(({ s, f }) => ({ slot: s.slot, hostname: f.hostname.value.trim(), ip: f.ip.value.trim(), hypervisor_id: f.hv.value || null,
          placement: { host: f.host.value || null, datastore: f.datastore.value || null, pool: f.datastore.value || null, network: f.network.value || null, cluster: s.placement.cluster },
          vcpu: Number(f.vcpu.value), memory_gb: Number(f.mem.value), data_disk_gb: Number(f.disk.value), full_copy: f.full.checked }));
        const r = await api("PUT", "/api/project/servers", body);
        setProject(r.project);
        say("저장했습니다.", "ok");
        document.getElementById("findings")?.replaceChildren(findingsTable(r.findings));
      }) }, "저장"),
      h("div", { id: "findings" }));
  },
  async function commonScreen(root) {
    const c = state.project.common;
    const f = { site: h("input", { value: state.project.site_name || "" }), prefix: h("input", { type: "number", value: c.prefix ?? "" }), gateway: h("input", { value: c.gateway }), dns: h("input", { value: c.dns.join(", ") }), ntp: h("input", { value: c.ntp.join(", ") }),
      timezone: h("input", { value: c.timezone }), domain: h("input", { value: c.domain }), cidr: h("input", { value: c.cluster_cidr }), vip: h("input", { value: c.vip ? c.vip.address : "" }),
      vrid: h("input", { type: "number", value: c.vip ? c.vip.virtual_router_id : 51 }), pub: h("input", { value: c.public_hostname }) };
    root.append(field("사이트 이름", f.site, "소문자·숫자·하이픈만 쓰고 모든 VM에 같은 값이 들어갑니다. 비밀값 계산에 쓰이므로 배포 후에는 바꾸지 마세요."), field("서브넷 접두어(예: 24)", f.prefix), field("게이트웨이", f.gateway), field("DNS (쉼표로 구분)", f.dns), field("NTP (쉼표로 구분)", f.ntp), field("시간대", f.timezone), field("도메인", f.domain),
      field("클러스터 내부 대역(CIDR)", f.cidr), field("VIP 주소 (없으면 비움)", f.vip), field("VIP virtual_router_id", f.vrid), field("외부 접속 이름", f.pub),
      h("button", { class: "primary", onclick: () => guard(async () => {
        setProject(await api("PUT", "/api/project", { site_name: f.site.value.trim() }));
        setProject(await api("PUT", "/api/project/common", { prefix: f.prefix.value ? Number(f.prefix.value) : null, gateway: f.gateway.value, dns: list(f.dns.value), ntp: list(f.ntp.value), timezone: f.timezone.value,
          domain: f.domain.value, cluster_cidr: f.cidr.value, vip: f.vip.value ? { address: f.vip.value, virtual_router_id: Number(f.vrid.value) } : null, public_hostname: f.pub.value }));
        say("저장했습니다.", "ok");
      }) }, "저장"));
  },
  async function securityScreen(root) {
    const p1 = h("input", { type: "password", autocomplete: "new-password" }), p2 = h("input", { type: "password", autocomplete: "new-password" });
    root.append(h("p", {}, state.project.passphrase_set ? "암호문구가 이 실행에 설정되어 있습니다." : "암호문구가 아직 없습니다."),
      field("사이트 암호문구 (12자 이상)", p1, "메모리에만 보관합니다. 잃어버리면 같은 비밀값을 다시 만들 수 없으니 안전한 곳에 따로 보관하세요."), field("확인", p2),
      h("button", { class: "primary", onclick: () => guard(async () => {
        const r = await api("PUT", "/api/session/passphrase", { passphrase: p1.value, confirm: p2.value });
        p1.value = p2.value = "";
        say("암호문구를 설정했습니다." + (r.site_fingerprint ? " 사이트 지문: " + r.site_fingerprint : ""), "ok");
        state.project.passphrase_set = true;
      }) }, "설정"));
  },
  async function optionsScreen(root) {
    const o = state.project.options;
    const box = (label, on) => { const i = h("input", { type: "checkbox", checked: on, style: "min-width:0" }); return { i, el: h("label", {}, i, " " + label) }; };
    const el = box("Elasticsearch", o.elastic), mo = box("monit", o.monit), ma = box("Mongo 인증", o.mongo_auth), dr = box("DRS anti-affinity (vCenter)", o.drs_anti_affinity);
    const snmp = h("input", { value: o.snmp_source || "" });
    const vin = h("select", {}, [["ovf_properties", "OVF 속성 (vCenter)"], ["seed_iso", "seed ISO"], ["guestinfo", "guestinfo"]].map(([v, t]) => h("option", { value: v, selected: v === o.vmware_input }, t)));
    root.append(el.el, mo.el, ma.el, dr.el, field("SNMP 출발지", snmp), field("VMware 입력 전달 방식", vin, "ESXi 단독은 OVF 속성을 쓸 수 없습니다."),
      h("button", { class: "primary", onclick: () => guard(async () => {
        setProject(await api("PUT", "/api/project/options", { elastic: el.i.checked, monit: mo.i.checked, mongo_auth: ma.i.checked, snmp_source: snmp.value || null, drs_anti_affinity: dr.i.checked, vmware_input: vin.value }));
        say("저장했습니다.", "ok");
      }) }, "저장"));
  },
  async function reviewScreen(root) {
    const r = await api("POST", "/api/validate");
    root.append(h("p", { class: r.ok ? "msg-ok" : "msg-error" }, `오류 ${r.errors}건, 경고 ${r.warnings}건`), findingsTable(r.findings),
      h("h3", {}, "하이퍼바이저 자원"), h("table", {}, h("tr", {}, ["하이퍼바이저", "충분", "AVX", "필요", "여유"].map((t) => h("th", {}, t))),
        r.resources.map((x) => h("tr", {}, h("td", {}, x.hypervisor_id), h("td", {}, x.enough ? "예" : "아니오"), h("td", {}, x.cpu_avx === null ? "알 수 없음" : x.cpu_avx ? "예" : "아니오"),
          h("td", {}, `vCPU ${x.need.vcpu}, 메모리 ${x.need.memory_gb}GB, 디스크 ${x.need.disk_gb}GB`), h("td", {}, x.free.memory_gb != null ? `메모리 ${x.free.memory_gb}GB, 디스크 ${x.free.disk_gb}GB` : "-")))),
      h("h3", {}, "만들어질 VM"), h("table", {}, h("tr", {}, ["슬롯", "호스트명", "IP", "vCPU", "메모리(GB)", "디스크(GB)"].map((t) => h("th", {}, t))),
        r.vms.map((v) => h("tr", {}, h("td", {}, v.slot), h("td", {}, v.hostname), h("td", {}, v.ip), h("td", {}, v.vcpu), h("td", {}, v.memory_gb), h("td", {}, v.disks_gb.join(" + "))))),
      h("button", { class: "primary", disabled: !r.can_deploy, onclick: () => guard(async () => { await api("POST", "/api/deploy"); go(9); }) }, "배포"),
      r.can_deploy ? "" : h("p", { class: "hint" }, "오류가 없고, 암호문구가 설정되고, 모든 하이퍼바이저 지문이 확인되어야 배포할 수 있습니다."));
  },
  async function deployScreen(root) {
    const STAGE = { pending: "대기", disk: "디스크 생성", power_on: "전원 켬", firstboot: "first-boot 진행", done: "완료", failed: "실패" };
    const JOIN = { running: "진행 중", failed: "실패", waiting_operator: "H&C 등록 대기", done: "완료", not_started: "대기" };
    const BASE = { pending: 0, disk: 15, power_on: 30, firstboot: 30, done: 100, failed: 0 };
    const warn = h("div"), jobBox = h("div"), table = h("div"), logBox = h("pre", { class: "log" });
    root.append(warn, jobBox, table, h("h3", {}, "작업 로그"), logBox);
    guard(async () => {
      const r = await api("POST", "/api/validate");  // V-31 etc. stay visible while deploying
      const w = r.findings.filter((f) => f.level === "WARN" && (f.id === "V-31" || f.id.startsWith("ENV")));
      if (w.length) warn.append(h("h3", {}, "배치 경고"), findingsTable(w));
    });
    const cleanupBox = h("div");
    const cleanupFlow = (mode, slot) => runCleanupFlow(cleanupBox, mode, slot);
    let jobId = null, offset = 0;
    async function poll() {
      const s = await api("GET", "/api/deploy/status");
      const jobs = await api("GET", "/api/jobs?project=current");
      const job = jobs.filter((j) => j.kind === "deploy").pop();
      if (job) {
        if (job.id !== jobId) { jobId = job.id; offset = 0; logBox.textContent = ""; }
        jobBox.replaceChildren(h("p", {}, `배포 작업: ${job.state} ${job.progress}% ${job.step || ""}`),
          job.error ? h("p", { class: "msg-error" }, `${job.error.message} → ${job.error.hint}`) : "");
        const lg = await api("GET", `/api/jobs/${job.id}/log?offset=${offset}`);
        offset = lg.offset;
        if (lg.lines.length) { logBox.textContent += lg.lines.join("\n") + "\n"; logBox.scrollTop = logBox.scrollHeight; }
      }
      table.replaceChildren(h("p", {}, s.deploy_id ? "배포 ID: " + s.deploy_id : "아직 시작한 배포가 없습니다."),
        s.vms.map((v) => {
          const steps = v.firstboot ? Object.values(v.firstboot.steps || {}) : [];
          const pct = v.stage === "firstboot" && steps.length ? 30 + Math.round(65 * steps.filter((x) => x === "done" || x === "skipped").length / steps.length) : BASE[v.stage];
          return h("div", { class: "card" },
            h("strong", {}, `${v.hostname || v.slot} (${v.slot})`), ` : ${STAGE[v.stage] || v.stage}`,
            v.join ? "" : (v.firstboot && v.firstboot.current_step ? ` - 단계 ${v.firstboot.current_step}` : ""),
            v.join ? ` - 클러스터 구성 ${JOIN[v.join.state] || v.join.state} ${v.join.step || ""}` : "",
            v.join && v.join.state === "failed" ? h("p", { class: "msg-error" }, `${v.join.message || "클러스터 구성 단계가 실패했습니다."} ${v.join.hint || ""}`) : "",
            h("div", { class: "bar" }, h("div", { style: `width:${pct}%` })),
            v.error ? h("p", { class: "msg-error" }, `${v.error.step ? v.error.step + ": " : ""}${v.error.message} → ${v.error.hint}`) : "",
            v.stage === "failed" ? h("div", {},
              h("button", { class: "primary", onclick: () => guard(async () => { const j = await api("POST", `/api/deploy/vms/${v.slot}/retry`); say("이어서 하기를 시작했습니다.", "ok"); watch(j.job_id, h("span"), cleanupBox.appendChild(h("pre", { class: "log" })), () => setTimeout(render, 1500)); }) }, "재시도(이어서 하기)"), " ",
              h("button", { class: "secondary", onclick: () => guard(() => cleanupFlow("recreate_vm", v.slot)) }, "이 VM만 다시 만들기")) : "");
        }));
    }
    const tick = () => guard(poll);
    await poll().catch((e) => say(e.message, "error", e.hint));
    state.timer = setInterval(tick, 2000);  // plain polling every 2 s, no websocket
    root.append(h("h3", {}, "정리"), cleanupBox,
      h("p", { class: "hint" }, "이어서 하기는 VM 줄의 [재시도]입니다. 아래 버튼은 이번 배포에서 만든 자원(deploy-ledger.json)만 지웁니다. 이미 있던 VM·이미지는 이름이 같아도 건드리지 않습니다. 클러스터 구성이 시작된 뒤에는 전체 정리를 할 수 없습니다."),
      h("button", { class: "secondary", onclick: () => guard(() => cleanupFlow("all", null)) }, "이번 배포 전체 정리"));
  },
  async function clusterScreen(root) {
    const logBox = h("pre", { class: "log" }), info = h("p");
    const s = await api("GET", "/api/deploy/status");
    const ready = s.vms.length > 0 && s.vms.every((v) => v.stage === "done");
    root.append(h("p", {}, ready ? "모든 VM이 완료되었습니다. 컨트롤러에서 bp-cluster-join을 실행합니다." : "모든 VM이 완료되어야 실행할 수 있습니다."),
      h("button", { class: "primary", disabled: !ready, onclick: () => guard(async () => {
        const r = await api("POST", "/api/cluster-join", {});
        watch(r.job_id, info, logBox);
      }) }, "클러스터 구성 시작"), info, logBox);
    const jobs = await api("GET", "/api/jobs?project=current");
    const last = jobs.filter((j) => j.kind === "cluster_join").pop();
    if (last) watch(last.id, info, logBox);
  },
  async function hcScreen(root) {
    const logBox = h("pre", { class: "log" }), info = h("p"), seedBox = h("div");
    root.append(h("p", {}, "Service Provider에서 호스트와 컴포넌트를 등록한 뒤 [등록 완료]를 누릅니다. J80, J90을 마저 실행합니다."),
      h("p", { class: "hint" }, "등록 체크리스트 표시는 다음 단계에서 제공됩니다. 컨트롤러 VM의 J70 출력을 참고하세요."),
      h("button", { class: "primary", onclick: () => guard(async () => {
        const r = await api("POST", "/api/hc-confirm");
        watch(r.job_id, info, logBox);
      }) }, "등록 완료"), info, logBox,
      h("h3", {}, "정리"), h("p", { class: "hint" }, "클러스터 구성과 H&C 등록이 끝난 뒤 seed ISO를 VM에서 분리하고 지웁니다. 사이트 암호문구가 들어 있을 수 있습니다. VMware(OVF 속성)는 vCenter의 vApp 옵션에서 암호문구 값을 직접 지우세요."),
      seedBox, h("button", { class: "secondary", onclick: () => guard(() => runCleanupFlow(seedBox, "seed_iso", null)) }, "seed ISO 분리·삭제"));
    const jobs = await api("GET", "/api/jobs?project=current");
    const last = jobs.filter((j) => j.kind === "hc_confirm").pop();
    if (last) watch(last.id, info, logBox);
  },
];

// Follow one job every 2 s: state line and log (waiting_operator is shown as "사람의 확인 필요", not as an error).
const JOB_STATE = { queued: "대기", running: "실행 중", succeeded: "완료", failed: "실패", waiting_operator: "사람의 확인 필요 (12단계에서 H&C 등록 후 [등록 완료])", cancelled: "취소됨" };
function watch(jobId, info, logBox, onEnd) {
  clearInterval(state.timer);
  let offset = 0;
  logBox.textContent = "";
  const tick = async () => {
    try {
      const job = await api("GET", `/api/jobs/${jobId}`);
      info.textContent = `${JOB_STATE[job.state] || job.state} ${job.progress}%`;
      if (job.error) info.textContent += ` - ${job.error.message} → ${job.error.hint}`;
      const lg = await api("GET", `/api/jobs/${jobId}/log?offset=${offset}`);
      offset = lg.offset;
      if (lg.lines.length) { logBox.textContent += lg.lines.join("\n") + "\n"; logBox.scrollTop = logBox.scrollHeight; }
      if (lg.eof) { clearInterval(state.timer); if (onEnd) onEnd(job); }
    } catch (e) { say(e.message, "error", e.hint); clearInterval(state.timer); }
  };
  tick();
  state.timer = setInterval(tick, 2000);
}

// Helpers for the extra screens (loaded after this file, see index.html).
window.BP = { api, h, say, guard, field, findingsTable, state, tools, watch, goStep: (i) => go(i) };

// ---- shell ----------------------------------------------------------------------------------
function setProject(p) { state.project = p; document.getElementById("project-name").textContent = p ? p.name : ""; }
function go(i) { state.step = i; state.tool = null; render(); }
function goTool(id) { state.tool = id; render(); }

async function render() {
  clearInterval(state.timer);
  const nav = document.getElementById("steps");
  nav.replaceChildren(...STEPS.map((t, i) => h("button", { class: !state.tool && i === state.step ? "current" : "", disabled: i > 0 && !state.project, onclick: () => go(i) }, `${i + 1}. ${t}`)),
    h("hr"), ...tools.map((t) => h("button", { class: state.tool === t.id ? "current" : "", disabled: t.needsProject !== false && !state.project, onclick: () => goTool(t.id) }, t.title)));
  const root = document.getElementById("screen");
  const tool = tools.find((t) => t.id === state.tool);
  root.replaceChildren(h("h2", {}, tool ? tool.title : `${state.step + 1}. ${STEPS[state.step]}`));
  document.getElementById("message").replaceChildren();
  await guard(async () => {
    if (state.project) setProject(await api("GET", "/api/project"));
    await (tool ? tool.render(root) : screens[state.step](root));
  });
  document.getElementById("nav-buttons").replaceChildren(
    h("button", { class: "secondary", disabled: !!state.tool || state.step === 0, onclick: () => go(state.step - 1) }, "이전"),
    h("button", { class: "primary", disabled: !!state.tool || state.step === STEPS.length - 1 || !state.project, onclick: () => go(state.step + 1) }, "다음"));
}

(async function start() {
  if (!sessionStorage.getItem("bp-token")) { document.getElementById("no-token").hidden = false; return; }
  document.getElementById("layout").hidden = false;
  try {
    state.catalog = await api("GET", "/api/catalog");
    const app = await api("GET", "/api/app");
    if (app.project_open) setProject(await api("GET", "/api/project"));
  } catch (e) {
    document.getElementById("layout").hidden = true;
    document.getElementById("no-token").hidden = false;
    return;
  }
  render();
})();
