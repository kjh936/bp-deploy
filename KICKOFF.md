# 단계별 시작 프롬프트 (복사해서 리드 세션에 붙여 넣기)

리드 세션은 저장소 루트에서 `claude --model opus`로 시작합니다. 각 단계가 끝나면 사람이 결과를 확인한 뒤 다음 단계를 시작합니다.

---

## 0단계: 뼈대와 계약 (리드 혼자, 팀 없음)

먼저 Shift+Tab으로 plan 모드로 바꾼 뒤 붙여 넣습니다.

```text
docs/design.md 전체를 읽고 0단계를 진행해 줘. 팀원은 아직 만들지 마.
1) CLAUDE.md "구성 요소" 표대로 디렉터리 뼈대를 만든다(빈 패키지, __init__.py, role 디렉터리, tests/).
2) catalog/roles.yaml, presets.yaml, topologies.yaml을 설계서 표 그대로 작성한다(single/aio, aio-full, ha6-lab, ha10-min, ha16-max, custom).
3) docs/contracts/에 계약 문서 4개를 쓴다:
   - inventory.md: 그룹 이름, host_vars·group_vars 변수 이름과 타입, ansible-secrets.yml 키 목록(사람이 넣는 입력 파일 secrets.input.yaml과 구분)
   - state.md: state/<step>.json, report.json, cluster-release.json, deploy-ledger.json 형식
   - exit-codes.md: 종료 코드 0, 2~8과 BpError 형식
   - manager-api.md: 배포 관리자 로컬 웹 API 목록(경로, 요청, 응답)
4) examples/answer-single.yaml, answer-ha6-lab.yaml, answer-ha10-min.yaml, secrets.input.example.yaml
5) Makefile을 실제 경로에 맞게 다듬고 make check가 빈 상태에서 통과하게 한다.
6) docs/open-items.md에 설계서 "미확정 항목"을 체크리스트로 옮긴다.
계획을 먼저 보여 주고, 승인하면 진행해. 끝나면 커밋하고 계약 문서 4개를 요약해 줘.
```

사람 확인: `docs/contracts/` 4개 파일을 읽고 승인합니다. 이 계약이 이후 모든 팀원의 공통 약속입니다.

---

## 1단계: 입력 도구, 이미지 제작, 배포 관리자 골격 (팀원 3명)

```text
1단계를 에이전트 팀으로 진행해 줘. 팀원은 3명, 이름은 아래와 같이 정해.
- "input" : input-core 에이전트 타입. 설계서 "Sonnet 개발 지시사항" 구현 순서 1~3(model, validate, catalog 로딩, roles, inventory, derive, ovf, inputs, cli, bin/bp-validate) + T-01~T-04.
- "image" : image-pipeline 에이전트 타입. kickstart, image-build.yml, image-seal.yml, bp.ovf.j2(catalog/topologies.yaml에서 렌더링), tools/export-*, tools/make-seed-iso. OVF 렌더링 단위 테스트.
- "manager" : manager-app 에이전트 타입. FastAPI 골격, 토큰 보안, Hypervisor 추상 클래스와 가짜 구현, 12단계 화면 골격(정적 HTML), 프로젝트 파일(.bpproj) 저장·열기, bpdeploy import로 검증 연동. 실제 KVM·VMware 연동은 아직 하지 마.
각 팀원은 자기 담당 디렉터리만 수정하고, catalog나 docs/contracts 변경이 필요하면 너에게 메시지로 요청하게 해.
작업은 팀원당 5~6개로 쪼개서 작업 목록에 올려 줘. 모든 작업이 끝나면 qa-reviewer 에이전트 타입으로 검수 팀원 "qa"를 만들어 1단계 전체를 검수시키고, 지적 사항을 담당자에게 돌려 고치게 해.
너는 직접 구현하지 말고 조율과 계약 관리만 해.
```

완료 기준: `make check` 통과, T-01~T-04 통과, qa 검수 HIGH 0건.

---

## 2단계: Ansible first-boot·cluster-join, 배포 관리자 KVM (팀원 3명)

```text
2단계를 에이전트 팀으로 진행해 줘. 팀원 3명:
- "firstboot" : ansible-firstboot 타입. firstboot.yml과 role F10~F90, role별 molecule, T-19(두 번 실행 changed 0).
- "cluster" : ansible-cluster 타입. ansible.cfg, bp_state 콜백(T-05), cluster-join.yml J00~J90, 컬렉션 오프라인 번들 스크립트.
- "manager" : manager-app 타입. KVM 실제 연동(paramiko: 연결 확인, 이미지 업로드, 디스크·seed ISO·virt-install), 배포 진행 화면, VM 상태 폴링(bp-status --json), cluster-join 실행·로그 스트리밍, 물리 호스트 배치 경고(V-31), deploy-ledger.
firstboot와 cluster는 docs/contracts/inventory.md 변수만 쓰게 해. 끝나면 "qa" 검수 팀원으로 검수하고 고치게 해.
마지막에 docs/lab-tests.md에 사람이 랩에서 돌릴 T-06(single), T-13(봉인) 절차를 남겨 줘.
```

사람 확인: KVM 랩에서 이미지 1개를 만들고 T-13, T-06을 실행해 결과(로그, report.json)를 리드 세션에 붙여 넣습니다. 실패하면 리드에게 원인 분석과 수정을 맡깁니다.

---

## 3단계: VMware, 이미지 제작 메뉴, 증설, 실패 정리, 문서 (팀원 3~4명)

```text
3단계를 에이전트 팀으로 진행해 줘. 팀원:
- "manager" : manager-app 타입. VMware 연동(pyVmomi ImportVApp, OVF 속성 전달, 사양·데이터 디스크, DRS anti-affinity 선택 기능), 이미지 제작 메뉴, 배포 실패 정리 3가지, 증설 화면과 V-32, PyInstaller spec.
- "cluster" : ansible-cluster 타입. add-node.yml, cluster-release.json 기록과 bp-deploy record-release, 대규모 처리(J00 병렬, J50 RTP 2대씩 재시작).
- "input" : input-core 타입. schema v2 clusters[], ha16-max, V-27~V-32, bp-deploy-client --ovftool-batch, cleanup --ledger.
- "docs" : docs-writer 타입. README.md, docs/operator-guide.md(현장 설치 절차, 실패 시 할 일), docs/lab-tests.md 갱신.
끝나면 "qa" 검수 팀원으로 전체 검수하고 고치게 해.
```

사람 확인: Windows PC에서 exe 빌드, 랩에서 T-07(ha6-lab), T-12(vCenter), T-20~T-25 실행.
