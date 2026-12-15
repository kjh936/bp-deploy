# 운영자 가이드 (현장 엔지니어용)

기준: `docs/design.md` "현장 실행 순서", "배포 관리자", "확장". 이 문서의 명령과 화면 이름은 현재 코드에 있는 것만 적었습니다. 아직 안 되는 것은 마지막 15장에 모아 두었습니다.

비밀값 표기: `<사이트 암호문구>`처럼 꺾쇠로 둘러싼 것은 직접 채울 자리입니다. 암호문구, 비밀번호는 명령줄에 직접 치지 않습니다(프롬프트, 파일, 환경 변수로만).

## 1. 전체 그림

| 순서 | 무엇을 | 누가 | 단계 ID |
| --- | --- | --- | --- |
| 0 | 골든 이미지 준비 | 사람(이미지 제작 메뉴 또는 명령행) | B00~B90 |
| 1 | 응답 파일 만들기와 검증 | 사람 | F05와 같은 규칙(V-xx) |
| 2 | VM 모두 배포 (순서 상관없음) | 배포 관리자 또는 명령행 | |
| 3 | first-boot: 각 VM이 스스로 설정하고 재부팅 | VM | F00~F90 |
| 4 | cluster-join: 컨트롤러가 복제·클러스터 연결 | 컨트롤러 VM | J00~J60 |
| 5 | H&C 등록: Service Provider에서 사람이 등록 | 사람 | J70 |
| 6 | 등록 확인 후 마무리 | 컨트롤러 VM | J80, J90 |
| 7 | 정리: seed ISO 분리·삭제, vApp 암호문구 삭제 | 사람 | |

비유: 각 VM은 "각자 자기 방 공사"(first-boot)를 하고, 방이 모두 끝나면 컨트롤러가 "방 사이 배관 연결"(cluster-join)을 한 번 합니다. 마지막 서류 등록(H&C)은 사람이 직접 합니다.

## 2. 준비물

| 항목 | 내용 |
| --- | --- |
| 골든 이미지 | KVM: `bp-<BP버전>-ol<OS>-b<빌드>.qcow2` + `.sha256`. VMware: 같은 빌드의 `.ova`. 같은 이름의 qcow2와 OVA는 같은 빌드여야 합니다 |
| 설치 PC | Windows 10/11(배포 관리자), 또는 Linux/Windows + Python(명령행 도구). 대상 하이퍼바이저에 네트워크로 접속 가능 |
| KVM 호스트 | SSH 계정(libvirt 그룹 또는 root), `virsh`, `virt-install`, 저장소 풀과 브리지, 여유 디스크 |
| vCenter/ESXi | 계정(API 쓰기 허용), 데이터스토어, 포트 그룹(OVF 네트워크 `Management`에 매핑됨). 명령행 배포는 `ovftool`도 필요 |
| 네트워크 | VM마다 고정 IPv4, 게이트웨이, DNS, NTP. 모든 IP가 `cluster_cidr` 안에 있어야 합니다 |
| 사이트 암호문구 | 12자 이상. 한 사이트에 하나. **사이트 문서에 따로 보관**(잃어버리면 서버 추가 때 같은 비밀값을 못 만듭니다) |
| 인증서 | 정식 인증서가 있으면 `secrets.input.yaml`의 `tls.server_pem`. 없으면 자체 서명 인증서가 만들어집니다 |
| 응답 파일 | `examples/`의 예시를 복사해 고칩니다(아래 3장) |

**기본 사양(배포 옵션)**: single `aio` 4 vCPU/8GB, 앱·웹 4/16GB, DB 4/16GB + 데이터 300GB, RTP 4/16GB(+ 녹음 디스크 선택), screen 4/16GB + 6TB, elastic 4/16GB + 200GB. 이보다 작게 하면 V-26 경고가 나옵니다.

## 3. 응답 파일 만들기와 검증

### 3-1. 파일 고르기

| 상황 | 시작 파일 |
| --- | --- |
| 개발기 1대 | `examples/answer-single.yaml` |
| 이중화 6대(랩, 소규모) | `examples/answer-ha6-lab.yaml` |
| 이중화 10대 최소 운영 | `examples/answer-ha10-min.yaml` |
| 16대 최대 구성 | `examples/answer-ha16-max.yaml` |
| 클러스터 2개 이상 | `examples/answer-2clusters.yaml` (schema v2, 10장) |

고칠 것: `site.name`, `site.bp_version`(이미지의 BP 버전과 같아야 합니다), `ntp_servers`, `dns_servers`, `cluster_cidr`, `public_hostname`, 호스트마다 `name`, `ip`, `prefix`, `gateway`.
짝 관계(master/slave 등)는 `cluster` 섹션에만 적고 `hosts`에는 적지 않습니다.

> 아직 `bp-deploy-client new`(대화형 입력)와 `import`(CSV 가져오기)는 없습니다. 예시 파일을 직접 고치거나 배포 관리자 화면을 쓰세요.

### 3-2. 검증

`bp-validate`는 모든 규칙을 끝까지 검사해 결과를 한 번에 보여 줍니다. ERROR가 하나라도 있으면 종료 코드 2입니다.

```bash
bin/bp-validate answer.yaml                                   # 응답 파일만 검사
bin/bp-validate answer.yaml --passphrase-file site-passphrase.txt   # 암호문구 경로 검사 + 사이트 지문 출력
bin/bp-validate answer.yaml --placement placement.yaml        # 이중화 짝이 같은 물리 호스트에 있으면 V-31 경고
bin/bp-validate answer.yaml --json                            # JSON 출력
```

- `site-passphrase.txt`는 암호문구 1줄이 든 파일입니다(권한 0600). 사용 뒤 지웁니다.
- `placement.yaml`은 호스트명 → 물리 호스트 이름을 적은 파일입니다. 예:

```yaml
bp-db1: esxi-01
bp-db2: esxi-02
bp-app1: esxi-01
```

- 출력 예: `ERROR V-07 cluster.config_db.slave: ...` 다음 줄에 `  → <다음 할 일>`. ERROR를 모두 고친 뒤 다음으로 넘어갑니다. WARN은 읽고 판단합니다.
- **사이트 지문**(8자리)을 적어 둡니다. 각 VM 콘솔에도 같은 값이 나오고, J00이 모든 VM의 값이 같은지 확인합니다.

## 4. 길 1: Windows 배포 관리자로 배포

### 4-1. 시작과 보안

1. `bp-deploy-manager.exe`를 더블클릭합니다. 콘솔 창에 `배포 관리자가 시작되었습니다: http://127.0.0.1:<포트>/`가 나오고 기본 브라우저에 화면이 열립니다.
2. 화면은 실행할 때마다 새로 만든 토큰이 붙은 주소로만 열립니다. "exe가 연 주소로 다시 접속하세요"가 보이면 콘솔 창을 닫고 exe를 다시 실행하세요. 다른 PC에서는 접속되지 않습니다.
3. 로그: `%LOCALAPPDATA%\bp-deploy-manager\logs\manager.log`. 비밀값은 가려집니다.
4. 하이퍼바이저 비밀번호와 사이트 암호문구는 **메모리에만** 있습니다. `.bpproj` 프로젝트 파일에는 저장되지 않으므로 프로젝트를 다시 열 때마다 다시 입력합니다.
5. 이미지 제작처럼 긴 작업은 exe를 꺼도 서버 쪽에서 계속됩니다. 작업이 실행 중일 때는 종료가 거절됩니다.

### 4-2. 화면 12단계

왼쪽 목록의 이름 그대로입니다. 아래쪽 구분선 뒤에 "이미지 제작", "증설"이 있습니다.

| 단계 | 화면 | 할 일 |
| --- | --- | --- |
| 1 | 프로젝트 | [새 프로젝트]에서 이름과 저장 폴더를 정하고 [만들기]. 저장해 둔 프로젝트는 [프로젝트 파일 열기]에서 `.bpproj` 경로를 입력하고 [열기]. (설치 정보 시트 CSV 가져오기는 아직 없음) |
| 2 | 하이퍼바이저 | 종류(KVM, ESXi, vCenter), 주소, 포트(비우면 기본값), 계정, 비밀번호를 넣고 [추가]. 행의 [연결 테스트]를 누르면 지문이 나옵니다. **지문을 직접 확인하고** 확인 창에서 신뢰합니다 |
| 3 | 이미지 | 이미지 파일 경로(KVM은 `.qcow2`, VMware는 `.ova`)를 넣고 [저장]. 체크섬 확인과 업로드는 10단계 [배포] 때 자동으로 합니다. 같은 이미지가 이미 올라가 있으면 건너뜁니다 |
| 4 | 토폴로지 | 토폴로지(`single`, `ha6-lab`, `ha10-min`, `ha16-max`, `custom`)를 고르고 [적용]. single이면 슬롯 `aio` 또는 `aio-full`도 고릅니다. 서버 목록(슬롯)이 자동으로 생깁니다 |
| 5 | 서버별 설정 | 표에서 슬롯마다 호스트명, IP, 하이퍼바이저, 물리 호스트, 데이터스토어/풀, 네트워크, vCPU, 메모리(GB), 데이터 디스크(GB), 전체 복사를 정하고 [저장]. 최소치보다 작으면 V-26 경고 |
| 6 | 공통 네트워크·시간 | 사이트 이름, 서브넷 접두어, 게이트웨이, DNS, NTP, 시간대, 도메인, 클러스터 내부 대역(CIDR), VIP, 외부 접속 이름을 넣고 [저장]. **사이트 이름은 비밀값 계산에 쓰이므로 배포 뒤에는 바꾸지 마세요** |
| 7 | 보안 | 사이트 암호문구와 확인(12자 이상)을 넣고 [설정]. 사이트 지문이 표시되면 적어 둡니다 |
| 8 | 선택 기능 | Elasticsearch, monit, Mongo 인증, DRS anti-affinity(vCenter), SNMP 출발지, VMware 입력 전달 방식(OVF 속성 / seed ISO / guestinfo) |
| 9 | 검토 | 검증 결과(오류·경고 건수), 하이퍼바이저 자원(충분 여부, AVX), 만들어질 VM 목록. 오류가 없고 암호문구가 설정되고 모든 하이퍼바이저 지문이 확인되어야 [배포]가 켜집니다 |
| 10 | 배포 진행 | VM마다 진행 막대(대기 → 디스크 생성 → 전원 켬 → first-boot 진행 → 완료). 실패하면 단계·오류·다음 할 일이 나오고 [재시도(이어서 하기)], [이 VM만 다시 만들기]가 생깁니다. 아래에 [이번 배포 전체 정리] |
| 11 | 클러스터 구성 | 모든 VM이 `완료`가 되면 [클러스터 구성 시작]. 컨트롤러에서 `bp-cluster-join`을 실행하고 로그를 보여 줍니다 |
| 12 | H&C 등록 | Service Provider에서 호스트·컴포넌트를 등록한 뒤 [등록 완료]. J80, J90을 실행합니다. 아래 [seed ISO 분리·삭제] |

메모:

- 9단계의 `배치 경고`(V-31)는 이중화 짝이 같은 물리 호스트에 놓였다는 뜻입니다. 막지는 않습니다. 비유하면 비상구 두 개가 같은 벽에 있다고 한 번 물어보는 것입니다. vCenter에서 클러스터만 지정하면 DRS가 자리를 정하므로 검사할 수 없습니다.
- 12단계의 체크리스트 표시는 아직 화면에 없습니다. 컨트롤러 VM의 `/var/lib/bp-deploy/hc-checklist.md`를 열어 보세요(8장).
- 배포가 끝나면 `deploy-ledger.json`(프로젝트 폴더)에 이번 배포에서 만든 VM·디스크·seed ISO·이미지가 기록됩니다. 이 파일은 직접 고치거나 지우지 마세요.

### 4-3. KVM 호스트에 배포

1. 2단계에서 종류 `KVM`, SSH 주소와 계정을 넣고 [추가] → [연결 테스트] → 지문 확인.
2. 5단계 "데이터스토어/풀"에는 libvirt 저장소 풀 이름, "네트워크"에는 브리지 이름을 넣습니다.
3. [배포]를 누르면 이미지를 풀에 한 번 올리고(SHA-256 확인) VM마다 디스크, seed ISO, `virt-install --import`를 실행합니다.
4. 암호문구는 seed ISO의 `site-passphrase` 파일로 전달됩니다. **cluster-join 뒤에 반드시 분리·삭제**하세요(9장).

### 4-4. VMware 배포

**vCenter**: 2단계에서 종류 `vCenter`로 추가합니다. 5단계 "물리 호스트"에는 클러스터 또는 ESXi 호스트 이름, "데이터스토어/풀"에는 데이터스토어, "네트워크"에는 포트 그룹을 넣습니다. 8단계 "VMware 입력 전달 방식"은 `OVF 속성 (vCenter)`을 고릅니다. 배포 옵션(`<토폴로지>-<슬롯>`)과 OVF 속성 값은 exe가 대신 채웁니다.

**ESXi 단독(vCenter 없음)**: OVF 속성이 VM에 전달되지 않으므로 8단계에서 `seed ISO` 또는 `guestinfo`를 고릅니다. seed ISO는 데이터스토어에 올려 CD-ROM에 연결하고, guestinfo는 VM 설정(extraConfig)의 `guestinfo.bp.*`로 전달합니다. 어느 쪽이 잘 되는지는 ESXi 버전에 따라 다를 수 있으니(OI-23) 안 되면 다른 쪽으로 바꿔 재시도하세요.

공통 주의:

- OVA에는 OS 디스크만 있습니다. 데이터 디스크는 5단계 "데이터 디스크(GB)" 값대로 exe가 추가합니다.
- 응답 파일이 큰 토폴로지(`ha16-max`, `custom`)는 OVF 속성 길이 제한에 걸릴 수 있습니다(OI-11). 걸리면 `seed ISO` 방식으로 바꾸세요.
- 이 방식은 암호문구를 vApp 옵션에 남깁니다. **cluster-join이 끝난 뒤 vCenter의 vApp 옵션에서 암호문구 값을 지웁니다**(9장).

### 4-5. 이미지 제작 메뉴

골든 이미지는 Windows에서 만들 수 없어서(virt-sysprep, qemu-img는 Linux 전용) KVM 빌드 서버에서 만듭니다. exe는 지시하고 진행만 보여 줍니다. 왼쪽 목록의 "이미지 제작"을 엽니다.

| 순서 | 화면 | 할 일 |
| --- | --- | --- |
| 1 | 빌드 서버 | 2단계에서 신뢰한 KVM 호스트를 고르고 [사전 점검] |
| 2 | 재료 | OL9 ISO, BP RPM(core, web, Users Auth, 선택 List API), 선택 패키지 파일의 PC 경로를 한 줄에 하나씩 적고 [빌드 서버로 올리기]. 파일 종류를 이름으로 알 수 없으면 `list_api=D:\bp\list-api.rpm`처럼 적습니다 |
| 3 | 빌드 설정 | BP 버전(비우면 core RPM 이름에서 읽음), 빌드 번호, 저장소 모드(online/offline), 선택 패키지 → [저장] |
| 4 | 점검 | [bp-image-build --check]. ERROR가 있으면 [제작]이 켜지지 않습니다 |
| 5 | 제작 진행 | [제작]. B10 OS 설치 ~ B90 내보내기 단계 표와 로그. 실패하거나 중단되면 [이어서 하기] |
| 6 | 출고 검사 | [출고 검사 실행]: 봉인 상태, 서비스 상태, 체크섬 |
| 7 | 결과물 | qcow2, OVA, SHA-256 목록. [PC로 내려받기], [이미지 보관소에 등록], [이 이미지로 배포 시작] |

- 제작 도중 exe를 꺼도 빌드는 빌드 서버에서 계속됩니다. 다시 켜서 같은 메뉴를 열면 진행 상태가 이어서 보입니다.
- "이미지를 두 번 띄워 machine-id를 비교"하는 항목(T-13)과 VMware 마법사 확인(T-12)은 자동 검사가 아닙니다. 사람이 합니다(`docs/lab-tests.md`).
- 명령행으로 만들 때: 빌드 서버에서 `bp-image-build --check build.yaml` → Packer(`packaging/packer/`) → `tools/export-qcow2 --src <build.qcow2> --out-dir images/` 와 `tools/export-ova`. 절차는 `docs/lab-tests.md` 1장과 같습니다.

## 5. 길 2: 명령행으로 배포

### 5-1. KVM: seed ISO + virt-install

```bash
bin/bp-validate answer.yaml --passphrase-file site-passphrase.txt
tools/make-seed-iso answer.yaml --passphrase-file site-passphrase.txt --out seeds/
```

`hosts[]` 수만큼 `seeds/seed-<호스트명>.iso`가 만들어집니다. 값을 직접 지정하려면 `--passphrase-file` 대신 두 번째 인자로 `secrets.input.yaml`을 줍니다. 특정 서버만 만들려면 `--only <호스트명>`(여러 번 가능).

VM마다 디스크를 만들고 자기 seed ISO를 붙여 켭니다(순서 상관없음).

```bash
qemu-img create -f qcow2 -F qcow2 -b <이미지.qcow2> bp-db1.qcow2
qemu-img create -f qcow2 bp-db1-data.qcow2 300G       # 데이터 디스크가 필요한 역할만
virt-install --name bp-db1 --memory 16384 --vcpus 4 --cpu host-model --import \
  --disk bp-db1.qcow2 --disk bp-db1-data.qcow2 \
  --disk seeds/seed-bp-db1.iso,device=cdrom \
  --network bridge=br0 --os-variant generic --noautoconsole
```

- 호스트명, 메모리, vCPU, 디스크는 VM마다 바꿉니다. `--cpu host-model`은 MongoDB가 필요로 하는 AVX를 게스트에 보이게 합니다.
- 진행: `virsh console bp-db1` 또는 SSH 접속 후 `bp-status`.

### 5-2. vCenter 마법사로 직접 배포

1. vCenter에서 OVA로 "OVF 템플릿 배포"를 시작합니다.
2. "구성" 단계에서 **배포 옵션**(예: `ha6-lab-db1`, 토폴로지-슬롯 형식)을 고릅니다. 슬롯이 역할과 위치를 정하므로 master를 따로 고르지 않습니다.
3. 네트워크 `Management`를 포트 그룹에 매핑합니다.
4. "템플릿 사용자 지정": 1. 이 서버, 2. 공통 네트워크·시간, 3. 클러스터 구성원, 4. 보안(암호문구 + 확인) 순으로 입력합니다. 5. 선택 기능은 필요할 때만. **모든 VM에 같은 값(범주 2~4)을 넣어야 합니다.** 틀리면 J00이 사이트 지문 불일치(V-23, 종료 코드 6)로 멈춥니다.
5. OVA에 데이터 디스크가 없으므로 전원을 켜기 전에 DB·RTP·화면 녹화 VM에 데이터 디스크를 추가합니다.

### 5-3. vCenter 명령행: `bp-deploy-client --ovftool-batch`

서버가 많을 때 마법사를 30번 열지 않도록, 서버마다 `ovftool` 명령을 한 번에 만든 스크립트를 실행합니다. `ovftool`은 설치 PC에 있어야 합니다.

```bash
bp-deploy-client --ovftool-batch --answer answer.yaml \
  --ova bp-5.x.y-ol9.6-b03.ova \
  --target 'vi://administrator%40vsphere.local@vcenter.example.com/Datacenter/host/Cluster' \
  --datastore <데이터스토어> --network <포트 그룹> \
  --shell sh --output deploy.sh
```

| 옵션 | 뜻 |
| --- | --- |
| `--shell sh\|cmd\|powershell` | 출력 형식. Windows 기본값은 powershell. 서버가 30대처럼 많으면 `sh`나 `powershell`을 씁니다(`cmd`는 한 줄 8191자 제한) |
| `--cluster-network c1=<포트 그룹>` | 클러스터마다 다른 네트워크(여러 번 가능) |
| `--passphrase-env [VAR]` | 암호문구를 환경 변수(기본 `BP_SITE_PASSPHRASE`)에서 읽어 넣는 줄을 만듭니다. 스크립트 파일에는 변수 **이름**만 들어가고 값은 들어가지 않습니다 |
| `--power-on` | 배포 뒤 전원 켜기. 데이터 디스크를 추가해야 하면 쓰지 마세요 |
| `--ssl-fingerprint <SHA1>` | 대상 인증서 지문(`--targetSSLThumbprint`) |
| `--ovftool <경로>` | `ovftool` 실행 파일 경로 |
| `--output <파일>` | 스크립트를 파일로 저장(기본은 화면 출력) |

실행:

```bash
read -rs BP_SITE_PASSPHRASE && export BP_SITE_PASSPHRASE   # --passphrase-env를 썼을 때만. 입력한 암호문구는 화면에 안 보임
sh deploy.sh
```

- `--target` URL에 비밀번호를 쓰지 마세요(쓰면 거절됩니다). `ovftool`이 명령마다 vCenter 비밀번호를 물어봅니다.
- `--passphrase-env`를 쓰지 않으면 암호문구는 어디에도 들어가지 않으므로 seed ISO(`site-passphrase`)로 따로 전달해야 합니다.
- 한 가지 주의: 암호문구는 `ovftool`이 도는 동안 설치 PC의 프로세스 목록에서 보일 수 있습니다. 공용 PC에서는 쓰지 마세요.
- 사이트 코드(응답 파일을 gzip+base64한 문자열)가 길면 `WARN 사이트 코드가 ...자입니다`가 나옵니다. OVF 속성 길이 제한을 넘을 수 있으니 seed ISO 방식을 쓰세요. 사이트 코드만 보려면 `bp-deploy-client site-code --answer answer.yaml`.
- `custom` 토폴로지는 슬롯을 알 수 없어 `--deploymentOption`이 빠집니다(`WARN ... custom`). OVA의 기본 배포 옵션이 쓰입니다.
- 스크립트는 한 줄이라도 실패하면 거기서 멈춥니다. 어느 서버까지 만들어졌는지 vCenter에서 확인하고, 만들어진 VM은 지운 뒤 다시 실행하세요(`bp-deploy-client`는 이 경로에서 배포 기록 파일을 만들지 않습니다).

## 6. first-boot 확인

VM이 켜지면 각 VM이 스스로 F00~F90을 실행하고 약 15초 뒤 재부팅합니다. 서비스는 이 시점까지 모두 꺼져 있고 `bp-firstboot`만 돕니다.

VM에서(SSH 또는 콘솔):

```bash
bp-status           # 사람이 읽는 단계 표와 로그 위치
bp-status --json    # 배포 관리자가 읽는 형식
```

- 콘솔(`/etc/issue` 로그인 화면)에도 결과와 사이트 지문이 나옵니다. **모든 VM의 사이트 지문이 3장에서 적어 둔 값과 같은지** 봅니다.
- `bp-status`의 overall이 `done`이면 first-boot 완료입니다. 모든 VM이 `done`이 될 때까지 기다린 뒤 다음 장으로 갑니다(덜 끝난 VM이 있어도 cluster-join의 J00이 최대 30분 기다려 주지만, 미리 확인하는 편이 빠릅니다).
- `failed`면 13장.

## 7. cluster-join

컨트롤러 VM(응답 파일 `cluster.controller`, 기본은 Config DB master)에서 root로 실행합니다. 배포 관리자를 쓰면 11단계 [클러스터 구성 시작]이 같은 일을 합니다.

```bash
bp-cluster-join
```

실행 순서: J00(모든 노드 접속·first-boot `done`·BP 버전·시간 오차·이름 해석 확인, 지문 비교) → J10(Config DB 복제) → J15(Reporting DB 복제, 다른 호스트일 때만) → J20(Mongo replica set) → J30(Redis 상태 확인) → J40(Users Auth) → J50(BP 시작) → J60(nginx, keepalived) → J70(H&C 체크리스트를 만들고 **멈춤**).

- J70에서 멈추는 것은 오류가 아닙니다. 종료 코드 **7**이고 `bp-status`의 overall은 `waiting_operator`입니다.
- J10은 되돌리기 어려운 단계입니다(덤프·복원). slave에 이미 데이터가 있으면 종료 코드 8로 멈추고, 정말 필요할 때만 `--force J10`을 줍니다. 확인 없이 쓰지 마세요.
- `--check`를 붙이면 실제 변경 없이 바뀔 내용만 보여 줍니다.

## 8. H&C 등록과 확인

1. 컨트롤러의 체크리스트 파일을 엽니다.

```bash
cat /var/lib/bp-deploy/hc-checklist.md
```

2. 체크리스트대로 Service Provider의 `Hosts & Components`에서 호스트마다 `Add host`(Internal host name = 응답 파일 `hosts[].name`) → `Bring into service` → 켤 컴포넌트를 등록하고, Config Server·Portal이 없는 호스트는 `Mark as Disabled`로 둡니다. Users Auth 활성화, Redis Master 1대·Sentinel 전부 Up 확인, Elasticsearch가 있으면 Full Text Search 설정도 같은 파일에 적혀 있습니다.
3. 다 끝났으면 컨트롤러에서 확인 명령을 실행합니다(J80 복제 상태·웹 URL 재확인, J90 마무리). 배포 관리자는 12단계 [등록 완료]입니다.

```bash
bp-cluster-join --confirm hc
```

J70이 아직 끝나지 않았는데 이 명령을 쓰면 종료 코드 4로 거절됩니다. 먼저 `bp-cluster-join`을 실행하세요.

4. 로그인 확인: Service Provider 로그인, Agent Desktop(`https://<public_hostname>/agentdesktop`) 로그인, 내선 8001 안내멘트.

J90이 끝나면 컨트롤러에 `/etc/bp-deploy/cluster-release.json`(BP 버전, 이미지 이름)이 기록됩니다. 증설할 때 쓰는 기준입니다.

## 9. 정리: 비밀값이 남은 곳을 치우기

cluster-join(J90)이 끝나면 다음을 합니다.

| 항목 | 방법 |
| --- | --- |
| seed ISO 분리·삭제 | **암호문구 평문이 들어 있습니다.** 배포 관리자는 12단계 [seed ISO 분리·삭제]에서 지울 목록을 확인하고 [삭제 확인]. KVM 수동: `virsh domblklist <VM>`으로 장치 이름을 보고 `virsh change-media <VM> sda --eject`, 그다음 호스트에서 ISO 파일 삭제 |
| vApp 암호문구 삭제 (VMware OVF 속성) | vCenter에서 VM > 구성 > vApp 옵션의 `bp.site_passphrase`, `bp.site_passphrase_confirm` 값을 지웁니다 |
| 암호문구 보관 | 사이트 문서에 보관(필수). 잃어버리면 노드 추가 때 같은 비밀값을 만들 수 없습니다 |
| 설치 PC | 만들어 둔 `site-passphrase.txt`와 `deploy.sh` 환경 변수를 지웁니다 |

`bp-deploy purge-secrets`(VM 안의 비밀 파일 삭제)는 아직 구현되지 않았습니다. 실행하면 종료 코드 3과 "지원하지 않습니다" 안내가 나옵니다. `cfgserver.cfg`에는 BP 요구로 DB 비밀번호가 평문으로 남습니다.

## 10. 배치별 안내

### 10-1. single (개발기 1대 올인원)

- 응답 파일에 `hosts` 1개(`cluster` 섹션 없음), 또는 배포 관리자 4단계에서 `single` + 슬롯 `aio`(기본) / `aio-full`(Elasticsearch·InfluxDB까지)을 고릅니다.
- first-boot가 끝나 재부팅되면 `bp-cluster-join-local.service`가 `bp-cluster-join --local`로 J20, J40, J50, J60, J70을 **자동 실행**합니다. 손으로 `bp-cluster-join`을 실행할 필요가 없습니다.
- J70에서 멈추면(종료 코드 7, `waiting_operator`) 8장대로 `/var/lib/bp-deploy/hc-checklist.md`를 보고 등록한 뒤 다음을 실행합니다.

```bash
bp-cluster-join --local --confirm hc
```

- J70 대기 중에 VM을 재부팅해도 join-local은 BP를 다시 시작하지 않고 7로 끝납니다. 걱정하지 않아도 됩니다.
- 실패한 단계부터 다시: `bp-cluster-join --local --from J40`.
- 복제가 없으므로 J10, J15는 실행되지 않습니다.

### 10-2. 다중 클러스터 (schema v2, `clusters[]`)

클러스터 하나의 최대 검증 규모는 16대입니다. 그보다 크면 클러스터를 나눕니다. 층(클러스터)마다 관리실(Config DB, Mongo, Redis)이 따로 있다고 보면 됩니다.

- 시작 파일: `examples/answer-2clusters.yaml`. `schema_version: 2`, `clusters[]`에 클러스터마다 `name`, `topology`, `controller`, `public_hostname`, `cluster_cidr`, `vip`, `hosts`를 적습니다.
- 사이트 암호문구는 하나지만 비밀값은 **클러스터마다 다르게** 계산됩니다. 사이트 지문은 모든 VM에서 같습니다.
- 규칙: 클러스터 간 호스트명·IP·VIP·`virtual_router_id`가 겹치면 V-29 ERROR, 한 호스트가 두 클러스터에 속하면 V-30 ERROR, 한 클러스터가 16대(RTP 6대)를 넘으면 V-28 WARN.
- 배포는 한 번에 모두 해도 되고(`bp-deploy-client --ovftool-batch`는 모든 클러스터의 명령을 만들며 `--cluster-network c1=<포트 그룹>`으로 클러스터마다 네트워크를 정할 수 있습니다), 클러스터별로 해도 됩니다.
- **cluster-join은 클러스터마다 그 클러스터의 컨트롤러에서 따로 실행합니다.**

```bash
# c1 컨트롤러(c1-db1)에서
bp-cluster-join --cluster c1
bp-cluster-join --cluster c1 --confirm hc
# c2 컨트롤러(c2-db1)에서
bp-cluster-join --cluster c2
bp-cluster-join --cluster c2 --confirm hc
```

  자기 컨트롤러에 없는 클러스터 이름을 주면 종료 코드 3으로 거절됩니다(예: c1 컨트롤러에서 `--cluster c2`).
- 대규모 입력: 16대 이상은 VM마다 범주 3을 채우기 어려우므로 사이트 코드(`bp.answer_b64`) 또는 같은 seed ISO를 모든 VM에 연결합니다.
- 테넌트를 어느 클러스터에 둘지는 이 도구의 범위 밖입니다(BP 가이드의 테넌트 export/import).

### 10-3. 서버 추가 (증설)

운영 중인 클러스터에 **RTP 같은 짝이 없는 역할**의 서버를 더하는 절차입니다(N+1). DB, Mongo, Redis, Sentinel, Config Server처럼 짝이 있는 역할은 증설할 수 없고, 시도하면 V-27 ERROR로 멈춥니다. 비유하면 사무실에 책상을 한 줄 더 놓는 일이지, 기둥을 옮기는 일이 아닙니다.

1. 응답 파일 `hosts[]`에 새 서버(예: `bp-rtp3`)를 추가해 **새 파일**로 저장하고 `bin/bp-validate`로 검증합니다. 같은 이미지(같은 BP 버전)로 새 VM을 배포합니다. 배포 관리자는 왼쪽 목록 "증설" 화면에서 이미지 경로와 새 서버 줄(슬롯, 호스트명, IP, 배치)을 넣고 [검사] → [증설 시작]입니다.
2. 새 VM의 first-boot가 `done`이 될 때까지 기다립니다. first-boot는 새 서버만 설정합니다.
3. 컨트롤러에서 실행합니다.

```bash
bp-cluster-join --add-node bp-rtp3 --answer /root/answer-new.yaml
```

| 옵션 | 뜻 |
| --- | --- |
| `--add-node <이름>` | 증설할 서버(여러 번 지정 가능). 다른 옵션 `--from`, `--confirm`, `--local`, `--cluster`와 함께 쓸 수 없음 |
| `--answer <파일>` | 새 서버가 들어간 응답 파일(기본: 컨트롤러의 `/etc/bp-deploy/answer.yaml`) |
| `--image-release <파일>` | 새 이미지의 `bp-image-release` 파일. 없으면 새 서버의 `/etc/bp-image-release`를 SSH(키 인증)로 읽습니다 |
| `--placement <파일>` | 호스트명 → 물리 호스트. 이중화 짝이 같은 호스트에 있으면 V-31 경고 |
| `--check` | 실제 변경 없이 바뀔 내용만 보기 |

검사와 동작:

- **V-27**(ERROR): 짝이 있는 역할이면 멈춤.
- **V-32**(ERROR): 새 이미지의 BP 버전이 컨트롤러 `cluster-release.json`과 다르면 멈춤. 빌드 번호만 다르면(OS 패치) 경고만 합니다. 아무것도 바꾸지 않고 종료 코드 2입니다. 다른 버전이라면 같은 버전 이미지를 쓰세요.
- 통과하면 기존 노드의 `/etc/hosts`와 iptables에 새 서버를 반영합니다(설정 파일만 다시 쓰고 **서비스는 재시작하지 않습니다**), 새 서버에만 역할 단계를 실행하고 새 서버의 H&C 체크리스트만 출력합니다.
- 체크리스트대로 H&C에 등록합니다. 새 서버에서 한 번 `sp_servers.sh restart`가 실행됩니다.

미리 이미지 버전만 비교해 보려면 컨트롤러에서:

```bash
bp-deploy release-check --image-release-file <새 이미지의 bp-image-release 파일>
```

**업그레이드 뒤에는** 가이드의 BP 업그레이드 절차를 마친 다음 컨트롤러에서 기록을 갱신합니다. 그렇지 않으면 증설할 때 V-32가 계속 옛 버전을 기준으로 막습니다.

```bash
bp-deploy record-release                       # 설치된 servicepattern-core RPM 버전을 기록
bp-deploy record-release --bp-version 5.x.y    # RPM에서 읽을 수 없을 때 직접 지정
```

이전 기록은 `cluster-release.json`의 `history`에 남습니다.

## 11. 명령 요약

| 어디서 | 명령 | 용도 |
| --- | --- | --- |
| 설치 PC | `bin/bp-validate answer.yaml [--passphrase-file F] [--placement F] [--json]` | 응답 파일 검증 |
| 설치 PC | `tools/make-seed-iso answer.yaml --passphrase-file F --out seeds/ [--only 이름]` | KVM seed ISO |
| 설치 PC | `bp-deploy-client --ovftool-batch --answer ... --ova ... --target ... --datastore ... --network ...` | ovftool 일괄 명령 |
| 설치 PC | `bp-deploy-client site-code --answer answer.yaml` | 사이트 코드(`bp.answer_b64`) 출력 |
| 설치 PC | `bp-deploy-client cleanup --ledger <deploy-ledger.json> ...` | 배포 실패 정리(13-4) |
| 각 VM | `bp-status [--json]` | 단계 상태, 로그 위치 |
| 각 VM | `bp-firstboot [--rerun 단계] [--force 단계] [--check] [--debug]` | first-boot 다시 실행 |
| 컨트롤러 | `bp-cluster-join [--from 단계] [--confirm hc] [--local] [--cluster 이름] [--force 단계] [--check] [--debug]` | cluster-join |
| 컨트롤러 | `bp-cluster-join --add-node 이름 [--answer F] [--image-release F] [--placement F]` | 증설 |
| 컨트롤러 | `bp-deploy record-release` / `release-check` | 릴리스 기록 갱신 / V-32 비교 |

## 12. 로그와 상태는 어디에 있나

| 무엇 | 위치 |
| --- | --- |
| first-boot 로그 | VM `/var/log/bp-deploy/firstboot.log` |
| cluster-join 로그 | 컨트롤러 `/var/log/bp-deploy/join.log` |
| 마지막 실행 요약 | VM `/var/lib/bp-deploy/report.json` (`result`, `exit_code`, `failed_step`, `error`, `next_action`, `site_fingerprint`) |
| 단계별 상태 | VM `/var/lib/bp-deploy/state/<단계>.json` (`status`: pending, running, done, failed, skipped, waiting_operator) |
| 한눈에 보기 | `bp-status` (사람용), `bp-status --json` |
| 로그인 화면 | 콘솔 `/etc/issue`에 결과·실패 단계·다음 할 일 |
| first-boot 서비스 로그 | `journalctl -u bp-firstboot -b` |
| H&C 체크리스트 | 컨트롤러 `/var/lib/bp-deploy/hc-checklist.md` |
| 이미지 정보 | VM `/etc/bp-image-release`, 컨트롤러 `/etc/bp-deploy/cluster-release.json` |
| 변경 전 원본 설정 | VM `/var/lib/bp-deploy/backup/<시각>/` |
| 배포 관리자 로그 | `%LOCALAPPDATA%\bp-deploy-manager\logs\manager.log` |
| 배포 기록 | 프로젝트 폴더 `deploy-ledger.json`, 작업 상태 `jobs/` |

비밀값(암호문구, 비밀번호)은 이 파일들에 남지 않도록 되어 있습니다. 현장에서 지원팀에 보낼 때는 `bp-status --json` 출력, `report.json`, 실패 단계의 `state/<단계>.json`, `journalctl -u bp-firstboot -b`의 끝 200줄을 보내면 됩니다.

## 13. 실패했을 때 할 일

### 13-1. 종료 코드

콘솔과 로그에는 세 줄 형식으로 나옵니다.

```
[F45 mariadb] 실패 (종료 코드 4)
무엇이: ...
왜: ...
다음 할 일: ...
로그: /var/log/bp-deploy/firstboot.log
```

**"다음 할 일" 줄이 가장 정확한 안내입니다.** 아래 표는 코드별 큰 방향입니다.

| 코드 | 뜻 | 비유 | 먼저 할 일 |
| --- | --- | --- | --- |
| 0 | 성공 | | |
| 2 | 검증 실패(V-xx ERROR). **아무것도 바꾸지 않았습니다** | 접수 창구에서 서류가 반려됨. 공사는 시작도 안 했다 | 화면의 `ERROR V-xx ...` 줄과 `→` 다음 할 일을 고치고 같은 명령을 다시 실행. 응답 파일은 `bin/bp-validate`로 미리 확인 |
| 3 | 입력 없음(seed ISO, OVF 속성, 비밀 값 또는 잘못된 명령 옵션) | 번호표를 안 들고 왔다 | VM에 seed ISO가 연결됐는지(`virsh domblklist`), vCenter 속성이 채워졌는지 확인. 30초 간격 10회 기다린 뒤에도 없을 때 나옵니다. 연결한 뒤 `systemctl start bp-firstboot`. 명령이면 옵션 철자 확인. cluster-join이면 first-boot가 `done`인 VM인지 |
| 4 | 단계 실행 실패 | 공사 중 배관이 터졌다 | 로그에서 실패 단계(`[F45 ...]`)와 "다음 할 일"을 읽고 원인을 고친 뒤 그 단계부터 다시(13-3) |
| 5 | 잠금: 다른 실행이 `/run/bp-deploy.lock`을 잡고 있음 | 같은 방에 다른 시공팀이 이미 들어가 있다 | `bp-status`로 진행 중인 작업을 보고 끝나기를 기다린 뒤 다시 실행. 같은 명령을 두 창에서 동시에 치지 마세요 |
| 6 | 다른 노드 대기 시간 초과, 또는 사이트 지문 불일치(V-23) | 다른 팀이 오지 않아 기다리다 돌아왔다 / 팀마다 도면 사본이 다르다 | 어느 노드인지 메시지에 나옵니다. 아직 first-boot 중이면(`bp-status`) 끝난 뒤 `bp-cluster-join`을 다시 실행. 지문이 다르면 그 VM의 입력(IP, 호스트명, 범주 2~4 값)이 다른 것이므로 메시지의 필드를 고치고(VM을 다시 만들거나 seed ISO 교체) first-boot부터 다시 |
| 7 | **운영자 확인 필요. 오류가 아닙니다** | 검수 대기. 사람이 도장 찍을 차례 | J70에서 멈춘 경우 8장대로 H&C 등록 후 `bp-cluster-join --confirm hc`. 이미지 제작에서 나오면 재부팅 후 같은 명령을 다시 실행 |
| 8 | 되돌리기 어려운 단계를 `--force` 없이 실행하려 함 | 금고 문은 열쇠가 하나 더 있어야 열린다 | 메시지가 말하는 이유(이미 데이터 있음)를 먼저 읽습니다. DB 데이터를 지워도 되는 게 **확실할 때만** `--force <단계>`(예: `bp-firstboot --rerun F80 --force F80`, `bp-cluster-join --from J10 --force J10`). 배포된 VM에서 `bp-image-build`·`bp-image-seal`을 실행해 8이 나왔다면 그대로 두세요(이미지 빌드용 VM이 아닙니다) |

배포 관리자는 VM의 종료 코드를 읽어 같은 "다음 할 일"을 화면(10~12단계)에 보여 줍니다.

### 13-2. 증상별 빠른 안내

| 증상 | 원인(비유) | 할 일 |
| --- | --- | --- |
| 콘솔에서 first-boot가 입력을 못 찾고 계속 기다림 | seed ISO를 안 붙였거나 레이블이 다름(번호표 없음) | ISO 연결 확인 후 `systemctl start bp-firstboot` |
| `V-21` first-boot 실패 | 응답 파일 `bp_version`과 이미지에 설치된 BP 버전이 다름(양식 버전 불일치) | 응답 파일 `site.bp_version`을 이미지 버전에 맞추거나 맞는 이미지로 다시 배포 |
| `V-05` | VM이 받은 노드 이름이 응답 파일에 없음(번호표가 명부에 없음) | 호스트명 철자, seed ISO 파일 이름과 VM 짝 확인 |
| F45(MariaDB)에서 실패 | DB가 안 올라옴(배관 막힘) | `journalctl -u mariadb`, 디스크 여유, `/var/lib/mysql` 상태 확인 후 `bp-firstboot --rerun F45` |
| F80(dbCreate.sh) 코드 8 | sp_config에 이미 데이터가 있음 | 데이터를 지워도 되는지 확인. 새 설치 실패 재시도라면 `--rerun F80 --force F80` |
| J00 코드 6 "대기 시간 초과" | 늦게 켠 VM이 아직 공사 중 | 해당 VM `bp-status`가 `done`이 되면 `bp-cluster-join` 다시 |
| J00 SSH 접속 실패(VM을 같은 IP로 다시 만든 직후) | 컨트롤러가 옛 VM의 SSH 호스트 키를 기억함(이사 간 집에 옛 열쇠를 가져온 것) | 컨트롤러에서 `ssh-keygen -R <IP>` 후 다시 실행(OI-44, 랩 확인 중) |
| J10 코드 8 | slave에 이미 데이터가 있음 | slave가 정상 복제 중이면 건너뜁니다. 아니라면 데이터를 지워도 되는지 확인 후 `--force J10` |
| J50 이후 Config Server가 안 뜸 | 선행 서비스(DB, Mongo, Redis)가 아직 | `bp-status`, `join.log` 확인 후 `bp-cluster-join --from J50` |
| `bp-cluster-join --confirm hc`가 코드 4 | J70이 아직 안 끝남 | 먼저 `bp-cluster-join`으로 J70까지 실행 |
| 10단계에서 VM이 `실패` | 4번 코드와 같음. 화면에 단계·오류·다음 할 일이 나옴 | 13-3, 13-4 |
| 배포 [409] `ledger_not_empty` 같은 오류 | 이전 배포에서 만든 자원이 아직 남아 있음 | 이전 배포를 정리(13-4)한 뒤 다시 [배포] |

### 13-3. 고쳐서 다시 실행하기

원인을 고친 뒤 **실패한 단계부터** 이어서 합니다. 끝난 단계는 다시 돌려도 바뀌는 것이 없습니다(멱등성). 실패한 단계 뒤의 단계는 실행되지 않으며 `bp-firstboot.service`는 꺼지지 않으므로, 재부팅이나 `systemctl start bp-firstboot`로도 이어집니다.

```bash
bp-status                          # 어디서 실패했는지
bp-firstboot --rerun F45           # 이 단계만 다시 (쉼표로 여러 단계: F45,F50)
bp-firstboot --rerun F80 --force F80   # 되돌리기 어려운 단계는 --force가 필요 (확인 후에만)
bp-firstboot --check               # 실제 변경 없이 바뀔 내용만 보기
bp-firstboot --debug               # 자세한 출력(ansible -vv)
bp-cluster-join --from J20         # J20부터 다시 (J70까지)
bp-cluster-join --from J80         # H&C 확인 단계부터(J70이 대기 상태일 때)
bp-cluster-join --local --from J40 # single
```

- `--rerun F00` / `F05`는 입력 수집·검증만 다시 합니다.
- 단계 ID가 틀리면 종료 코드 3과 안내가 나옵니다(F00, F05, F10~F90 / J00~J90).
- 입력을 다시 읽을 수 없는 상태(seed ISO를 이미 분리함)에서 `--rerun`을 쓰면 이전에 만든 `/etc/bp-deploy` 파일로 계속합니다.
- `--from`과 `--confirm hc`는 함께 쓸 수 없습니다.

### 13-4. 배포 실패 정리: 세 가지 선택

배포 관리자는 이번 배포에서 **자기가 만든 자원만** `deploy-ledger.json`에 기록합니다. 실패하면 셋 중 하나를 고릅니다.

| 선택 | 언제 | 하는 일 |
| --- | --- | --- |
| 이어서 하기 (기본) | 원인을 고쳤고 VM은 쓸 수 있을 때 | 실패한 VM의 실패 단계부터 다시. 10단계 VM 줄의 [재시도(이어서 하기)] |
| 실패한 VM만 다시 만들기 | 그 VM이 망가졌을 때 | 그 VM과 디스크를 지우고 처음부터 다시 배포. 10단계 VM 줄의 [이 VM만 다시 만들기] |
| 이번 배포 전체 정리 | 처음부터 다시 하고 싶을 때 | ledger에 적힌 자원만 지움. 10단계 아래 [이번 배포 전체 정리] |

안전장치:

- 지우기 전에 **지울 목록**(종류, 이름, 위치, 상태)을 보여 주고, [삭제 확인]을 눌러야 지웁니다. 목록을 읽고 확인하세요.
- **이름이 같아도 ledger에 없는 VM은 지우지 않습니다**(다른 사람이 만든 VM 보호). 삭제는 이름이 아니라 하이퍼바이저가 준 고유 ID(`ref`)로 합니다.
- **cluster-join이 시작된 뒤에는 "전체 정리"가 막힙니다.** DB 복제가 걸린 상태에서 일부만 지우면 더 꼬이기 때문입니다. 이때는 실패 단계부터 [이어서 하기]만 가능합니다.
- "VM만 다시 만들기"로 같은 IP에 VM을 다시 만들면 컨트롤러의 SSH 호스트 키 때문에 J00이 실패할 수 있습니다(13-2의 `ssh-keygen -R`).
- 이 기록을 직접 고치거나 지우지 마세요.

**명령행으로 정리**(`bp-deploy-client cleanup`): 기본은 미리보기이고, 목록을 확인한 뒤 `--confirm-delete <deploy_id>`를 붙여야 지웁니다.

```bash
# 1) 미리보기: 아무것도 지우지 않습니다
bp-deploy-client cleanup --ledger <프로젝트 폴더>/deploy-ledger.json
# 2) 목록을 확인하고, 화면에 안내된 deploy_id를 그대로 붙여 실행
bp-deploy-client cleanup --ledger <프로젝트 폴더>/deploy-ledger.json \
  --hypervisors hypervisors.yaml --confirm-delete <deploy_id>
# 한 슬롯만(실패한 VM만 다시 만들기)
bp-deploy-client cleanup --ledger <프로젝트 폴더>/deploy-ledger.json \
  --hypervisors hypervisors.yaml --slot db3 --confirm-delete <deploy_id>
```

`hypervisors.yaml`은 하이퍼바이저 ID(ledger의 `hypervisor_id`)별 삭제 방법입니다. **비밀번호는 쓰지 않습니다**(쓰면 거절됩니다).

```yaml
kvm-01: {type: kvm, ssh: root@kvm1.example.com}   # SSH 키 로그인. 비밀번호 입력창 없음
```

- KVM은 SSH 키로 `virsh`를 실행합니다. 스토리지 풀 밖의 파일은 지우지 않습니다.
- VMware(`type: exec`)는 삭제 도우미 명령이 따로 필요한데 이 저장소에는 포함되어 있지 않습니다. VMware 정리는 배포 관리자 화면에서 하세요.
- 일부가 실패하면 종료 코드 4와 함께 실패한 항목이 ledger에 `delete_failed`로 남습니다. 원인을 고친 뒤 같은 명령을 다시 실행하면 남은 것만 지웁니다.
- `ref`가 없는 항목은 기록만 닫습니다. 같은 이름의 VM이 남아 있으면 직접 확인하세요.

## 14. 현장 점검표

- [ ] 응답 파일 `bp-validate` ERROR 0건, 사이트 지문 기록
- [ ] 사이트 암호문구를 사이트 문서에 보관
- [ ] 모든 VM first-boot `done`, 콘솔 사이트 지문이 모두 같음
- [ ] 컨트롤러 `bp-cluster-join`이 J70에서 7로 멈춤(오류 아님)
- [ ] H&C 등록 완료 후 `bp-cluster-join --confirm hc` 성공(J80, J90)
- [ ] Service Provider, Agent Desktop 로그인, 내선 8001 안내멘트
- [ ] seed ISO 분리·삭제, vApp 암호문구 값 삭제, 설치 PC의 암호문구 파일 삭제
- [ ] 컨트롤러에 `cluster-release.json`이 있음(증설 대비)

## 15. 아직 안 되는 것

문서나 화면에서 보일 수 있지만 현재 버전에서 동작하지 않는 것입니다.

- `bp-deploy-client new`, `bp-deploy-client import`(CSV): "지원하지 않습니다"(종료 코드 3). 예시 파일을 고쳐 쓰세요.
- 배포 관리자 1단계 설치 정보 시트(CSV) 가져오기, 12단계의 체크리스트 화면 표시: 아직 없음. 체크리스트는 컨트롤러 파일을 보세요.
- `bp-deploy purge-secrets`, `bp-deploy install-cert`: 아직 구현되지 않음. 정식 인증서는 `secrets.input.yaml`의 `tls.server_pem`으로 미리 넣습니다.
- `bp-deploy-client cleanup`의 VMware 삭제(도우미 명령 필요).
- 배포 관리자가 seed ISO를 cluster-join 뒤에 **자동으로** 분리하지는 않습니다(OI-47). 12단계 [seed ISO 분리·삭제]를 직접 누르세요.
- `[추정]`·확인 필요 항목 목록은 `docs/open-items.md`에 있습니다.
