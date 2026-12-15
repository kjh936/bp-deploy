# 계약: 상태 파일 형식

상태: 0단계 초안 (리드 작성, 사람 승인 대기)
기준: `docs/design.md` "디렉터리 구조와 산출물"(런타임 경로), "멱등성", "로깅", "이미지 버전 관리와 증설", "배포 실패 시 정리", "골든 이미지 제작"(B70)

## 공통 규칙

- 모든 파일은 UTF-8 JSON, 최상위에 `schema_version: 1`을 둡니다. 모르는 키는 읽는 쪽이 무시합니다(추가는 하위 호환, 삭제·이름 변경은 리드 승인).
- 시각은 ISO 8601, 시간대 오프셋 포함(`2026-12-14T13:05:22+09:00`). 시간은 초 단위 숫자(`duration_s`, 소수 1자리).
- **비밀값을 넣지 않습니다.** 오류 메시지에 비밀값이 섞일 수 있는 곳은 쓰는 쪽이 `***`로 가립니다(T-05).
- 쓰는 쪽은 임시 파일에 쓴 뒤 `rename`으로 바꿔 반쯤 쓰인 파일이 보이지 않게 합니다.

| 파일 | 위치 | 쓰는 쪽 | 읽는 쪽 |
| --- | --- | --- | --- |
| 단계 상태 | VM `/var/lib/bp-deploy/state/<step>.json` | `bp_state` 콜백, F00·F05는 Python | `bp-status`, J00, 진입점 |
| 실행 요약 | VM `/var/lib/bp-deploy/report.json` | `bp_state` 콜백 | `bp-status`, 배포 관리자 |
| `bp-status --json` 출력 | 표준 출력 | `bin/bp-status` | 배포 관리자 (SSH) |
| 클러스터 릴리스 | 컨트롤러 `/etc/bp-deploy/cluster-release.json` | J90, `bp-deploy record-release` | `--add-node`, 배포 관리자 증설 (V-32) |
| 이미지 릴리스 | VM `/etc/bp-image-release` | 이미지 제작 B70 | F05(V-21), J90, V-32 |
| 배포 기록 | PC 프로젝트 폴더 `deploy-ledger.json` | 배포 관리자 | 배포 관리자, `bp-deploy-client cleanup --ledger` |

## 1. `state/<step>.json`

단계(태그) 하나에 파일 하나입니다. `<step>`은 단계 ID(`F00`~`F90`, `J00`~`J90`)입니다.

```json
{
  "schema_version": 1,
  "step": "F45",
  "name": "mariadb",
  "playbook": "firstboot",
  "status": "done",
  "input_hash": "sha256:9f2c...",
  "started": "2026-12-14T13:05:10+09:00",
  "finished": "2026-12-14T13:05:52+09:00",
  "duration_s": 42.0,
  "attempts": 1,
  "changed": 7,
  "warnings": [],
  "error": null,
  "log": "/var/log/bp-deploy/firstboot.log"
}
```

| 키 | 타입 | 뜻 |
| --- | --- | --- |
| `step` | str | 단계 ID |
| `name` | str | 설계서 단계 이름(`inputs`, `validate`, `identity`, … `finalize`, `preflight`, … `hc-checklist`) |
| `playbook` | str | `firstboot` \| `cluster-join` \| `add-node` |
| `status` | str | `pending` \| `running` \| `done` \| `failed` \| `skipped` \| `waiting_operator` |
| `input_hash` | str | 이 단계 시작 때의 `answer.yaml` 정규화본 + `node_name`의 SHA-256. **기록용이며 건너뛰기 판단에 쓰지 않음** (설계서: 해시로 건너뛰는 로직 없음) |
| `started` / `finished` | str \| null | |
| `duration_s` | number \| null | |
| `attempts` | int | 이 단계가 실행된 횟수(재실행마다 +1) |
| `changed` | int | 마지막 실행의 changed task 수 (T-19 확인용) |
| `warnings` | list | `{"code": "V-14", "message": "..."}` |
| `error` | object \| null | `{"exit_code": 4, "message": "...", "hint": "..."}` (`docs/contracts/exit-codes.md`) |
| `log` | str | 사람이 읽는 로그 경로 |

- `skipped`: `when` 조건으로 역할이 없어 role 전체가 건너뛰어진 경우(예: RTP 호스트의 F45).
- `waiting_operator`: J70 전용. 종료 코드 7.
- J00은 다른 노드의 `state/F90.json`이 `status: done`인지 SSH로 읽어 확인합니다.
- 단계 파일은 그 단계가 **시작될 때** 처음 생깁니다. single의 `bp-cluster-join-local.service`는 `ConditionPathExists=!/var/lib/bp-deploy/state/J90.json`으로 이미 끝난 클러스터 구성을 다시 돌리지 않으므로, J90 파일은 J90이 실제로 시작될 때만 만듭니다(미리 `pending`으로 만들지 않음).
- `bp-deploy purge-secrets` 같은 관리 명령은 단계 파일을 만들지 않습니다.

## 2. `report.json`

마지막 실행 하나의 요약입니다. 실행마다 덮어씁니다.

```json
{
  "schema_version": 1,
  "tool_version": "0.1.0",
  "phase": "firstboot",
  "node_name": "bp-db1",
  "site_name": "acme-seoul",
  "cluster_name": "default",
  "site_fingerprint": "3fa91c0d",
  "result": "success",
  "exit_code": 0,
  "started": "2026-12-14T13:04:01+09:00",
  "finished": "2026-12-14T13:11:40+09:00",
  "duration_s": 459.3,
  "image": {"bp_version": "5.x.y", "image_name": "bp-5.x.y-ol9.6-b03", "build": "b03"},
  "steps": [
    {"step": "F00", "name": "inputs", "status": "done", "duration_s": 1.2, "changed": 0}
  ],
  "warnings": [{"code": "V-16", "step": "F05", "message": "..."}],
  "failed_step": null,
  "error": null,
  "log": "/var/log/bp-deploy/firstboot.log",
  "next_action": null
}
```

| 키 | 타입 | 뜻 |
| --- | --- | --- |
| `phase` | str | `firstboot` \| `cluster-join` \| `add-node` \| `validate` |
| `result` | str | `success` \| `failed` \| `waiting_operator` |
| `exit_code` | int | `exit-codes.md`의 값 |
| `image` | object | `/etc/bp-image-release`에서 읽은 값 (없으면 null) |
| `steps` | list | 이번 실행에서 다룬 단계, 실행 순서 |
| `failed_step` | str \| null | 실패한 단계 ID |
| `error` | object \| null | `{"exit_code", "message", "hint"}` |
| `next_action` | str \| null | 콘솔과 `/etc/issue`에 보일 다음 할 일(한국어) |

## 3. `bp-status --json` 출력

배포 관리자가 SSH로 실행해 읽습니다. `state/*.json`과 `report.json`을 모아 한 번에 돌려줍니다.

```json
{
  "schema_version": 1,
  "node_name": "bp-db1",
  "site_fingerprint": "3fa91c0d",
  "phase": "firstboot",
  "overall": "running",
  "current_step": "F45",
  "steps": {"F00": "done", "F05": "done", "F45": "running", "F50": "pending"},
  "exit_code": null,
  "report": { "...": "report.json 내용 그대로, 없으면 null" }
}
```

`overall`: `not_started` \| `running` \| `done` \| `failed` \| `waiting_operator`.

## 4. `cluster-release.json`

```json
{
  "schema_version": 1,
  "cluster_name": "default",
  "site_name": "acme-seoul",
  "bp_version": "5.x.y",
  "image_name": "bp-5.x.y-ol9.6-b03",
  "image_build": "b03",
  "os_release": "9.6",
  "recorded_at": "2026-12-14T14:02:11+09:00",
  "recorded_by": "cluster-join",
  "history": [
    {"bp_version": "5.x.y", "image_name": "bp-5.x.y-ol9.6-b03", "recorded_at": "...", "recorded_by": "cluster-join"}
  ]
}
```

- `recorded_by`: `cluster-join` (J90) \| `record-release` (업그레이드 후 수동 갱신, `bp-deploy record-release`). 두 경로 모두 같은 파일을 쓰고 `history`에 이어 붙입니다. 버전과 이미지 이름이 같으면 `record-release`는 아무것도 바꾸지 않습니다.
- V-32: 증설 이미지의 `bp_version`이 다르면 ERROR, `image_build`만 다르면 WARN.

## 5. `/etc/bp-image-release`

이미지 제작 B70이 씁니다. 이미지 이름은 `bp-<BP버전>-ol<OS 부버전>-b<빌드번호>`.

```json
{
  "schema_version": 1,
  "image_name": "bp-5.x.y-ol9.6-b03",
  "bp_version": "5.x.y",
  "os_release": "9.6",
  "build": "b03",
  "built_at": "2026-12-14T10:00:00+09:00",
  "tool_version": "0.1.0",
  "repo_mode": "offline",
  "rpms": {"servicepattern-core": "5.x.y-1", "MariaDB-server": "10.6.x"}
}
```

## 6. `deploy-ledger.json` (배포 관리자, PC 프로젝트 폴더)

배포 관리자가 **자기가 만든 자원만** 하나씩 기록합니다. 정리(삭제)는 이 목록에 있는 자원만 대상입니다.

```json
{
  "schema_version": 1,
  "project": "acme-seoul",
  "deploy_id": "20261214-130401-a1b2",
  "created": "2026-12-14T13:04:01+09:00",
  "cluster_join_started": false,
  "resources": [
    {
      "id": "r-0001",
      "kind": "vm",
      "hypervisor_id": "kvm-01",
      "name": "bp-db1",
      "ref": "domain uuid 또는 vSphere moref (vm-123)",
      "location": "pool:default / datastore1",
      "slot": "db1",
      "created_at": "2026-12-14T13:05:00+09:00",
      "state": "created",
      "added_by": "deploy"
    }
  ]
}
```

| 키 | 타입 | 뜻 |
| --- | --- | --- |
| `kind` | str | `vm` \| `disk` \| `seed_iso` \| `image` \| `drs_rule` |
| `ref` | str | 하이퍼바이저가 준 고유 ID. **삭제는 이름이 아니라 `ref`로 대상을 찾습니다**(이름이 같은 남의 VM 보호, T-23) |
| `state` | str | `creating` \| `created` \| `deleted` \| `delete_failed` |
| `cluster_join_started` | bool | true가 되면 "이번 배포 전체 정리"와 슬롯 정리(`recreate_vm`, `cleanup --slot`)를 막습니다. 예외: `added_by: add_node`이고 `add_node_done`이 아닌 자원(증설 도중 실패한 새 VM)만 슬롯 정리 가능. `seed_iso` 정리는 이때부터 허용 |
| `added_by` | str (선택) | `deploy`(기본, 없으면 이것) \| `add_node` (증설 작업이 만든 자원) |
| `add_node_done` | bool (선택) | `added_by: add_node` 자원의 증설(`bp-cluster-join --add-node`)이 끝나면 true |
| `hostname`, `ip` | str (선택) | 자원을 만들 때의 서버 이름·IP. 증설 가입 확인은 프로젝트 값이 아니라 이 값을 씀(D-81) |
| `instance_uuid` | str (선택) | VMware VM의 `config.instanceUuid`. 삭제 전에 `ref`와 함께 일치를 확인(moref 재사용 방지) |

- 자원을 만들기 **직전**에 `state: "creating"`으로 먼저 적고, 성공하면 `created`로 바꿉니다. 만드는 도중 exe가 꺼져도 흔적이 남게 하기 위해서입니다.
- 이미 있던 이미지를 재사용하면 기록하지 않습니다.

## 7. 증설 관련 파일

| 파일 | 쓰는 곳 | 읽는 곳 | 뜻 |
| --- | --- | --- | --- |
| `/etc/bp-deploy/add-node-pending.json` (컨트롤러, 0600) | `bp-cluster-join --add-node` | 같은 명령의 V-27, 배포 관리자 | `{"pending": [이름..], "done": [이름..], "updated_at"}`. inventory를 다시 쓰기 **전에** 대상을 `pending`에 합쳐 넣음(덮어쓰지 않음). 플레이북이 0 또는 7로 끝나면 그 대상을 `pending`에서 `done`으로 옮김. `pending`에 있는 대상은 다시 실행 허용. 대상이 모두 `done`이면 아무것도 하지 않고 0(이미 끝남) |
| `/var/lib/bp-deploy/markers/cluster-joined` (모든 노드) | J90, 그리고 add-node의 마지막 단계(새 노드) | add-node J00 (`bp_join_add_check`), 배포 관리자 | 이미 클러스터에 들어간 서버. 이 파일이 있는 서버를 `--add-node` 대상으로 주면 V-27로 멈춤 |

- **증설 포기**: `bp-cluster-join --abandon-add-node <이름>`은 대상이 `pending`에 있고 대상 서버에 `cluster-joined` 표식이 없을 때만(서버에 닿지 않으면 표식 없음으로 봄), 컨트롤러의 answer.yaml·inventory·group_vars·host_vars에서 그 호스트를 빼고 `pending`에서 지움. 다른 서버는 바꾸지 않음(기존 노드의 `/etc/hosts`·iptables 항목은 다음 add-node 때 정리). 아니면 V-27 오류(2).
- 배포 관리자는 `/api/add-node`에 같은 서버(slot, hostname, ip)를 다시 보내면 중단된 증설을 이어서 합니다. 만들다 만 자원이 있으면 409 `partial_resources`(먼저 "실패한 VM만 다시 만들기"). `bp-cluster-join --add-node`가 0 또는 7로 끝나면 ledger의 그 슬롯 자원에 `add_node_done: true`를 씁니다. 이어서 하기·재시도·슬롯 정리 전에는 VM의 `cluster-joined` 표식과 컨트롤러 `add-node-pending.json`의 `done`을 확인해, 이미 들어간 서버면 `add_node_done: true`로 고치고 409 `already_joined`로 거절합니다.
- 배포 관리자의 증설 응답 파일은 컨트롤러의 `/etc/bp-deploy/answer.yaml`을 읽어 `hosts[]`에 새 서버만 덧붙여 만듭니다(직접 다시 만들지 않음).
- `POST /api/add-node/abandon` `{"slot"}`: 위 증설 포기를 컨트롤러에서 실행하고, 성공하면 그 슬롯을 project.servers에서 빼고 ledger 자원은 "실패한 VM만 다시 만들기"와 같은 확인 절차로 지울 수 있게 둡니다.
