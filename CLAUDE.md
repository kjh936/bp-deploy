# bp-deploy: Bright Pattern 골든 이미지 배포 도구

이 저장소는 Bright Pattern(BPCC) 온프레미스를 골든 이미지(OVA, qcow2) + 사이트 입력값으로 배포하는 도구입니다.
**유일한 기준 문서는 `docs/design.md`(설계서)입니다.** 설계서와 이 파일이 다르면 설계서를 따르고, 차이를 리드에게 알립니다.

## 구성 요소 (설계서 장 이름)

| 구성 요소 | 디렉터리 | 설계서 |
|---|---|---|
| Python 입력 도구 (F00, F05) | `bpdeploy/`, `bin/` | 응답 파일 스키마와 검증 규칙, 입력 전달, 스크립트 모듈 설계 |
| Ansible (F10~F90, J00~J90, 증설) | `ansible/` | 스크립트 모듈 설계, 실행 순서·멱등성·재시도·로깅·오류 처리 |
| 골든 이미지 제작 (B00~B90) | `packaging/`, `ansible/playbooks/image-*.yml`, `tools/` | 사전 조건과 골든 이미지 빌드, 골든 이미지 제작 |
| 배포 관리자 (Windows exe) | `manager/`, `client/` | 배포 관리자 (bp-deploy-manager, Windows exe) |
| 카탈로그 (공용 상수) | `catalog/` | 역할 정의, 배포 마법사 |
| 인터페이스 계약 | `docs/contracts/` | 리드가 0단계에서 작성 |

## 절대 규칙

1. **설계서에 없는 BP 설정 키, 서비스 이름, 포트, 경로를 만들지 않는다.** 필요하면 `catalog/`에 상수로 두고 `# TODO(BP 확인)` 주석을 달고 `docs/open-items.md`에 적는다.
2. **[추정] 표시 항목**은 catalog 상수나 role `defaults/` 변수로 분리해 코드 수정 없이 바꿀 수 있게 한다.
3. **비밀값**: 로그, 예외 메시지, 테스트 스냅샷, report.json, `.bpproj`에 남기지 않는다. Ansible task는 `no_log: true`. 명령줄 인자로 비밀번호를 넘기지 않는다.
4. **폐쇄망**: 현장에서 pip, ansible-galaxy, npm으로 내려받지 않는다. Ansible은 ansible-core + `ansible/collections/`에 묶은 컬렉션만. Python 입력 도구(VM 안)는 표준 라이브러리 + PyYAML + Jinja2 + cryptography만.
5. **서버 설정을 바꾸는 코드는 Ansible에만** 둔다. Python 입력 도구는 입력·검증·비밀값 계산·inventory 생성만 한다. 배포 관리자(exe)는 지시와 감시만 하고 Windows에서 Ansible을 실행하지 않는다.
6. **멱등성**: 모든 playbook은 두 번 실행해서 두 번째에 changed 0건이어야 한다(예외: redis.conf·sentinel.conf는 최초 생성만, design.md "멱등성" 참고). `command`/`shell`에는 `creates`/`removes` 또는 `changed_when`을 반드시 붙인다.
7. **되돌리기 어려운 단계**(J10 덤프·복원, F80 dbCreate.sh, 배포 관리자의 VM 삭제)는 확인 단계 없이 실행하지 않는다.
8. **자기 담당 디렉터리만 수정한다.** 다른 디렉터리나 `catalog/`, `docs/contracts/`를 바꿔야 하면 리드에게 메시지로 요청한다.

## 코드 규칙

- 메시지(콘솔, hint, fail msg, 화면 문구)는 한국어. 코드 식별자, 주석, Ansible task `name`은 영어.
- 오류 형식: Python `BpError(code, message, hint)`, Ansible `fail` msg에 "무엇이 / 왜 / 다음 할 일".
- 종료 코드는 설계서 "오류 처리와 종료 코드" 표만 쓴다(0, 2~8).
- Ansible 태그 = 단계 ID(F45, J10, B50).
- Python: 3.9 호환(VM 안 코드). 배포 관리자(manager/)만 3.11 허용. 타입 힌트, `ruff` 통과.
- YAML: `yamllint` 통과. Ansible: `ansible-lint --profile production` 경고 0건.

## 검사 명령

```bash
make test-python      # pytest (bpdeploy/, manager/)
make test-py39        # VM 안 코드를 Python 3.9로 다시 검사 (uv)
make lint             # ruff, yamllint, ansible-lint
make molecule ROLE=bp_mariadb   # role 하나
make check            # 위 전부 (작업 완료 전 필수)
```

작업을 "완료"로 표시하기 전에 `make check`를 통과시킨다. 실패한 테스트만 다시 돌리며 고친다.

## 테스트 환경의 한계

- 개발 환경은 Windows + WSL2(Ubuntu 24.04)이고 저장소는 WSL 안쪽 경로에 있다. 셸 스크립트·kickstart는 LF 줄바꿈만 쓴다. 배포 관리자 exe 빌드는 사람이 Windows에서 한다.

- 이 개발 환경에는 VMware와 실제 BP 서버가 없다. T-06 이후 통합 테스트(KVM 랩, vCenter)는 사람이 랩에서 실행하고 결과를 붙여 준다.
- 실 서버가 필요한 동작은 molecule(컨테이너) + 모의 객체로 검증하고, 랩 테스트 체크리스트를 `docs/lab-tests.md`에 남긴다.

## 작업 기록

- 작업 단위마다 커밋한다. 커밋 메시지: `[F45] bp_mariadb: create users idempotently` 처럼 단계 ID를 앞에 둔다.
- 설계서와 다르게 구현해야 할 이유가 생기면 구현하기 전에 리드에게 알리고 `docs/decisions.md`에 한 줄 남긴다.
