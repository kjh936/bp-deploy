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
- D-12 2026-12-14 [1단계 input] `answer.yaml`에 선택 블록 `options`(`mongo_auth`, `monit`, `snmp_source`, `influxdb`, `sip_alt_port`)와 `site.search_domain`을 둠 — inventory.md의 `bp_options`·`bp_search_domain`에 응답 파일 출처가 없음. `ovf.py`는 `bp.opt.*`·`bp.search_domain`에서 채움.
- D-13 2026-12-14 [1단계 input] 필수 필드 누락·형식 오류도 V-01로 보고 — 설계서에 별도 ID가 없고 계약은 V-01~V-32만 허용.
- D-14 2026-12-14 [1단계 input] V-11은 서로 다른 Sentinel 정확히 3대, V-04는 VIP가 호스트 IP가 아니고 `cluster_cidr` 안인지도 검사 — catalog의 quorum 2 고정.
- D-15 2026-12-14 [1단계 input] `keyfile_b64` = mongod keyfile 텍스트의 base64, keyfile 텍스트 = HKDF 96바이트의 base64 — 한 번 디코드하면 유효한 keyfile.
- D-16 2026-12-14 [1단계 input] `bp_positions`에는 `config-db`, `reporting-db`, `mongo`, `redis`만 둠 — Sentinel·config-server는 위치 개념이 없음.
- D-17 2026-12-14 [1단계 input] OVF 속성에 사이트명·토폴로지·슬롯이 없으므로 `ovf.py`는 `site.name = public_hostname`, 토폴로지는 범주 3 슬롯 키 집합으로 추정, 슬롯이 없으면 `single / aio` — 설계서 속성 표에 해당 키가 없어 새 키를 만들지 않음(OI-28, D-30으로 대체). 마스터 키 입력(사이트명)이 모든 VM에서 같아 지문 비교에는 영향 없음.
- D-18 2026-12-14 [1단계 image] 이미지 빌드 입력 `build.yaml` 스키마(`schema_version`, `bp_version`, `build`, `os_release`, `repo_mode`, `rpms`, `packages`, `optional_rpms`, `font_rpms`, `repo_overrides`)와 검사 ID `IMG-xx`를 정함 — 설계서에 파일 이름만 있음.
- D-19 2026-12-14 [1단계 image] `ovf:transport="com.vmware.guestInfo"`는 `VirtualHardwareSection`에 둠 — OVF 스키마상 위치.
- D-20 2026-12-14 [1단계 image] `dnf update` 뒤 재부팅은 표시 파일 + `bp-image-build` 종료 코드 7(재부팅 필요)로 처리하고 같은 명령을 다시 실행 — local 연결에서는 `ansible.builtin.reboot`를 쓸 수 없음.
- D-21 2026-12-14 [1단계 image] 봉인에서 `/root/.ssh/authorized_keys`, `known_hosts`, NM lease, `ifcfg-*`, persistent-net udev 규칙도 지움(`bp_image_seal_remove_files`·`_globs`) — 빌드용 SSH 키와 NIC 식별 정보가 출고되지 않게.
- D-22 2026-12-14 [1단계 image] `bp.answer_b64`를 OVF 범주 6 "고급"에 선언 — 선언하지 않은 속성은 vCenter가 받지 않음. 설계서 범주는 1~5.
- D-23 2026-12-14 [1단계 image] 이미지 도구를 `tools/` 아래 Python 모듈(`render_ovf`, `ova_pack`, `seed_iso`, `image_naming` 등) + 실행 파일 `export-qcow2`, `export-ova`, `make-seed-iso`로 나눔 — 설계서 본문과 작업 이름이 둘을 따로 부름.
- D-24 2026-12-14 [1단계 image] `repo_mode=offline`이면 내려받은 RPM을 `/opt/bp-repo`(createrepo_c)에 두고 `bp-local.repo`만 켬 [추정] — 설계서는 "로컬 저장소 유지"만 적음.
- D-25 2026-12-14 [1단계 image] 노드 이름 OVF 속성은 `bp.hostname`만 냄 — 설계서 "VMware: OVF 속성" 표의 `bp.node_name`과 "템플릿 사용자 지정 화면" 표의 `bp.hostname`이 다름. `ovf.py`는 둘 다 읽음(OI-29).
- D-26 2026-12-14 [1단계 manager] 아직 구현하지 않은 API는 HTTP 501 `not_implemented` — 계약 오류 표에 없음, 단계별 구현 전 임시 상태.
- D-27 2026-12-14 [1단계 manager] 하이퍼바이저 연결 실패는 HTTP 502 `hypervisor_unreachable`, 지문 확인 전 `inventory`는 409 — 계약에 상태 코드가 없음. 지문 확인 전 로그인 정보를 쓰지 않으려는 안전 쪽 해석.
- D-28 2026-12-14 [1단계 manager] 사이트 암호문구 V-24 위반은 422 `{"error": {"code": "V-24", ...}, "findings": [...]}`, `POST /api/projects`·`/api/hypervisors`는 201 — 계약에 실패 응답·생성 상태 코드가 없음.
- D-29 2026-12-14 [1단계 lead] VRRP `virtual_router_id` 기본값 51을 `catalog/roles.yaml` `roles.vrrp.default_virtual_router_id`로 둠 — OVF 마법사에 입력 칸이 없음(OI-27).
- D-30 2026-12-14 [1단계 lead, qa MED] OVF 범주 2(사이트 공통)에 `bp.site_name`(필수, 모든 VM 같은 값)을 선언 — `site.name`은 Scrypt·HKDF salt이자 응답 파일 필수 필드인데 설계서 OVF 속성 표에 없어, VMware 마법사 경로와 배포 관리자 계산이 달라질 수 있었음. 없으면(옛 OVF) `public_hostname` 소문자로 대체. D-17을 대체.
- D-31 2026-12-14 [1단계 lead, qa MED] 고른 배포 옵션을 VM에 넘기려고 배포 옵션마다 숨김 속성 `bp.option.<topology>.<slot>`(값 "1", `userConfigurable="false"`, `ovf:configuration`=그 옵션)을 선언하고 `ovf.py`가 이것으로 토폴로지·슬롯을 정함 [추정: vCenter가 고른 configuration의 속성만 ovfEnv에 넣는지 T-12로 확인, OI-33]. 없으면 슬롯 키 집합으로 추정. `aio-full`이 `aio`로 바뀌던 문제 해결.
- D-32 2026-12-14 [1단계 lead, qa MED] `single` 모드 호스트는 `rtp`, `screen` 그룹에 항상 들어감 — 설계서 "개발기 1대 올인원"(모든 인프라 역할 + all). 방화벽이 RTP·화면 녹화 포트를 열게 함(T-06).
- D-33 2026-12-14 [1단계 lead, qa MED] 하이퍼바이저 `test`는 지문 신뢰 전에는 인증 없이 지문만 읽음 — 확인하지 않은 상대에게 비밀번호를 보내지 않기 위함(설계서 보안 규칙).
