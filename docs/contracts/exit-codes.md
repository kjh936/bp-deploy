# 계약: 종료 코드와 오류 형식

상태: 0단계 초안 (리드 작성, 사람 승인 대기)
기준: `docs/design.md` "오류 처리와 종료 코드", "검증 규칙", "로깅"

## 1. 종료 코드

이 표 외의 값은 쓰지 않습니다. `ansible-playbook`의 종료 코드는 그대로 돌려주지 않고, `bin/` 진입점이 `bp_state` 콜백 결과를 보고 아래 값으로 바꿉니다.

| 코드 | 이름 (Python 상수) | 뜻 | 주로 내는 곳 |
| --- | --- | --- | --- |
| 0 | `EXIT_OK` | 성공 | 전체 |
| 2 | `EXIT_VALIDATION` | 검증 실패(V-xx ERROR 1건 이상). 아무것도 바꾸지 않음 | Python F05, `bp-validate`, add-node 입력 확인(V-27, V-32) |
| 3 | `EXIT_NO_INPUT` | 입력 없음(seed ISO, OVF 속성, 비밀 값) | Python F00 |
| 4 | `EXIT_STEP_FAILED` | 단계 실행 실패 | Ansible(기본값), 그 밖의 예상하지 못한 Python 예외 |
| 5 | `EXIT_LOCKED` | 다른 실행이 잠금(`/run/bp-deploy.lock`)을 잡고 있음 | 진입점 |
| 6 | `EXIT_PEER` | 다른 노드 대기 시간 초과 또는 사이트 지문 불일치(V-23) | Ansible J00, Python(지문 비교를 Python에서 할 때) |
| 7 | `EXIT_OPERATOR` | 운영자 확인 필요(J70에서 멈춤, 이미지 빌드 B20 뒤 재부팅 필요 D-20). **오류 아님** | Ansible J70, `bp-image-build` |
| 8 | `EXIT_NEED_FORCE` | 되돌리기 어려운 단계(J10 덤프·복원, F80 dbCreate.sh)를 `--force <step>` 없이 실행하려 함. 배포된 VM에서 이미지 도구 B70·B80 실행(D-35) | Ansible J10, F80, `bp-image-build`·`bp-image-seal` |

- 1은 쓰지 않습니다. 진입점에서 처리하지 못한 예외도 4로 바꾸고 로그에 traceback을 남깁니다(비밀값 가림).
- 설계서 Python/Ansible 경계 표: Python은 2, 3, 6, Ansible은 4, 5, 7, 8. 예외: 이미지 도구(Python 진입점)는 7(재부팅 필요)과 8(배포된 VM 보호)을 직접 냅니다. 잠금(5)은 진입점(Python)이 먼저 잡으므로 실제로는 Python에서 냅니다.
- 배포 관리자는 VM의 종료 코드를 `report.json`의 `exit_code`로 읽어 화면에 "다음 할 일"을 보여 줍니다.

## 2. Python: `BpError`

`bpdeploy/errors.py`에 둡니다(1단계 input 담당이 구현).

```python
class BpError(Exception):
    def __init__(self, code: int, message: str, hint: str, *, step: str | None = None) -> None: ...
    code: int          # 위 표의 값 (2~8)
    message: str       # 무엇이 + 왜 (한국어, 1~2문장)
    hint: str          # 다음 할 일 (한국어, 현장 엔지니어가 바로 할 행동)
    step: str | None   # 단계 ID (F00, F05 ...)
```

- Python 3.9 호환을 위해 실제 코드는 `Optional[str]`과 `from __future__ import annotations`를 씁니다.
- `message`와 `hint`에 비밀값을 넣지 않습니다. 값을 보여 줘야 하면 키 이름만 씁니다(예: "`mariadb.super_password`가 비어 있습니다").
- 진입점은 `BpError`를 잡아 아래 3절 형식으로 출력하고 `code`로 종료합니다.

## 3. 사용자에게 보이는 오류 형식 (콘솔, 로그, `/etc/issue`)

Python과 Ansible 모두 같은 세 줄 형식입니다.

```
[F45 mariadb] 실패 (종료 코드 4)
무엇이: bp-db1에서 MariaDB 계정 super를 만들지 못했습니다.
왜: 3306 포트가 120초 안에 열리지 않았습니다.
다음 할 일: 'journalctl -u mariadb'로 원인을 확인한 뒤 'bp-firstboot --rerun F45'를 실행하세요.
로그: /var/log/bp-deploy/firstboot.log
```

## 4. Ansible: `fail` msg 규칙

```yaml
- name: Stop when sp_config already has data and F80 is not forced
  ansible.builtin.fail:
    msg: |-
      [E8] 무엇이: sp_config 데이터베이스에 이미 데이터가 있습니다.
      왜: dbCreate.sh를 다시 실행하면 기존 설정이 지워질 수 있습니다.
      다음 할 일: 정말 다시 만들려면 'bp-firstboot --rerun F80 --force F80'으로 실행하세요.
  when: ...
```

- 첫 줄은 `[E<코드>] 무엇이: ...`, 이어서 `왜:`, `다음 할 일:` 줄입니다.
- `[E<코드>]`가 없으면 `bp_state` 콜백은 종료 코드 4로 봅니다. 4가 아닌 코드(6, 7, 8)를 낼 때만 표시를 붙여도 됩니다.
- 콜백은 `[E<코드>]`를 떼고 나머지를 `state/<step>.json`의 `error.message`(무엇이 + 왜)와 `error.hint`(다음 할 일)로 나눠 저장합니다.
- J70은 실패가 아니므로 `fail` 대신 `ansible.builtin.meta: end_play` 전에 상태를 `waiting_operator`로 남기는 방식으로 구현하고, 콜백이 7로 바꿉니다(구현은 2단계 cluster 담당).

## 5. 검증 결과 형식 (V-xx)

`bp-validate`는 모든 규칙을 끝까지 검사한 뒤 한 번에 보여 줍니다. `--json`이면 아래 형식으로 표준 출력에 씁니다. 배포 관리자 `/api/validate`도 같은 형식을 씁니다.

```json
{
  "schema_version": 1,
  "ok": false,
  "errors": 1,
  "warnings": 1,
  "site_fingerprint": "3fa91c0d",
  "findings": [
    {"id": "V-07", "level": "ERROR", "path": "cluster.config_db.slave", "message": "Config DB master와 slave가 같은 호스트(bp-db1)입니다.", "hint": "slave를 다른 호스트로 바꾸세요."},
    {"id": "V-16", "level": "WARN", "path": "site.vip", "message": "web이 2대인데 VIP가 없습니다.", "hint": "site.vip를 지정하면 웹 접속이 이중화됩니다."}
  ]
}
```

- `level`: `ERROR` \| `WARN`. ERROR가 1건 이상이면 종료 코드 2.
- `id`: 응답 파일 규칙은 `V-01`~`V-32`. 응답 파일이 아닌 환경 검사는 `ENV-` 접두어를 씁니다. 0단계에서 정한 것: `ENV-AVX`(F05와 배포 관리자 검토 화면, CPU에 avx 플래그 없음, WARN. MongoDB 5.0 이상 필요).
- `path`: 응답 파일 안의 위치(점 표기, 목록은 `hosts[2].ip`). 마법사 입력이면 OVF 키(`bp.slot.db1.ip`).
- 사람이 읽는 출력은 `ERROR V-07 cluster.config_db.slave: <message>` 다음 줄에 `  → <hint>`.
