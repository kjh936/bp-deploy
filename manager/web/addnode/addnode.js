"use strict";
// 증설 (design "운영 중 서버 추가", "이미지 버전 관리와 증설"). N+1 역할(RTP 등)만 추가합니다.
(function () {
  const { api, h, say, guard, field, findingsTable, state } = window.BP;

  async function screen(root) {
    const hvs = await api("GET", "/api/hypervisors");
    const p = state.project;
    const image = h("input", { value: (p.image && p.image.path) || "", placeholder: "증설에 쓸 이미지 경로 (파일 이름에서 BP 버전을 읽습니다)" });
    const rows = h("div");
    const result = h("div"), info = h("p"), logBox = h("pre", { class: "log" });
    const templates = Object.keys(((state.catalog.topologies.topologies || {})[p.topology] || {}).slots || {});
    const entries = [];
    function addRow() {
      const f = {
        slot: h("input", { placeholder: "새 슬롯 이름 예: rtp3" }), template: h("select", {}, templates.map((t) => h("option", { value: t }, t))),
        hostname: h("input", { placeholder: "호스트명" }), ip: h("input", { placeholder: "IP" }),
        hv: h("select", {}, hvs.map((x) => h("option", { value: x.id }, x.id))),
        host: h("input", { placeholder: "물리 호스트/클러스터(VMware)" }), ds: h("input", { placeholder: "데이터스토어/풀" }), net: h("input", { placeholder: "네트워크" }),
      };
      entries.push(f);
      rows.append(h("div", { class: "card" }, Object.entries(f).map(([k, el]) => h("span", {}, el, " "))));
    }
    const body = () => ({
      image_path: image.value.trim() || null,
      servers: entries.map((f) => ({
        slot: f.slot.value.trim(), template: f.template.value, hostname: f.hostname.value.trim(), ip: f.ip.value.trim(), hypervisor_id: f.hv.value,
        placement: { host: f.host.value || null, cluster: f.host.value || null, datastore: f.ds.value || null, pool: f.ds.value || null, network: f.net.value || null },
      })),
    });
    // 증설 포기 (D-80): 끝나지 않은 새 서버를 컨트롤러의 증설 대상에서 뺍니다. VM은 지우지 않습니다.
    const abandonSlot = h("input", { placeholder: "포기할 새 서버의 슬롯 이름 예: rtp3" });
    const abandonBox = h("div", { class: "card" },
      h("p", { class: "hint" }, "증설이 중간에 멈춰 이 서버를 쓰지 않기로 했다면 여기서 포기합니다. 컨트롤러의 증설 대상에서 빼고 이 프로젝트의 서버 목록에서 지웁니다. 이미 클러스터에 들어간 서버는 포기할 수 없습니다. 만들어 둔 VM은 10단계의 [실패한 VM만 다시 만들기]에서 목록을 확인하고 지웁니다."),
      field("슬롯", abandonSlot), " ",
      h("button", { class: "secondary", onclick: () => guard(async () => {
        const slot = abandonSlot.value.trim();
        if (!slot) { say("포기할 슬롯 이름을 입력하세요."); return; }
        if (!confirm(`${slot}의 증설을 포기합니다. 컨트롤러의 증설 대상 목록에서 빠지고 이 프로젝트의 서버 목록에서 지워집니다. VM은 지우지 않습니다. 계속합니까?`)) return;
        const r = await api("POST", "/api/add-node/abandon", { slot });
        say(`${r.hostname}의 증설을 포기했습니다. 만들어 둔 VM은 10단계에서 [실패한 VM만 다시 만들기]로 지우세요.`);
      }) }, "증설 포기"));
    addRow();
    root.append(
      h("p", { class: "hint" }, "운영 중인 클러스터에 RTP 같은 서버를 더합니다. DB·Mongo·Redis·Config Server처럼 짝이 있는 역할은 증설할 수 없습니다(V-27). 컨트롤러의 cluster-release.json과 이미지의 BP 버전이 다르면 멈춥니다(V-32)."),
      field("이미지", image), rows,
      h("button", { class: "secondary", onclick: addRow }, "서버 줄 추가"), " ",
      h("button", { class: "primary", onclick: () => guard(async () => {
        const r = await api("POST", "/api/add-node/check", body());
        result.replaceChildren(
          h("p", {}, r.release ? `클러스터 릴리스: BP ${r.release.bp_version}, 이미지 ${r.release.image_name || "-"}` : "클러스터 릴리스를 읽지 못했습니다."),
          h("p", {}, `선택한 이미지: BP ${r.image.bp_version}, 빌드 ${r.image.build}`),
          findingsTable(r.findings),
          h("p", { class: r.can_add ? "msg-ok" : "msg-error" }, r.can_add ? "증설할 수 있습니다." : "오류가 있거나 암호문구가 없어 증설할 수 없습니다."));
      }) }, "검사"), " ",
      h("button", { class: "primary", onclick: () => guard(async () => {
        if (!confirm("새 VM을 만들고 컨트롤러에서 bp-cluster-join --add-node를 실행합니다. 계속합니까?")) return;
        const r = await api("POST", "/api/add-node", body());
        window.BP.watch(r.job_id, info, logBox);
      }) }, "증설 시작"), result, info, logBox, abandonBox);
  }

  window.BP.tools.push({ id: "addnode", title: "증설", render: screen });
})();
