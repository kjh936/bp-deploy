# 계약: 배포 관리자 로컬 웹 API

상태: 0단계 초안 (리드 작성, 사람 승인 대기)
기준: `docs/design.md` "배포 관리자 (bp-deploy-manager, Windows exe)" 장 전체

설계서에는 API 목록이 없습니다. 이 문서는 설계서의 **12단계 화면 흐름**, 배포 실패 시 정리, 증설, 이미지 제작 메뉴에서 필요한 동작을 API로 옮긴 것입니다. 화면(`manager/web/`)과 서버(`manager/api/`)는 이 문서만 보고 따로 만들 수 있어야 합니다.

## 1. 공통

**접속과 보안** (T-22)

- 서버는 `127.0.0.1`의 빈 포트에만 엽니다. exe가 실행마다 32바이트 임의 토큰을 만들고 `http://127.0.0.1:<port>/?token=<토큰>`으로 기본 브라우저를 엽니다.
- 화면은 토큰을 `sessionStorage`에 두고 모든 `/api/*` 요청에 `X-BP-Token: <토큰>` 헤더로 보냅니다.
- 서버 검사: 토큰이 없거나 다르면 `401`. `Host` 헤더가 `127.0.0.1:<port>` 또는 `localhost:<port>`가 아니면 `403`(DNS rebinding 방지). `Origin`이 있으면 같은 주소여야 함.
- 정적 파일(`/`, `/static/*`)은 토큰 없이 받을 수 있지만, 화면은 토큰이 없으면 "exe가 연 주소로 다시 접속하세요"만 보여 줍니다.

**형식**

- 요청·응답 모두 `application/json; charset=utf-8`. 파일 업로드만 `multipart/form-data`.
- 시각은 ISO 8601(오프셋 포함). 화면 문구용 문자열은 한국어.
- **응답에 비밀값을 넣지 않습니다.** 비밀번호·암호문구 필드는 요청에만 있고, 응답에는 `"password_set": true` 같은 여부만 돌려줍니다.

**오류 응답**

```json
{"error": {"code": "hypervisor_unreachable", "message": "10.0.0.5:22에 연결하지 못했습니다.", "hint": "주소와 방화벽을 확인하세요."}}
```

| HTTP | 언제 |
| --- | --- |
| 400 | 요청 형식 오류 |
| 401 / 403 | 토큰 / Host·Origin 검사 실패 |
| 404 | 없는 프로젝트·하이퍼바이저·작업 |
| 409 | 상태 충돌(같은 종류 작업이 이미 실행 중, cluster-join 시작 뒤 전체 정리 요청, 프로젝트를 열지 않음) |
| 422 | 검증 ERROR가 있어 진행 불가(배포, 이미지 제작). 본문에 `findings` 포함 |
| 500 | 내부 오류 (메시지는 일반 문구, 자세한 내용은 로그) |

**긴 작업(Job)**

이미지 업로드, 배포, cluster-join, 정리, 이미지 제작처럼 오래 걸리는 요청은 바로 `202 {"job_id": "..."}`를 돌려주고 백그라운드로 실행합니다. 화면은 2초 간격으로 조회합니다(웹소켓 없음).

```json
{
  "id": "job-20261214-130401-a1b2",
  "kind": "deploy",
  "state": "running",
  "progress": 42,
  "step": "bp-db1: F45 mariadb",
  "started": "2026-12-14T13:04:01+09:00",
  "finished": null,
  "error": null,
  "result": null
}
```

- `kind`: `image_register` \| `image_upload` \| `deploy` \| `vm_retry` \| `cluster_join` \| `hc_confirm` \| `cleanup` \| `add_node` \| `imagebuild_upload` \| `imagebuild_run`
- `state`: `queued` \| `running` \| `succeeded` \| `failed` \| `waiting_operator` \| `cancelled`
- `error`: `{"code", "message", "hint", "exit_code"}` (`exit_code`는 VM 쪽 종료 코드가 있을 때, `exit-codes.md`)
- 작업 상태는 `<프로젝트 폴더>/jobs/<id>.json`에 저장해 exe를 다시 켜도 이어서 봅니다.

| 메서드 | 경로 | 응답 |
| --- | --- | --- |
| GET | `/api/jobs?project=current` | Job 목록 |
| GET | `/api/jobs/{id}` | Job |
| GET | `/api/jobs/{id}/log?offset=<n>` | `{"offset": n2, "lines": [str], "eof": bool}`. 실시간 로그(비밀값 가림) |
| POST | `/api/jobs/{id}/cancel` | 202. 취소 가능한 작업만(업로드). 나머지는 409 |

## 2. 앱

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| GET | `/api/app` | | `{"version", "bpdeploy_version", "log_dir", "project_open": bool}` |
| POST | `/api/app/shutdown` | | 202. 실행 중 작업이 있으면 409 |
| GET | `/api/catalog` | | `catalog/topologies.yaml`, `presets.yaml`을 JSON으로 (화면 4·5단계용) |

## 3. 화면별 API

### 1 프로젝트

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| POST | `/api/projects` | `{"name", "folder"}` | Project (새 `.bpproj` 생성) |
| POST | `/api/projects/open` | `{"path": "C:\\...\\acme.bpproj"}` | Project |
| GET | `/api/project` | | Project (열린 프로젝트) |
| PUT | `/api/project` | Project 일부 | Project (저장) |
| POST | `/api/project/import-sheet` | multipart `file`(CSV) | `{"project": Project, "findings": [...]}`. 비밀번호 열은 읽지 않음 |
| GET | `/api/project/export/{kind}` | `kind`: `answer`(answer.yaml), `sheet`(CSV), `ovftool`(명령 줄), `virt-install`(예시) | 파일 내려받기. 비밀값 없음 |

**Project** (= `.bpproj` 내용, 비밀값 없음)

```json
{
  "schema_version": 1,
  "name": "acme-seoul",
  "site_name": "acme-seoul",
  "path": "C:\\Users\\me\\bp\\acme-seoul.bpproj",
  "hypervisors": [{"id": "kvm-01", "kind": "kvm", "address": "10.0.0.5", "port": 22, "username": "deploy", "trusted_fingerprint": "SHA256:..."}],
  "image": {"id": "img-...", "path": "D:\\images\\bp-5.x.y-ol9.6-b03.qcow2"},
  "topology": "ha6-lab",
  "servers": [ "Server (5단계)" ],
  "common": { "Common (6단계)" },
  "options": { "Options (8단계)" },
  "passphrase_set": false
}
```

`.bpproj`에 하이퍼바이저 비밀번호와 암호문구를 쓰지 않습니다. `passphrase_set`은 현재 실행 중 메모리에 값이 있는지만 나타내고 파일에는 항상 false로 씁니다.

### 2 하이퍼바이저

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| GET | `/api/hypervisors` | | `[Hypervisor]` (`password_set` 포함, 비밀번호 없음) |
| POST | `/api/hypervisors` | `{"kind": "kvm"\|"esxi"\|"vcenter", "address", "port", "username", "password"}` | Hypervisor. 비밀번호는 메모리에만 |
| PUT | `/api/hypervisors/{id}` | 같은 형식 | Hypervisor |
| DELETE | `/api/hypervisors/{id}` | | 204 |
| POST | `/api/hypervisors/{id}/test` | | `{"ok", "fingerprint", "fingerprint_kind": "ssh"\|"x509", "trusted": bool, "info": {"version", "free_disk_gb", "free_memory_gb"}}` |
| POST | `/api/hypervisors/{id}/trust` | `{"fingerprint"}` | Hypervisor. 처음 접속 때 사람이 지문을 확인한 뒤 호출 |
| GET | `/api/hypervisors/{id}/inventory` | | `{"hosts": [...], "clusters": [...], "datastores": [{"name", "free_gb"}], "networks": [...], "pools": [...]}` (KVM은 pools·networks, VMware는 `datacenters`, `pools` 키도 있음) |

`trusted`가 false인 하이퍼바이저로는 업로드·배포를 하지 않습니다(409).

`test`는 지문을 신뢰하기 전(`trusted_fingerprint` 없음 또는 다름)에는 **로그인하지 않고** SSH 호스트 키·TLS 인증서 지문만 읽어 `{"ok": true, "fingerprint", "fingerprint_kind", "trusted": false, "info": null}`을 돌려줍니다. 계정 정보는 `trust` 뒤의 `test`에서만 씁니다(설계서 보안 규칙, D-33).

`test`의 `info`에는 `"standalone_esxi": bool`과 `"cpu_avx": bool | null`도 넣습니다. ESXi 단독(vCenter 없음)은 OVF 속성을 VM에 전달하지 않으므로, 이 하이퍼바이저에 놓이는 VM은 `vmware_input`(6단계)에 따라 seed ISO 또는 `guestinfo.bp.*` extraConfig로 입력을 넘깁니다.

### 3 이미지

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| GET | `/api/images` | | `[Image]` |
| POST | `/api/images/register` | `{"path"}` | 202 Job(`image_register`): SHA-256 계산, `.sha256` 파일과 비교, 이름에서 BP 버전·빌드 읽기 |
| POST | `/api/images/{id}/upload` | `{"hypervisor_id", "target": "pool 또는 datastore"}` | 202 Job(`image_upload`). 같은 체크섬이 있으면 즉시 `succeeded`(건너뜀) |

**Image**: `{"id", "path", "format": "qcow2"\|"ova", "image_name", "bp_version", "build", "sha256", "size_bytes", "verified": bool, "uploads": [{"hypervisor_id", "target", "state"}]}`

### 4 토폴로지

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| PUT | `/api/project/topology` | `{"topology": "single"\|"ha6-lab"\|"ha10-min"\|"ha16-max"\|"custom", "single_slot": "aio"\|"aio-full"}` | Project. `servers`를 슬롯 목록으로 새로 만듦(기존 입력은 같은 슬롯이면 유지) |

### 5 서버별 설정

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| PUT | `/api/project/servers` | `[Server]` | `{"project": Project, "findings": [...]}` (V-26 사양, V-31 물리 호스트 배치 경고 포함) |

**Server**: `{"slot", "hostname", "ip", "hypervisor_id", "placement": {"host", "cluster", "datastore", "pool", "network"}, "vcpu", "memory_gb", "data_disk_gb", "full_copy": bool, "template": str | null}`. `template`은 증설 전용으로, 따라 할 카탈로그 슬롯입니다(예 `"rtp1"`, 기본값은 슬롯 이름의 숫자를 뗀 뒤 `1`). 사양 기본값은 `catalog/topologies.yaml` `sizes`.

### 6 공통 네트워크·시간 / 7 보안 / 8 선택 기능

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| PUT | `/api/project/common` | `{"prefix", "gateway", "dns": [..], "ntp": [..], "timezone", "domain", "search_domain", "cluster_cidr", "vip": {"address", "virtual_router_id"} \| null, "public_hostname"}` | Project |
| PUT | `/api/session/passphrase` | `{"passphrase", "confirm"}` | `{"passphrase_set": true, "site_fingerprint"}`. 메모리에만 보관, V-24 검사 |
| DELETE | `/api/session/passphrase` | | 204 |
| PUT | `/api/project/options` | `{"elastic": bool, "monit": bool, "mongo_auth": bool, "snmp_source": str \| null, "drs_anti_affinity": bool, "vmware_input": "ovf_properties"\|"seed_iso"\|"guestinfo"}` | Project |

`vmware_input` 기본값: vCenter는 `ovf_properties`, ESXi 단독은 `seed_iso`. ESXi 단독에서 `ovf_properties`를 고르면 422. KVM은 항상 seed ISO.

### 9 검토

| 메서드 | 경로 | 응답 |
| --- | --- | --- |
| POST | `/api/validate` | `exit-codes.md` 5절 형식 + `{"resources": [{"hypervisor_id", "enough": bool, "cpu_avx": bool \| null, "need": {...}, "free": {...}}], "vms": [{"slot", "hostname", "ip", "vcpu", "memory_gb", "disks_gb"}], "can_deploy": bool}`. AVX가 없는 호스트는 `ENV-AVX` WARN |

`can_deploy`는 ERROR 0건, 암호문구 설정, 모든 하이퍼바이저 `trusted`일 때만 true입니다.

### 10 배포 진행

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| POST | `/api/deploy` | | 202 Job(`deploy`). `can_deploy`가 false면 422 |
| GET | `/api/deploy/status` | | `{"deploy_id", "cluster_join_started", "vms": [VmStatus]}` |
| POST | `/api/deploy/vms/{slot}/retry` | | 202 Job(`vm_retry`): 실패 단계부터 이어서 하기 |
| GET | `/api/deploy/ledger` | | `deploy-ledger.json` 내용 (`state.md` 6절) |
| POST | `/api/deploy/cleanup/preview` | `{"mode": "recreate_vm"\|"all"\|"seed_iso", "slot": str \| null}` | `{"confirm_id", "resources": [ledger 항목]}`. 지울 목록 |
| POST | `/api/deploy/cleanup` | `{"confirm_id"}` | 202 Job(`cleanup`). preview로 받은 목록만 지움. `cluster_join_started`면 `mode: all`은 409, `recreate_vm`은 증설 도중 실패한 새 VM(`added_by: add_node`, `add_node_done` 아님)만 허용하고 그 밖은 409 `join_started` |

**VmStatus**: `{"slot", "hostname", "stage": "pending"\|"disk"\|"power_on"\|"firstboot"\|"done"\|"failed", "firstboot": bp-status --json 출력 | null, "error": {...} | null}`. 단계 상태는 `state.md` 3절 `bp-status --json`을 SSH로 읽어 채웁니다. first-boot 전에는 하이퍼바이저 정보(KVM `virsh domifaddr`, VMware Tools 상태)로 `stage`만 채웁니다.

"이어서 하기"(기본)는 `retry`, "실패한 VM만 다시 만들기"는 `cleanup` `mode: recreate_vm` 후 `deploy`, "이번 배포 전체 정리"는 `mode: all`입니다. 모든 삭제는 preview → 사람 확인 → cleanup 순서를 거칩니다.

- `seed_iso`: cluster-join이 시작된 뒤에만 허용(아니면 409 `join_not_done`). ledger의 seed_iso만 목록에 나오고, 확인 후 VM의 CD-ROM에서 분리하고 파일을 지웁니다(VM은 그대로). confirm_id는 한 번만 쓸 수 있고, preview 없이 `POST /api/deploy/cleanup`을 부르면 409 `confirm_required`입니다. 이름이 같아도 ledger에 없는 VM은 지우지 않습니다.
- `POST /api/deploy/vms/{slot}/retry`: 시작 못 한 VM이면 생성부터, first-boot가 실패했으면 실패 단계부터 F90까지 `bp-firstboot --rerun`(`--force` 없음). 만들다 만 자원이 남아 있으면 409 `partial_resources`, 다시 할 실패가 없으면 409 `nothing_to_retry`, cluster-join 시작 뒤에는 409.
- `POST /api/deploy`는 ledger에 일부 슬롯만 자원이 남아 있으면(다시 만들기 뒤) 자원이 없는 슬롯만 만듭니다. KVM과 VMware를 한 배포에 섞으면 422 `mixed_hypervisors`.

### 11 클러스터 구성 / 12 H&C 등록

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| POST | `/api/cluster-join` | `{"from_step": str \| null}` | 202 Job(`cluster_join`). 모든 VM `done`이 아니면 409. 시작하면 ledger `cluster_join_started: true`. J70에서 Job `state: waiting_operator` |
| GET | `/api/hc-checklist` | | `{"markdown": str, "hosts": [{"name", "components": [..], "disable": bool}], "by_component": {"SIP Processor": ["h7", "h8"]}}` |
| GET | `/api/hc-checklist/file` | | `hc-checklist.md` 내려받기 |
| POST | `/api/hc-confirm` | | 202 Job(`hc_confirm`): 컨트롤러에서 `bp-cluster-join --confirm hc` (J80, J90) |

## 4. 증설

| 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- |
| POST | `/api/add-node/check` | `{"image_id": str \| null, "image_path": str \| null, "servers": [Server]}` | 검증 결과(V-27, V-31, V-32 포함) + `release`(컨트롤러 `cluster-release.json` 또는 null), `image`(`{bp_version, os_release, build, image_name}`), `servers`(template·사양을 채운 목록), `can_add`. `image_path`가 있으면 그 파일, 없으면 `image_id`(프로젝트의 현재 이미지) |
| POST | `/api/add-node` | check와 같음 | 202 Job(`add_node`). ERROR가 있으면 422 |

작업 순서: 새 VM 생성 → first-boot 대기 → 컨트롤러에 `/etc/bp-deploy/answer.add-node.yaml`, `placement.add-node.yaml` 업로드 → `bp-cluster-join --add-node <이름>... --answer ... --placement ...`.

## 5. 이미지 제작 메뉴 (`manager/imagebuild.py`, 화면 `manager/web/imagebuild/`)

| 순서 | 메서드 | 경로 | 요청 | 응답 |
| --- | --- | --- | --- | --- |
| 1 | POST | `/api/imagebuild/server/check` | `{"hypervisor_id"}` | `{"checks": [{"name": "kvm"\|"virt-install"\|"virt-sysprep"\|"qemu-img"\|"xorriso"\|"disk_free"\|"repo"\|"packer"\|"tools", "ok", "detail"}]}` |
| 2 | POST | `/api/imagebuild/materials` | `{"paths": [..]}` 또는 `{"files": [{"role": "iso\|core\|web\|users_auth\|list_api\|elasticsearch\|influxdb\|ffmpeg\|monit", "path"}]}` (PC 경로) | 202 Job(`imagebuild_upload`). SHA-256 확인, 이미 있으면 건너뜀 |
| 3 | PUT | `/api/imagebuild/config` | `{"bp_version", "packages": {"elasticsearch", "influxdb", "ffmpeg", "monit"}, "repo_mode": "online"\|"offline", "build": "b03", "os_release": str (선택)}`. `bp_version`을 비우면 core RPM 이름에서 읽음 | `{"build_yaml": str}` (빌드 서버에 올릴 `build.yaml` 미리보기) |
| 4 | POST | `/api/imagebuild/check` | | `{"ok", ...}` + `bp-image-build --check --json` 결과(`exit-codes.md` 5절 형식) |
| 5 | POST | `/api/imagebuild/start` | `{"resume": bool}` | 202 Job(`imagebuild_run`). 빌드 서버에서 `systemd-run`으로 실행, exe를 꺼도 계속. 이미 빌드 중이면 `resume: true`는 감시에 다시 붙고 `false`는 409 `build_running` |
| 5 | GET | `/api/imagebuild/status` | | `{"job_id", "steps": {"B10": "pending\|running\|done\|failed", ...}, "current_step", "state": "not_started\|running\|done\|failed\|interrupted", "exit_code", "log_tail": [..]}` |
| 6 | POST | `/api/imagebuild/release-check` | | `{"checks": [{"name": "T-13"\|"services"\|"checksum", "ok", "detail"}]}` |
| 7 | GET | `/api/imagebuild/outputs` | | `[{"name", "format", "sha256", "size_bytes"}]` |
| 7 | POST | `/api/imagebuild/outputs/{name}/download` | `{"folder"}` | 202 Job(`image_upload` 반대 방향) |
| 7 | POST | `/api/imagebuild/outputs/{name}/register` | | Image (이미지 보관소에 등록, 프로젝트의 현재 이미지로 설정). 먼저 내려받지 않았으면 409 `not_downloaded` |

## 6. 로그

- 위치: `%LOCALAPPDATA%\bp-deploy-manager\logs\manager.log` (일자별 회전).
- 요청 본문은 기록하지 않습니다. 비밀번호·암호문구·토큰은 어떤 로그에도 남기지 않습니다.
