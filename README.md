# bp-deploy

Bright Pattern(BPCC) 온프레미스를 **골든 이미지(OVA, qcow2) 1개 + 사이트 응답 파일 1개**로 배포하는 도구입니다.
VMware(OVA)와 KVM(qcow2)에서 같은 이미지와 같은 응답 파일 형식을 씁니다. 배포 모드는 `single`(1대 올인원)과 `ha`(이중화, 여러 클러스터 포함)입니다.

비유하면 골든 이미지는 "빈 신청서 양식", 응답 파일은 "미리 받아 둔 작성 내용", 노드 식별값은 "몇 번 신청자인지 적힌 번호표"입니다.
각 VM은 첫 부팅(first-boot) 때 번호표를 보고 자기 칸만 채우고, 모든 VM이 끝나면 컨트롤러가 서로를 이어 주는 마지막 결재(cluster-join)를 한 번 합니다.

**유일한 기준 문서는 [`docs/design.md`](docs/design.md)(설계서)입니다.** 이 문서와 설계서가 다르면 설계서를 따릅니다.

## 문서

| 읽을 사람 | 문서 | 내용 |
| --- | --- | --- |
| 현장 엔지니어 | [`docs/operator-guide.md`](docs/operator-guide.md) | 현장 설치 순서, 증설, 실패했을 때 할 일 |
| 랩 시험 담당 | [`docs/lab-tests.md`](docs/lab-tests.md) | KVM 랩, vCenter, Windows PC에서 사람이 하는 시험 절차(T-06 ~ T-25) |
| 개발자 | [`docs/design.md`](docs/design.md) | 설계서(기준 문서) |
| 개발자 | [`docs/contracts/`](docs/contracts/) | 인터페이스 계약: 종료 코드, 상태 파일, inventory, 배포 관리자 API |
| 개발자 | [`docs/decisions.md`](docs/decisions.md) | 설계서와 다르게 정했거나 설계서에 없던 결정(D-xx) |
| 개발자 | [`docs/open-items.md`](docs/open-items.md) | BP·환경에 확인해야 할 미확정 항목(OI-xx) |
| exe 빌드 담당 | [`manager/packaging/BUILD.md`](manager/packaging/BUILD.md) | Windows에서 `bp-deploy-manager.exe` 만들기 |

## 구성 요소와 디렉터리

| 구성 요소 | 디렉터리 | 하는 일 |
| --- | --- | --- |
| Python 입력 도구 (F00, F05) | `bpdeploy/`, `bin/` | 입력 수집, 검증(V-xx), 암호문구에서 비밀값 계산, inventory 생성. 서버 설정은 바꾸지 않음 |
| Ansible (F10~F90, J00~J90, 증설) | `ansible/` | 서버 설정 전부. first-boot, cluster-join, add-node playbook과 role |
| 골든 이미지 제작 (B00~B90) | `packaging/`, `ansible/playbooks/image-*.yml`, `tools/` | kickstart, Packer, OVF 템플릿, seed ISO·qcow2·OVA 내보내기 |
| 배포 관리자 (Windows exe) | `manager/`, `client/` | `manager/`는 로컬 웹 화면과 API, `client/bp-deploy-client`는 운영자 PC용 명령행 도구 |
| 카탈로그 (공용 상수) | `catalog/` | 역할, 프리셋, 토폴로지(슬롯) 정의 |
| 인터페이스 계약 | `docs/contracts/` | 종료 코드, 상태 파일, inventory, 배포 관리자 API |
| 예시 | `examples/` | 응답 파일(`answer-single`, `answer-ha6-lab`, `answer-ha10-min`, `answer-ha16-max`, `answer-2clusters`), `secrets.input.example.yaml` |
| 테스트 | `tests/` | pytest(`tests/python`), lint 설정(`tests/lint`), molecule(role 단위) |

핵심 원칙: **서버 설정을 바꾸는 코드는 Ansible에만** 있습니다. Python 도구는 접수 창구(입력·검증·지시서 작성), Ansible은 시공팀입니다. 배포 관리자(exe)는 지시와 감시만 하고 Windows에서 Ansible을 실행하지 않습니다.

VM 안에서 쓰는 명령(`/opt/bp-deploy/bin/`): `bp-firstboot`, `bp-cluster-join`, `bp-validate`, `bp-status`, `bp-deploy`(`record-release`, `release-check`), `bp-image-build`, `bp-image-seal`.

## 배포하는 두 가지 길

어느 길로 배포해도 VM 안에서 일어나는 일(first-boot, cluster-join)은 같습니다.

### 길 1. Windows 배포 관리자 (`bp-deploy-manager.exe`)

설치 PC에서 exe를 실행하면 로컬 웹 화면(`127.0.0.1`)이 열립니다. 하이퍼바이저(KVM, ESXi, vCenter)를 등록하고 이미지, 토폴로지, 서버별 사양을 정한 뒤 [배포]를 누르면 VM 생성부터 cluster-join까지 진행합니다. 이미지 제작 메뉴와 증설 메뉴도 여기에 있습니다.

- exe 빌드: Windows에서 사람이 합니다. [`manager/packaging/BUILD.md`](manager/packaging/BUILD.md)
- 사용법: [`docs/operator-guide.md`](docs/operator-guide.md) 4장

### 길 2. 명령행

| 대상 | 방법 |
| --- | --- |
| KVM | `tools/make-seed-iso`로 VM별 seed ISO를 만들고 `virt-install`로 VM 생성 |
| vCenter 마법사 | OVA를 vCenter "OVF 템플릿 배포" 마법사로 배포하고 "템플릿 사용자 지정"에 값 입력 |
| vCenter 명령행 | `bp-deploy-client --ovftool-batch`로 서버마다 `ovftool` 명령(스크립트)을 한 번에 만들어 실행 |
| 정리 | `bp-deploy-client cleanup --ledger <deploy-ledger.json>` |

사용법: [`docs/operator-guide.md`](docs/operator-guide.md) 5장

## 개발자 빠른 시작

개발 환경은 Windows + WSL2(Ubuntu 24.04)이고 저장소는 WSL 안쪽 경로에 둡니다. 셸 스크립트와 kickstart는 LF 줄바꿈만 씁니다.
이 환경에는 VMware와 실제 BP 서버가 없습니다. 실 서버가 필요한 동작은 molecule(컨테이너)과 모의 객체로 검증하고, 사람이 랩에서 확인할 항목은 `docs/lab-tests.md`에 둡니다.

필요한 도구: `python3`(3.11 이상 권장), `pytest`, `PyYAML`, `Jinja2`, `cryptography`, `ruff`, `yamllint`, `ansible-core`, `ansible-lint`, `uv`(Python 3.9 재검사), `molecule`(role별). 배포 관리자 개발에는 `fastapi`, `uvicorn`, `httpx`, `paramiko`, `pycdlib`, `pyvmomi`가 더 필요합니다(`manager/requirements.txt`).

```bash
make test-python                  # pytest (tests/python)
make test-py39                    # VM 안 코드를 Python 3.9로 다시 검사 (uv)
make lint                         # ruff, yamllint, ansible-lint
make molecule ROLE=bp_mariadb     # role 하나 (컨테이너, privileged 사용 금지: D-53)
make check                        # test-python + test-py39 + lint. 작업 완료 전 필수
```

규칙 요약(전체는 `CLAUDE.md`):

- 설계서에 없는 BP 설정 키, 서비스 이름, 포트, 경로를 만들지 않습니다. 필요하면 `catalog/`에 상수로 두고 `# TODO(BP 확인)` 주석과 `docs/open-items.md` 항목을 남깁니다.
- 비밀값은 로그, 예외 메시지, 테스트 스냅샷, `report.json`, `.bpproj`에 남기지 않습니다. Ansible task는 `no_log: true`.
- 폐쇄망: 현장에서 pip, ansible-galaxy, npm으로 내려받지 않습니다. 컬렉션은 빌드 PC에서 `tools/bundle-collections.sh`로 묶습니다(D-51).
- VM 안에서 도는 Python은 3.9 호환(표준 라이브러리 + PyYAML + Jinja2 + cryptography). `manager/`만 3.11.
- 메시지는 한국어, 코드 식별자·주석·Ansible task `name`은 영어. 커밋 메시지는 `[F45] bp_mariadb: create users idempotently`처럼 단계 ID를 앞에 둡니다.

## 비밀값 주의

- 문서와 예시에는 `<사이트 암호문구>` 같은 자리표시자만 씁니다.
- 사이트 암호문구는 사이트 문서에 따로 보관해야 합니다. `enc_key`는 한 번 쓰면 바꿀 수 없고, 잃어버리면 서버를 추가할 때 같은 값을 만들 수 없습니다.
- seed ISO에는 암호문구 평문이 들어갈 수 있으므로 cluster-join이 끝나면 반드시 분리하고 지웁니다.
