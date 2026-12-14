# 결정 기록

설계서(`docs/design.md`)와 다르게 하거나, 설계서에 없는 것을 정한 경우 한 줄씩 남깁니다. 형식: `D-xx 날짜 [단계] 결정 — 이유`.

- D-01 2026-12-14 [0단계] (해소) 예시 파일 이름 `answer-ha-min` vs `answer-ha6-lab` 차이는 설계서 개정판에서 `answer-ha6-lab.yaml`, `answer-ha10-min.yaml`로 정리됨.
- D-02 2026-12-14 [0단계] T-01 fixture 위치를 `tests/fixtures/` 대신 `tests/python/fixtures/`로 함 — 설계서 디렉터리 트리와 Makefile 경로 기준으로 통일.
- D-03 2026-12-14 [0단계] firstboot.yml을 `hosts: localhost` 대신 `hosts: bp_self` + `connection: local`로 실행 — inventory의 host_vars와 그룹 멤버십을 그대로 쓰기 위함 (`docs/contracts/inventory.md` 2절).
- D-04 2026-12-14 [0단계] `ansible-secrets.yml` 최상위 키를 `bp_secrets` 하나로 묶음 — 응답 파일 변수와 이름 충돌 방지, no_log 대상 식별.
- D-05 2026-12-14 [0단계] Ansible 실패의 종료 코드는 fail msg 첫 줄 `[E<코드>]` 표시로 콜백에 전달, 없으면 4 — 설계서에 전달 방법이 없어 정함 (`docs/contracts/exit-codes.md` 4절).
- D-06 2026-12-14 [0단계] 0단계 role 디렉터리는 설계서 firstboot.yml에 이름이 있는 16개만 만듦 — cluster-join(`bp_join_*`)·이미지(`bp_image_*`) role은 설계서에 개별 이름이 없어 2단계·1단계 담당이 만듦.
- D-07 2026-12-14 [0단계] `catalog/topologies.yaml`의 짝 관계는 토폴로지별 `cluster` 블록(값 = 슬롯 이름)에만 둠 — 설계서 "짝 관계는 cluster 섹션에만" 원칙을 catalog에도 적용.
- D-08 2026-12-14 [0단계] 배포 관리자 API 목록을 `docs/contracts/manager-api.md`로 새로 정의 — 설계서에 API 목록이 없음. 화면 흐름 12단계, 정리, 증설, 이미지 제작 메뉴에서 뽑음.
- D-09 2026-12-14 [0단계] 저장소는 Windows 폴더(`BP Client`)에서 시작해 GitHub 비공개 저장소로 관리 — CLAUDE.md는 WSL 안쪽 경로를 전제하나 실제 폴더는 OneDrive 아래 Windows 경로였음. WSL로 clone해서 쓰는 것을 권장.
- D-10 2026-12-14 [0단계] 응답 파일이 아닌 환경 검사 결과는 `ENV-` 접두어 ID를 씀(`ENV-AVX`) — 설계서는 F05·검토 화면의 AVX 검사를 WARN으로만 적고 ID가 없음.
- D-11 2026-12-14 [0단계] 배포 관리자 프로젝트 옵션에 `vmware_input`(ovf_properties, seed_iso, guestinfo)을 둠 — 설계서 개정판의 ESXi 단독 입력 경로(seed ISO 또는 guestinfo.bp.*)를 화면에서 고르게 하기 위함.
