"use strict";
// 이미지 제작 메뉴 (design "이미지 제작 메뉴"). The exe only instructs and watches; the build runs on the KVM build server.
// Server text is always inserted with textContent (the h() helper). No build tools, no websocket: 3 s polling.
(function () {
  const { api, h, say, guard, field, findingsTable, state } = window.BP;
  const STEP_NAMES = {
    B10: "OS 설치", B20: "OS 기본", B30: "튜닝", B40: "서드파티", B50: "BP", B60: "고정", B70: "서비스 끔", B80: "봉인", B90: "내보내기",
  };
  const STEP_STATE = { pending: "대기", running: "진행 중", done: "완료", failed: "실패" };
  const ROLE_LABEL = {
    iso: "OL9 ISO", core: "BP core RPM", web: "BP web RPM", users_auth: "Users Auth RPM", list_api: "List API RPM(선택)",
    elasticsearch: "Elasticsearch(선택)", influxdb: "InfluxDB(선택)", ffmpeg: "FFmpeg(선택)", monit: "monit(선택)",
  };

  function card(title, ...kids) { return h("div", { class: "card" }, h("h3", {}, title), ...kids); }
  function checksTable(checks) {
    return h("table", {}, h("tr", {}, ["항목", "결과", "내용"].map((t) => h("th", {}, t))),
      checks.map((c) => h("tr", {}, h("td", {}, c.name), h("td", { class: c.ok ? "msg-ok" : "msg-error" }, c.ok ? "통과" : "문제"), h("td", {}, c.detail))));
  }
  function follow(jobId, info, logBox, onEnd) {
    let offset = 0;
    logBox.textContent = "";
    const tick = async () => {
      try {
        const job = await api("GET", `/api/jobs/${jobId}`);
        info.textContent = `${job.state} ${job.progress}% ${job.step || ""}`;
        if (job.error) info.textContent += ` - ${job.error.message} → ${job.error.hint}`;
        const lg = await api("GET", `/api/jobs/${jobId}/log?offset=${offset}`);
        offset = lg.offset;
        if (lg.lines.length) { logBox.textContent += lg.lines.join("\n") + "\n"; logBox.scrollTop = logBox.scrollHeight; }
        if (lg.eof) { clearInterval(state.timer); if (onEnd) onEnd(job); }
      } catch (e) { say(e.message, "error", e.hint); clearInterval(state.timer); }
    };
    clearInterval(state.timer);
    tick();
    state.timer = setInterval(tick, 3000);
  }

  async function screen(root) {
    const hvs = (await api("GET", "/api/hypervisors")).filter((x) => x.kind === "kvm");
    const hvSel = h("select", {}, hvs.map((x) => h("option", { value: x.id }, `${x.id} (${x.address})`)));
    const serverOut = h("div"), matInfo = h("p"), matLog = h("pre", { class: "log" }), cfgOut = h("pre", { class: "log" });
    const checkOut = h("div"), buildInfo = h("p"), buildBar = h("div"), buildLog = h("pre", { class: "log" });
    const releaseOut = h("div"), outputsOut = h("div");
    let checkOk = false;

    // 1. build server
    root.append(card("1. 빌드 서버",
      h("p", { class: "hint" }, "이미지는 Windows에서 만들 수 없어 KVM 빌드 서버에서 만듭니다. 이 화면은 지시하고 진행만 보여 줍니다."),
      hvs.length ? field("KVM 호스트 (2단계에서 추가·신뢰한 호스트)", hvSel) : h("p", { class: "msg-error" }, "KVM 호스트가 없습니다. 2단계에서 추가하고 지문을 확인하세요."),
      h("button", { class: "primary", disabled: !hvs.length, onclick: () => guard(async () => {
        const r = await api("POST", "/api/imagebuild/server/check", { hypervisor_id: hvSel.value });
        serverOut.replaceChildren(checksTable(r.checks));
      }) }, "사전 점검"), serverOut));

    // 2. materials
    const paths = h("textarea", { rows: "5", placeholder: "한 줄에 파일 하나씩 PC 경로를 적습니다.\n예: D:\\media\\OracleLinux-R9-U6-x86_64-dvd.iso\n    D:\\bp\\servicepattern-core-5.1.0-1.x86_64.rpm", style: "width:100%" });
    root.append(card("2. 재료",
      h("p", { class: "hint" }, "OL9 ISO, BP RPM(core, web, Users Auth, 선택 List API)과 선택 패키지 파일. 이미 같은 파일(SHA-256)이 서버에 있으면 건너뜁니다. 종류는 파일 이름으로 알아내고, 모르면 '종류=경로'로 적으세요(예: list_api=D:\\bp\\list-api.rpm)."),
      field("파일 경로", paths),
      h("button", { class: "primary", onclick: () => guard(async () => {
        const body = { paths: [], files: [] };
        for (const line of paths.value.split("\n").map((x) => x.trim()).filter(Boolean)) {
          const m = line.match(/^([a-z_]+)=(.+)$/);
          if (m && !/^[A-Za-z]$/.test(m[1])) body.files.push({ role: m[1], path: m[2].trim() }); else body.paths.push(line);
        }
        const r = await api("POST", "/api/imagebuild/materials", body);
        follow(r.job_id, matInfo, matLog);
      }) }, "빌드 서버로 올리기"), matInfo, matLog));

    // 3. config
    const ver = h("input", { placeholder: "비우면 core RPM 이름에서 읽음" }), build = h("input", { placeholder: "예: b03" });
    const mode = h("select", {}, [["online", "online (인터넷 저장소)"], ["offline", "offline (올린 RPM으로 로컬 저장소)"]].map(([v, t]) => h("option", { value: v }, t)));
    const pk = Object.fromEntries(["elasticsearch", "influxdb", "ffmpeg", "monit"].map((k) => [k, h("input", { type: "checkbox", style: "min-width:0" })]));
    root.append(card("3. 빌드 설정",
      field("BP 버전", ver), field("빌드 번호", build), field("저장소 모드", mode),
      h("div", {}, h("label", {}, "선택 패키지"), Object.entries(pk).map(([k, el]) => h("label", {}, el, " " + (ROLE_LABEL[k] || k).replace("(선택)", "") + " "))),
      h("button", { class: "primary", onclick: () => guard(async () => {
        const r = await api("PUT", "/api/imagebuild/config", {
          bp_version: ver.value.trim() || null, build: build.value.trim(), repo_mode: mode.value,
          packages: Object.fromEntries(Object.entries(pk).map(([k, el]) => [k, el.checked])),
        });
        cfgOut.textContent = r.build_yaml; say("build.yaml을 만들었습니다. 4단계에서 점검하세요.", "ok");
      }) }, "저장"), cfgOut));

    // 4. check
    const startBtn = h("button", { class: "primary", disabled: true, onclick: () => guard(() => start(false)) }, "제작");
    const resumeBtn = h("button", { class: "secondary", onclick: () => guard(() => start(true)) }, "이어서 하기");
    root.append(card("4. 점검",
      h("button", { class: "primary", onclick: () => guard(async () => {
        const r = await api("POST", "/api/imagebuild/check");
        checkOk = r.ok; startBtn.disabled = !r.ok;
        checkOut.replaceChildren(findingsTable(r.findings), h("p", { class: r.ok ? "msg-ok" : "msg-error" }, r.ok ? "점검 통과: [제작]을 누를 수 있습니다." : "ERROR가 있어 [제작]을 누를 수 없습니다."));
      }) }, "bp-image-build --check"), checkOut));

    // 5. build
    function drawStatus(st) {
      buildBar.replaceChildren(h("table", {}, h("tr", {}, Object.keys(STEP_NAMES).map((s) => h("th", {}, `${s} ${STEP_NAMES[s]}`))),
        h("tr", {}, Object.keys(STEP_NAMES).map((s) => h("td", { class: st.steps[s] === "failed" ? "msg-error" : st.steps[s] === "done" ? "msg-ok" : "" }, STEP_STATE[st.steps[s]] || st.steps[s])))));
      if (st.log_tail && st.log_tail.length && !buildLog.textContent) buildLog.textContent = st.log_tail.join("\n");
      buildInfo.textContent = { not_started: "아직 시작하지 않았습니다.", running: "빌드 서버에서 제작 중입니다. exe를 꺼도 계속됩니다.", done: "제작이 끝났습니다.", failed: "제작이 실패했습니다. 로그를 확인하고 [이어서 하기]를 누르세요.", interrupted: "빌드 서버에서 제작이 중단되었습니다. [이어서 하기]를 누르세요." }[st.state] || st.state;
    }
    async function start(resume) {
      const r = await api("POST", "/api/imagebuild/start", { resume });
      follow(r.job_id, buildInfo, buildLog, () => guard(async () => { drawStatus(await api("GET", "/api/imagebuild/status")); refreshOutputs(); }));
      watchStatus();
    }
    function watchStatus() {
      const t = setInterval(() => guard(async () => {
        if (!document.body.contains(buildBar)) { clearInterval(t); return; }
        const st = await api("GET", "/api/imagebuild/status");
        drawStatus(st);
        if (st.state !== "running") clearInterval(t);
      }), 3000);
    }
    root.append(card("5. 제작 진행", h("div", {}, startBtn, " ", resumeBtn), buildInfo, buildBar, buildLog));

    // 6. release check
    root.append(card("6. 출고 검사",
      h("p", { class: "hint" }, "자동으로 할 수 있는 것만 실행합니다: 봉인 상태(T-13), 서비스 상태, 체크섬. 이미지를 두 번 띄워 비교하는 항목과 VMware 마법사 확인은 사람이 합니다."),
      h("button", { class: "primary", onclick: () => guard(async () => { releaseOut.replaceChildren(checksTable((await api("POST", "/api/imagebuild/release-check")).checks)); }) }, "출고 검사 실행"), releaseOut));

    // 7. outputs
    const folder = h("input", { placeholder: "예: D:\\images" });
    async function refreshOutputs() {
      const outs = await api("GET", "/api/imagebuild/outputs");
      outputsOut.replaceChildren(
        outs.length ? h("table", {}, h("tr", {}, ["이름", "형식", "SHA-256", "크기(MB)", ""].map((t) => h("th", {}, t))),
          outs.map((o) => h("tr", {}, h("td", {}, o.name), h("td", {}, o.format), h("td", {}, (o.sha256 || "").slice(0, 16) + "…"), h("td", {}, (o.size_bytes / 1048576).toFixed(1)),
            h("td", {},
              h("button", { class: "secondary", onclick: () => guard(async () => {
                const r = await api("POST", `/api/imagebuild/outputs/${encodeURIComponent(o.name)}/download`, { folder: folder.value });
                follow(r.job_id, matInfo, matLog);
                say("내려받기를 시작했습니다. 2단계 [재료] 칸의 로그에 진행이 보입니다.", "ok");
              }) }, "PC로 내려받기"), " ",
              h("button", { class: "secondary", onclick: () => guard(async () => {
                const img = await api("POST", `/api/imagebuild/outputs/${encodeURIComponent(o.name)}/register`);
                say(`이미지 보관소에 등록했습니다: ${img.image_name}. 3단계에서 이 이미지로 배포를 시작할 수 있습니다.`, "ok");
              }) }, "이미지 보관소에 등록"))))) : h("p", { class: "hint" }, "아직 결과물이 없습니다."));
    }
    root.append(card("7. 결과물", field("PC 저장 폴더", folder), h("button", { class: "secondary", onclick: () => guard(refreshOutputs) }, "목록 새로 고침"),
      outputsOut, h("button", { class: "primary", onclick: () => window.BP.goStep(2) }, "이 이미지로 배포 시작 (3단계 이미지로 이동)")));

    guard(async () => { drawStatus(await api("GET", "/api/imagebuild/status")); await refreshOutputs(); });
    void checkOk;
  }

  window.BP.tools.push({ id: "imagebuild", title: "이미지 제작", render: screen });
})();
