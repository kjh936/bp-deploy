# BP 골든 이미지 배포 스크립트 설계서

Dec 14, 2026 · @지짱

## 개요

Bright Pattern(BPCC) 온프레미스를 **골든 이미지 1개 + 사이트 응답 파일 1개**로 배포하는 도구(`bp-deploy`)의 설계서입니다. 이 문서만 보고 Sonnet이 코드를 작성할 수 있도록 파일 구조, 입력 스키마, 모듈 계약, 실행 순서, 테스트 기준을 정의합니다.

**목표**

- VMware(OVA)와 KVM(qcow2)에서 같은 이미지와 같은 응답 파일 형식을 사용한다.
- 배포 모드 `single`(1대 올인원)과 `ha`(이중화)를 지원하고, `ha`에서는 서버마다 역할과 위치(master/slave/arbiter)를 지정한다.
- 각 VM은 첫 부팅 때 자기 설정만 적용하고(first-boot), 서버 간 연결(DB 복제, Mongo replica set, Redis Sentinel)은 모든 VM이 뜬 뒤 한 번 실행한다(cluster-join).
- 잘못된 입력은 설정을 적용하기 전에 막는다.

**범위 밖**

- OS 설치 자체, BP 라이선스, 테넌트·트렁크·시나리오 설정, 업그레이드 자동화.
- Service Provider의 `Hosts & Components` 등록 자동화. 공식 가이드에 API가 없어 v1은 체크리스트를 생성하고 사람이 등록한다('미확정 항목과 출처' 장 참고).

**용어**

| 용어 | 뜻 |
| --- | --- |
| 골든 이미지 | OS 튜닝과 BP·서드파티 RPM 설치까지 끝내고, 서비스는 꺼 두고, 서버 고유값을 지운 VM 이미지 |
| 응답 파일 | 사이트 전체 서버 목록·역할·DB 짝 관계를 담은 `answer.yaml`. 모든 VM에 같은 파일을 넣는다 |
| 비밀 파일 | 비밀번호·키를 담은 `secrets.`input.yaml. 응답 파일과 분리해 seed ISO로 전달하거나, 비밀 파일 없이 사이트 암호문구에서 계산한다 |
| 노드 식별값 | 이 VM이 응답 파일의 어느 서버인지 알려 주는 값(`node_name`). OVF 속성이나 cloud-init `meta-data`로 받는다 |
| 컨트롤러 | cluster-join을 실행하는 서버. 응답 파일 `cluster.controller`로 지정(기본값: Config DB master) |

**비유로 보는 전체 구조**: 골든 이미지는 "빈 신청서 양식", 응답 파일은 "미리 받아 둔 작성 내용", 노드 식별값은 "이 양식이 몇 번 신청자 것인지 적힌 번호표"입니다. first-boot는 번호표를 보고 자기 칸만 옮겨 적고, cluster-join은 모든 신청서가 모인 뒤 서로를 이어 주는 마지막 결재입니다.

전체 흐름은 "실행 순서" 장의 "전체 흐름" 다이어그램에서 한눈에 볼 수 있습니다. 공식 가이드에 없는 내용은 **\[추정\]**으로 표시했습니다.

## 사전 조건과 골든 이미지 빌드

설치 가이드는 **패키지별 설치 명령은 대부분 담고 있지만, OS 전체 업데이트·버전 고정·오프라인 저장소 같은 "이미지 공장" 관점의 절차는 없습니다.** 그래서 이미지 빌드 스크립트(`bp-image-build`)가 아래 빠진 부분을 채웁니다.

### 설치 가이드가 다루는 것과 빠진 것

| 항목 | 가이드 포함 여부 | 가이드 내용 | 이미지 빌드에서 보완할 점 |
| --- | --- | --- | --- |
| BP RPM 설치 | 포함 | `servicepattern-core`, `servicepattern-web` 2종을 `yum --nogpgcheck localinstall`로 설치. RPM은 파트너 담당자에게 받음 | RPM 파일명·버전을 빌드 입력값으로 받고 설치 후 `rpm -q`로 검증 |
| OS 전체 업데이트(`dnf update`) | 부분 | Java 설치 절차 첫 줄, FFmpeg 절차(`dnf update -y`)에만 등장. 독립된 "OS 패치" 단계는 없음 | 빌드 시작 시 `dnf -y update` 1회 후 재부팅, 결과 커널이 RHCK인지 확인 |
| OS 최소 요건 | 포함 | OL 9.6 이상, RHCK(UEK 불가), x64, SELinux 비활성, NTP, sysctl·limits 값 | RHCK 전환·SELinux 비활성 **명령**은 가이드에 없음 → `grubby --set-default`, `/etc/selinux/config` 수정 \[추정\] |
| Java 11 | 포함 | `dnf install java-11-openjdk java-11-openjdk-devel java-11-openjdk-headless` | 그대로 사용 |
| MariaDB 10.6 | 포함 | 공식 repo 스크립트 → `MariaDB-server/client/backup` 설치, `my.cnf` 값, 계정 3종, tz 로드 | 설치만 이미지에서, **계정·tz·server-id는 first-boot에서** (데이터 디렉터리를 비워 둬야 하므로) |
| MongoDB 7.0 | 포함 | repo 파일 → `mongodb-org` 설치, bind 해제, wiredTiger | 서드파티 소프트웨어 페이지는 4.4라고 해 **버전이 상충**함. v1은 7.0으로 고정하고 BP에 확인 필요 |
| Redis 7 + Sentinel | 포함 | remi repo → `dnf install --enablerepo remi @redis:remi-7.2 (가이드 예시는 @redis:7이지만 최소 7.2를 보장하려고 스트림 고정. 설치 후 redis-server --version이 7.2 이상인지 검사 [추정: remi 스트림 이름은 빌드 때 dnf module list로 확인])` | 그대로 사용, 서비스는 disable |
| Nginx | 포함 | nginx.org mainline repo → `dnf install nginx` | 그대로 사용 |
| iptables, firewalld 중지 | 포함 | `iptables-services` 설치, firewalld mask | 그대로 사용 |
| keepalived(VRRP) | 포함 | `yum install keepalived` | 그대로 사용, disable |
| Users Auth | 부분 | "Users Auth RPM"을 config 서비스 호스트에 설치하라고만 함. RPM 이름·입수처 없음 | 빌드 입력값으로 RPM 경로 받기 |
| Elasticsearch 8.3.2 | 포함 | rpm import·설치, xpack 설정, Elastic Sync python 의존성 | 별도 `elastic` 역할. 이미지에는 설치만 하고 disable |
| 폰트, FFmpeg, InfluxDB | 포함 | MS Core·IPA Mincho, RPM Fusion, influxdb repo | 폰트는 필수, FFmpeg·InfluxDB는 빌드 옵션 |
| monit(자동 재시작) | 부분 | 서드파티 사용 권장, 샘플 경로만 안내 | 빌드 옵션으로 설치 \[추정\] |
| 오프라인(폐쇄망) 저장소 | 없음 | 모든 절차가 인터넷 repo 전제 | 빌드 시 받은 RPM을 이미지 안 로컬 repo(`/opt/bp-repo`)로 보관 \[추정\] |
| 패키지 버전 고정 | 없음 | 없음 | `dnf versionlock`으로 MariaDB·Mongo·Redis·Java 고정 \[추정\] |

가이드 안에서 서로 다른 값도 있으니 아래처럼 정리합니다.

- 예약 포트: 첫 호스트 설치 페이지는 `45000-45300`, OL9 사전 요구사항 페이지는 `45000-45500`. **넓은 쪽(45000-45500)을 사용**합니다.
- `fs.file-max`: 100000 vs 2097152. **OL9 페이지 값(2097152)을 사용**합니다.
- MongoDB: 7.0(설치 페이지) vs 4.4(서드파티 페이지, Power Dialer는 4.4 필수라고 기재). BP 확인 전까지 7.0.

### 골든 이미지 빌드 절차 (`bp-image-build`)

빌드는 깨끗한 OL 9.6 이상 VM 1대에서 실행하고, 각 단계는 다시 돌려도 결과가 같아야 합니다.

1. OS 확인: `/etc/oracle-release` 9.6 이상, `uname -r`에 `uek`가 없을 것(RHCK), x86\_64.
2. `dnf -y update` 후 재부팅. RHCK가 기본 커널인지 다시 확인. dracut-config-generic 설치 후 dracut -f --regenerate-all로 VMware·KVM 드라이버를 모두 담은 initramfs를 만든다.
3. SELinux 비활성(`/etc/selinux/config`에 `SELINUX=disabled`), firewalld 중지·mask, `iptables-services` 설치.
4. 커널 파라미터를 `/etc/sysctl.d/90-bp.conf`로 배포: `kernel.core_pattern = /usr/tmp/core.%e.%p`, `net.ipv4.tcp_syn_retries = 2`, `net.ipv4.ip_local_reserved_ports = 45000-45500`, `fs.file-max = 2097152`, `fs.inotify.max_user_watches = 65536`, vm.max\_map\_count = 262144(MongoDB 6.0 이상과 Elasticsearch 요구값).
5. `/etc/security/limits.d/service_pattern_limits.conf`: `* soft core unlimited`, `spuser soft nofile 8192`, `spuser hard nofile 8192`.
6. 폰트(MS Core, IPA Mincho) 설치 후 `fc-cache -f /usr/share/fonts/`.
7. Java 11, MariaDB 10.6, MongoDB 7.0, Redis 7.2(remi 스트림 고정), Nginx, keepalived, chrony 설치. 선택: Elasticsearch, InfluxDB, FFmpeg, monit.
8. BP RPM(`servicepattern-core`, `servicepattern-web`, Users Auth, 선택: List API) 설치.
9. `bp-deploy` 도구를 `/opt/bp-deploy`에 설치하고 `bp-firstboot.service`를 enable.
10. **모든 서비스 disable**: mariadb, mongod, redis, redis-sentinel, nginx, keepalived, elasticsearch, users-auth, 그리고 BP 서비스 전부. BP 설치 스크립트가 모든 컴포넌트를 자동 시작으로 등록하므로 반드시 끈다.
11. 봉인(seal) 단계 실행: 아래 목록.
12. 내보내기: KVM은 `qemu-img convert -c -O qcow2`, VMware는 OVF 속성을 넣은 `.ovf`를 `ovftool`로 OVA로 만든다.

### 봉인(seal) 단계에서 지우는 것

봉인을 빼먹으면 복제한 VM들이 같은 신분증을 들고 다니게 됩니다. 예를 들어 machine-id가 같으면 DHCP·로그 수집에서 두 서버가 한 대로 보이고, MariaDB 데이터 디렉터리가 남아 있으면 모든 DB가 같은 내부 ID로 시작해 복제가 꼬입니다.

| 대상 | 처리 |
| --- | --- |
| `/etc/machine-id` | 빈 파일로 truncate(삭제하지 않음) |
| /var/lib/dbus/machine-id, /var/lib/systemd/random-seed | dbus machine-id는 심볼릭 링크면 두고(OL9 기본은 /etc/machine-id 링크) 실제 파일일 때만 삭제. random-seed는 삭제(VM마다 난수 씨앗이 같아지는 것 방지) |
| SSH host key | `/etc/ssh/ssh_host_*` 삭제(첫 부팅 시 재생성) |
| NetworkManager 연결 프로파일 | `/etc/NetworkManager/system-connections/*` 삭제 |
| MariaDB 데이터 | `/var/lib/mysql/*` 비우기(패키지 버전에 따라 설치 때 시스템 테이블이 미리 만들어질 수 있으므로 항상 비움. 초기화는 F45가 mariadb-install-db로 다시 함) |
| MongoDB 데이터 | `/var/lib/mongo/*` 비우기 |
| Redis 데이터 | `/var/lib/redis/*` 비우기 |
| BP 설정 | `/etc/servicepattern/Configuration.cfg`, `cfgserver.cfg`, `server.pem`을 RPM 기본값으로 되돌림 |
| 로그·이력 | `/var/log/servicepattern/*`, `/var/log/bp-deploy/*`, journal, `/root/.bash_history` |
| bp-deploy 상태 | `/var/lib/bp-deploy/*`, `/etc/bp-deploy/*` 비우기 |
| 패키지 캐시 | `dnf clean all` |

KVM은 `virt-sysprep`로 대부분 처리되지만 BP·DB 항목은 직접 지워야 하므로, `bp-image-seal` 스크립트 하나로 두 플랫폼을 똑같이 처리하고 KVM에서는 추가로 `virt-sysprep --operations machine-id,ssh-hostkeys,logfiles`를 돌립니다.

## 디렉터리 구조와 산출물

구현 언어는 **Ansible(ansible-core) + 얇은 Python 입력 도구**로 정합니다(2026-12-14 결정). 비유하면 Python은 주문서를 받아 확인하고 작업 지시서(inventory)를 쓰는 접수 창구이고, Ansible은 그 지시서대로 각 서버를 시공하는 팀입니다. 서버 설정은 Ansible 모듈(`template`, `systemd`, `dnf`, `community.mysql`, `community.mongodb` 등)로 '원하는 상태'를 선언하고, 모듈이 없는 작업만 `command`로 호출합니다.

- **Python이 맡는 일 (F00, F05)**: 입력 수집(OVF 속성, seed ISO), 암호문구 → 비밀값 계산, V-xx 검증, `inventory.yml`·`group_vars`·`host_vars` 생성. 서버 설정을 바꾸는 코드는 Python에 두지 않습니다.
- **Ansible이 맡는 일**: F10\~F90(`firstboot.yml`, 각 VM에서 `-c local`), J00\~J90(`cluster-join.yml`, 컨트롤러에서 SSH), 증설(`add-node.yml`), 이미지 빌드·봉인(`image-build.yml`, `image-seal.yml`).
- **패키지**: `ansible-core`(OL9 AppStream), `python3-pyyaml`, `python3-jinja2`, `python3-cryptography`, `python3-PyMySQL`, `python3-pymongo` \[추정: 패키지명·저장소 확인 필요\]. 이미지 빌드 B50에서 설치합니다.
- **컬렉션**: `ansible.posix`, `community.general`, `community.mysql`, `community.mongodb`를 `ansible-galaxy collection download`로 받아 `ansible/collections/`에 묶어 넣습니다. 현장에서는 인터넷 없이 동작합니다.
- **명령은 그대로**: 운영자는 지금처럼 `bp-firstboot`, `bp-cluster-join`, `bp-validate`만 씁니다. 진입점이 내부에서 Python 입력 단계 → `ansible-playbook` 순으로 호출하므로 Ansible 명령을 직접 칠 필요가 없습니다.
- **템플릿**: `*.j2`는 각 role의 `templates/`로 옮깁니다. 아래 "템플릿 → 대상 파일" 표의 파일 이름과 대상은 그대로입니다.

```
/opt/bp-deploy/
├── bin/
│   ├── bp-deploy             # 관리 명령: purge-secrets, release-check 등
│   ├── bp-firstboot          # systemd 1회 실행 진입점 (Python 입력 → ansible-playbook)
│   ├── bp-cluster-join       # 컨트롤러에서 1회 실행 (single은 --local)
│   ├── bp-validate           # 응답 파일만 검증 (배포 전 PC에서도 실행)
│   ├── bp-status             # 단계별 상태·로그 위치 출력
│   ├── bp-image-build        # 골든 이미지 빌드 (image-build.yml 호출)
│   └── bp-image-seal         # 이미지 봉인 (image-seal.yml 호출)
├── bpdeploy/                 # Python 입력 도구 (F00, F05만)
│   ├── cli.py                # argparse, 하위 명령 분기, ansible-playbook 호출과 종료 코드 변환
│   ├── inputs.py             # 입력 수집: seed ISO, OVF ovfEnv, guestinfo.bp.*, NoCloud
│   ├── ovf.py                # OVF 속성 → answer.yaml 변환
│   ├── model.py              # 응답 파일 → dataclass, 프리셋·토폴로지 전개
│   ├── derive.py             # 암호문구 → Scrypt 마스터 키 → HKDF 비밀값, HMAC 사이트 지문
│   ├── validate.py           # 검증 규칙 (V-xx)
│   ├── roles.py              # 역할 카탈로그 로딩, 노드별 역할 계산
│   └── inventory.py          # inventory.yml + group_vars + host_vars + ansible-secrets.yml 생성
├── ansible/
│   ├── ansible.cfg           # 로컬 컬렉션 경로, 콜백, log_path
│   ├── playbooks/
│   │   ├── firstboot.yml     # F10~F90, -c local, 태그 = 단계 ID
│   │   ├── cluster-join.yml  # J00~J90, SSH (deploy 키)
│   │   ├── add-node.yml      # 증설 (--add-node)
│   │   ├── image-build.yml   # B20~B70
│   │   └── image-seal.yml    # B80 봉인
│   ├── roles/                # bp_identity, bp_network, bp_mariadb, bp_mongo ... ('스크립트 모듈 설계' 장)
│   │   └── <role>/{tasks,templates,handlers,defaults}/
│   ├── callback_plugins/
│   │   └── bp_state.py       # 단계 상태 JSON, report.json, 콘솔·/etc/issue 표시
│   └── collections/          # 오프라인 번들: ansible.posix, community.general,
│                             #   community.mysql, community.mongodb
├── catalog/
│   ├── roles.yaml            # 역할 → 서비스·템플릿·포트 ('역할 정의' 장), rtp_port_range 등 상수
│   ├── presets.yaml          # 가이드 권장 배치 프리셋
│   └── topologies.yaml       # 토폴로지·슬롯 정의 (배포 마법사)
├── systemd/
│   ├── bp-firstboot.service
│   └── bp-cluster-join-local.service   # single 전용 oneshot (bp-cluster-join --local)
├── packaging/
│   ├── bp.ovf.j2             # OVF 디스크립터 (ProductSection, DeploymentOptionSection)
│   ├── ks/bp-ol9.ks          # OL9 킥스타트
│   └── packer/bp-ol9.pkr.hcl # Packer 템플릿 (KVM 빌드 → qcow2·OVA)
├── tools/
│   ├── make-seed-iso         # VM별 NoCloud seed ISO 생성
│   └── export-image          # qemu-img convert, ovftool로 qcow2·OVA 내보내기, 체크섬
├── client/bp-deploy-client   # 운영자 PC용 명령행 입력 도구
├── manager/                  # Windows 배포 관리자 (bp-deploy-manager.exe)
│   ├── app.py                # FastAPI, 127.0.0.1 + 토큰, 브라우저 열기
│   ├── api/                  # 프로젝트, 검증, 배포, 작업 상태 API
│   ├── hypervisor/kvm.py     # SSH(paramiko): 풀·네트워크 조회, 업로드, virt-install
│   ├── hypervisor/vmware.py  # pyVmomi: ImportVApp, OVF 속성, guestinfo.bp.*, 디스크·사양 변경
│   ├── seediso.py            # pycdlib로 NoCloud seed ISO 생성
│   ├── jobs.py               # 백그라운드 작업, 진행 상태 저장
│   ├── ledger.py             # deploy-ledger.json: 만든 자원 기록, 실패 시 정리
│   ├── release.py            # cluster-release.json: 이미지·BP 버전 기록 (V-32)
│   ├── imagebuild.py         # 빌드 서버에 SSH로 bp-image-build(B00~B90) 실행
│   ├── vmssh.py              # deploy_ssh 키로 VM 접속, bp-status, bp-cluster-join
│   ├── web/                  # 정적 HTML·JS 화면 (12단계 마법사)
│   └── packaging/manager.spec  # PyInstaller 단일 exe
├── examples/
│   ├── answer-single.yaml, answer-ha6-lab.yaml, answer-ha10-min.yaml
│   └── secrets.input.example.yaml
└── tests/
    ├── python/               # pytest, fixtures/, golden/
    ├── lint/                 # ansible-lint, yamllint 설정
    └── molecule/             # role 단위 시나리오 (single, ha6-lab)
```

**런타임 경로**

| 경로 | 용도 |
| --- | --- |
| `/etc/bp-deploy/answer.yaml` | 수집·정규화된 응답 파일 사본 (권한 0600) |
| `/etc/bp-deploy/secrets.input.yaml`, `/etc/bp-deploy/ansible-secrets.yml` | 비밀 파일 사본 (0600, root) |
| `/etc/bp-deploy/node.env` | 이 VM의 `NODE_NAME`, 입력 출처 |
| `/var/lib/bp-deploy/state/<step>.json` | 단계별 상태: `status`, `input_hash`, `started`, `finished`, `attempts` |
| `/var/lib/bp-deploy/report.json` | 마지막 실행 요약 |
| `/var/lib/bp-deploy/backup/<ts>/` | 덮어쓰기 전 원본 설정 파일 |
| `/var/log/bp-deploy/firstboot.log`, `join.log` | 사람이 읽는 로그 |
| `/run/bp-deploy.lock` | 동시 실행 방지 잠금 |

**템플릿 → 대상 파일**

| 템플릿 | 대상 | 근거 |
| --- | --- | --- |
| `hosts.j2` | `/etc/hosts` | 호스트명 줄에 127.0.0.1 대신 실제 IP (Installation-guide-linux) |
| `Configuration.cfg.j2` | `/etc/servicepattern/Configuration.cfg` | Config Server 위치 목록 |
| `cfgserver.cfg.j2` | `/etc/servicepattern/cfgserver.cfg` | jdbc 1·2차, mongodb, redis 키 |
| `webservers.cfg.j2` | `/etc/servicepattern/webservers.cfg` | `ENABLE_X_FORWARDED_FOR`, `SECURE_COOKIE`, `SAME_SITE_COOKIE` |
| `mariadb-server.cnf.j2` | `/etc/my.cnf.d/server.cnf` | MariaDB 10.6 값 + server-id, read\_only |
| `mongod.conf.j2` | `/etc/mongod.conf` | bind, dbPath, replSetName |
| `redis.conf.j2`, `redis.acl.j2` | `/etc/redis/` | master/replica |
| `sentinel.conf.j2`, `sentinel.acl.j2` | `/etc/redis/` | 쿼럼, monitor |
| `users-auth.cfg.j2` | `/usr/lib/servicepattern/conf/users-auth.cfg` | port 45390, enc\_key, 키 경로 |
| `nginx-servicepattern.conf.j2`, `users-auth_*.inc.j2` | `/etc/nginx/conf.d/` | upstream 7080/7082/7084, 45390 |
| `keepalived.conf.j2` | `/etc/keepalived/keepalived.conf` | VIP, priority |
| `iptables.rules.j2` | `/etc/sysconfig/iptables` | 역할별 포트 |
| `chrony.conf.j2` | `/etc/chrony.conf` | NTP 서버 |
| `elasticsearch.yml.j2` | `/etc/elasticsearch/elasticsearch.yml` | 선택 역할 |

**산출물(Sonnet이 만들어야 할 것)**: 위 코드 트리, OVF 디스크립터 템플릿(`packaging/bp.ovf.j2`), seed ISO 생성 스크립트(`tools/make-seed-iso`), 예시 응답 파일 3종(single, ha6-lab, ha10-min), pytest·ansible-lint·molecule 테스트, `README.md`(운영자용 사용 절차).

## 응답 파일 스키마와 검증 규칙

응답 파일은 **사이트당 1개**이고 모든 VM에 같은 파일이 들어갑니다. 각 VM은 노드 식별값(`node_name`)으로 자기 항목을 찾습니다. **짝 관계(master/slave 등)는 `cluster` 섹션에만 적고**, `hosts`에는 네트워크 정보와 짝이 없는 역할만 적습니다. 같은 정보를 두 곳에 쓰면 서로 어긋날 수 있기 때문입니다.

비유하면 `hosts`는 "직원 명부", `cluster`는 "조직도"입니다. 명부에 직급까지 따로 적으면 조직도와 다르게 적히는 사고가 나므로, 직급은 조직도에만 적고 명부는 조직도를 보고 계산합니다.

### 예시: 이중화 최소 랩 (6대: 앱·DB 4대 + RTP 전용 2대)

```yaml
schema_version: 1
site:
  name: acme-seoul
  mode: ha                      # single | ha
  bp_version: "5.x.y"           # 이미지의 servicepattern-core 버전과 같아야 함
  timezone: UTC
  domain: bp.local              # 선택. FQDN 조립용
  ntp_servers: [10.0.6.1]
  dns_servers: [10.0.6.2]
  cluster_cidr: 10.0.6.0/24     # 클러스터 내부 허용 대역(iptables)
  interface: auto               # auto = 첫 번째 이더넷 장치
  public_hostname: cc.example.com   # 인증서 이름, nginx server_name
  vip:                          # 선택. web 2대 이상이면 권장
    address: 10.0.6.100
    virtual_router_id: 51

cluster:
  controller: bp-db1            # cluster-join 실행 서버
  config_servers: [bp-app1, bp-app2, bp-db1]   # 홀수. 첫 번째 = "첫 cfgserver 호스트"
  config_db:    {master: bp-db1, slave: bp-db2}
  reporting_db: {master: bp-db1, slave: bp-db2}   # 선택. 없으면 Config DB 사용(데모용)
  mongo:
    replset: rs0
    members: [bp-db2, bp-db1]   # 첫 번째에서 rs.initiate()
    arbiter: bp-app1
  redis:
    master_name: mymaster
    master: bp-db1
    replica: bp-db2
    sentinels: [bp-db1, bp-db2, bp-app1]
  users_auth: [bp-app1, bp-app2, bp-db1]       # 생략 시 config_servers와 같음
  web: [bp-app1, bp-app2]       # nginx + 웹 서버 3종

hosts:
  - name: bp-app1
    ip: 10.0.6.21
    prefix: 24
    gateway: 10.0.6.1
    roles: []                   # 짝 없는 역할만 ('역할 정의' 장)
    bp_components: preset:app   # H&C 체크리스트용. 목록 또는 preset:<이름>
  - name: bp-app2
    ip: 10.0.6.22
    prefix: 24
    gateway: 10.0.6.1
    roles: []
    bp_components: preset:app
  - name: bp-db1
    ip: 10.0.6.11
    prefix: 24
    gateway: 10.0.6.1
    roles: []
    bp_components: [Aggregator]
  - name: bp-db2
    ip: 10.0.6.12
    prefix: 24
    gateway: 10.0.6.1
    roles: []
    bp_components: [Scheduler]
  - name: bp-rtp1
    ip: 10.0.6.31
    prefix: 24
    gateway: 10.0.6.1
    roles: [rtp]                # RTP 전용 (가이드 권장)
    bp_components: preset:rtp
  - name: bp-rtp2
    ip: 10.0.6.32
    prefix: 24
    gateway: 10.0.6.1
    roles: [rtp]
    bp_components: preset:rtp
```

`single` 모드는 `hosts` 1개만 적고 `cluster` 섹션은 생략합니다. 이때 도구는 모든 역할을 그 1대에 배정하고, 복제 없이(MariaDB 단독, Mongo 단일 멤버 replica set(rs0, 개발기 장과 같음), Redis master 1 + Sentinel 1, 쿼럼 1) 구성합니다.

### 비밀 파일 (`secrets.input.yaml`)

```yaml
mariadb:  {root_password: "", super_password: "", readerwriter_password: "", replicator_password: ""}
mongo:    {auth_enabled: false, user: dbuser, password: "", keyfile_b64: ""}
redis:    {username: bpuser, password: "", admin_username: bpadmin, admin_password: ""}
users_auth: {enc_key: "", private_key_pem: "", public_key_pem: ""}   # 모든 Users Auth 서버 동일
tls:      {server_pem: ""}      # 개인키 + 인증서 (+ 중간 인증서)
keepalived: {auth_pass: ""}
deploy_ssh: {private_key: "", public_key: ""}   # cluster-join이 다른 노드에 접속할 때 사용
elastic:  {elastic_sync_password: ""}         # elastic 역할이 있을 때만
```

- `enc_key`는 **한번 쓰면 바꿀 수 없으므로** 사이트별로 한 번 만들고 보관합니다(`openssl rand -hex 32`). 비밀 파일 경로에서는 비어 있으면 무작위로 만들지 않고 오류로 멈춥니다(VM마다 다른 키가 생기기 때문). 암호문구 경로에서는 모든 VM이 같은 암호문구에서 같은 enc\_key를 계산하므로 비워 둬도 됩니다.
- 비밀 파일 값은 로그에 `***`로만 남깁니다.

### 필드 규칙

| 필드 | 필수 | 형식 | 비고 |
| --- | --- | --- | --- |
| `schema_version` | 예 | 정수 1 | 도구가 모르는 버전이면 오류 |
| `site.mode` | 예 | `single`, `ha` |  |
| `site.bp_version` | 예 | 문자열 | first-boot에서 `rpm -q servicepattern-core`와 비교 |
| `site.timezone` | 예 | tz 이름 | 가이드 권장 UTC, 모든 서버 동일 |
| `site.ntp_servers` | 예 | IP/호스트 목록 1개 이상 | NTP는 가이드상 필수 전제 |
| `site.cluster_cidr` | 예 | CIDR | 모든 `hosts[].ip`가 이 안에 있어야 함 |
| `site.public_hostname` | 예 | FQDN |  |
| `site.vip` | 아니오 | `address`, `virtual_router_id`(1\~255) | 있으면 `web` 호스트에 keepalived 구성 |
| `cluster.*` | ha에서 예 | 호스트명 참조 | 아래 검증 규칙 |
| `hosts[].name` | 예 | 소문자 RFC1123, 63자 이하 | H&C 표시명과 같아야 함 |
| `hosts[].ip`, `prefix`, `gateway` | 예 | IPv4 | 가이드: IPv4 고정 주소 |
| `hosts[].roles` | 아니오 | '역할 정의' 장의 역할 이름 | 짝 없는 역할만 |
| `hosts[].bp_components` | 아니오 | 컴포넌트 이름 목록 또는 `preset:<이름>` | J70 H&C 체크리스트 생성용 |
| hosts\[\].volumes | 아니오 | 목록: {path: data \| mysql \| mongo \| audio \| screens, device: /dev/sdb 또는 size\_gb: 숫자} | 없으면 비어 있는 두 번째 디스크 1개를 /data로 자동 사용(F35). 디스크가 없으면 OS 디스크에 그대로 두고 V-26 WARN |

### 검증 규칙

`bp-validate`는 모든 규칙을 끝까지 검사한 뒤 결과를 한 번에 보여 줍니다. 첫 오류에서 멈추면 현장에서 여러 번 고쳐 돌려야 하기 때문입니다. ERROR가 하나라도 있으면 종료 코드 2로 끝나고 first-boot는 아무 설정도 바꾸지 않습니다.

| ID | 수준 | 규칙 | 근거 |
| --- | --- | --- | --- |
| V-01 | ERROR | `schema_version` 지원 여부 |  |
| V-02 | ERROR | `single`이면 호스트 1대, `ha`면 2대 이상 |  |
| V-03 | ERROR | 호스트명 중복 없음, 형식 준수 |  |
| V-04 | ERROR | IP 중복 없음, `cluster_cidr` 안, gateway가 같은 서브넷 |  |
| V-05 | ERROR | 이 VM의 `node_name`이 `hosts`에 있음 (first-boot 시) |  |
| V-06 | ERROR | `cluster`에서 참조한 모든 이름이 `hosts`에 있음 |  |
| V-07 | ERROR | `config_db.master`와 `slave`가 모두 있고 서로 다름 | Config DB 복제 |
| V-08 | ERROR | `reporting_db`가 있으면 V-07과 같은 규칙 | Reporting DB 복제 |
| V-09 | ERROR | 한 호스트의 MariaDB가 한쪽에선 master, 다른 쪽에선 slave가 되면 안 됨 | \[추정\] 인스턴스 1개, `read_only` 충돌 방지 |
| V-10 | ERROR | Mongo(ha만): 투표 멤버 수(members + arbiter)가 홀수이고 3 이상, arbiter는 members에 없음 | MongoDB 복제(master·slave·arbiter) |
| V-11 | ERROR | Redis(ha만): master ≠ replica, Sentinel 3대가 서로 다른 호스트 | Redis 설치 |
| V-12 | ERROR | `config_servers` 개수가 홀수 | 최소 운영 구성 각주 |
| V-13 | ERROR | `users_auth`에 `config_servers[0]` 포함 | Users Auth 설치 |
| V-14 | WARN | `users_auth`가 모든 `config_servers`를 포함하지 않음 | Users Auth RPM은 모든 config 서비스 호스트에 설치 |
| V-15 | WARN | `rtp` 역할 호스트에 다른 역할이 있음 | 솔루션 확장: RTP 호스트에 다른 활성 컴포넌트 금지 |
| V-16 | WARN | `ha`인데 `web`이 1대, 또는 `web` 2대 이상인데 `vip` 없음 | VRRP 설정 |
| V-17 | ERROR | 역할에 필요한 비밀 값이 비어 있음(암호문구 경로에서는 J40이 만드는 Users Auth 키쌍·server.pem은 제외), `enc_key` 81자 초과 | Users Auth 설치 |
| V-18 | ERROR | 비밀 값(PEM, keyfile\_b64 같은 여러 줄·인코딩 값 제외)에 따옴표, 역슬래시, 공백, `#` 포함 | \[추정\] cfg 파일 파싱 깨짐 방지 |
| V-19 | ERROR | `tls.server_pem`에 개인키와 인증서가 모두 있음 | `server.pem` 형식 |
| V-20 | WARN | 인증서 CN/SAN에 `public_hostname` 없음 |  |
| V-21 | ERROR | `bp_version`이 설치된 RPM 버전과 다름 (first-boot 시) | 이미지·응답 파일 불일치 방지 |
| V-22 | ERROR | `bp_components`의 preset 이름이 `presets.yaml`에 있음 |  |

배포 마법사(OVF 속성) 입력을 쓸 때 추가로 검사하는 규칙입니다.

| ID | 수준 | 규칙 | 근거 |
| --- | --- | --- | --- |
| V-23 | ERROR | 모든 노드의 사이트 지문이 같음 (cluster-join J00) | VM별 입력 오타 방지 |
| V-24 | ERROR | 암호문구 12자 이상, 확인 값과 일치 |  |
| V-25 | ERROR | `bp.hostname`·`bp.ip`가 범주 3의 이 슬롯 값과 같음 |  |
| V-26 | WARN | VM의 vCPU·메모리·디스크가 배포 옵션 최소치보다 작음 | 배포 유형·최소 운영 구성 사양 |

## 역할 정의

역할은 두 종류로 나눕니다. **인프라 역할**은 OS 서비스와 설정 파일을 바꾸는 것(MariaDB, Mongo, Redis, Nginx 등)이고, **BP 컴포넌트**는 Service Provider의 `Hosts & Components`에서 켜고 끄는 것(SIP Processor, Router 등)입니다. BP RPM은 모든 VM에 똑같이 깔려 있고 컴포넌트 활성화는 H&C에서 하므로, 도구는 BP 컴포넌트에 대해 방화벽 포트와 H&C 체크리스트만 만듭니다.

비유하면 인프라 역할은 "사무실 공사(전기, 수도)", BP 컴포넌트는 "그 사무실에 어떤 부서를 앉힐지"입니다. 공사는 도구가 하고, 부서 배치표는 도구가 써 주되 실제 배치는 H&C에서 합니다.

### 인프라 역할 카탈로그 (`catalog/roles.yaml`)

| 역할 | 정해지는 곳 | 켜는 OS 서비스 | 설정 파일 | 위치별 차이 |
| --- | --- | --- | --- | --- |
| `base` | 모든 호스트 | chronyd, iptables | hosts, Configuration.cfg, cfgserver.cfg, webservers.cfg, server.pem, chrony.conf, iptables | 없음 |
| `config-db` | `cluster.config_db` | mariadb | server.cnf | `server-id` 고유, `read_only=1`(둘 다. Config Server가 master를 고르면 해제), `replicate-ignore-table=sp_config.data_availability` |
| `reporting-db` | `cluster.reporting_db` | mariadb | server.cnf | master/slave. 자동 전환 없음(수동 전환) |
| `mongo` | `cluster.mongo` | mongod | mongod.conf | member/arbiter 모두 `replSetName`. arbiter는 데이터 미복제 |
| `redis` | `cluster.redis.master/replica` | redis | redis.conf, redis.acl | replica만 `replicaof <master> 6379` |
| `sentinel` | `cluster.redis.sentinels` | redis-sentinel | sentinel.conf, sentinel.acl | quorum: ha 2, single 1 |
| `config-server` | `cluster.config_servers` | BP `configserver` 자동 시작 | Configuration.cfg 순서 | 목록에 없는 호스트는 `configserver` 자동 시작 해제 |
| `web` | `cluster.web` | nginx, BP `webportal`·`webagentdesktop`·`clientweb` 자동 시작 | servicepattern.conf, webservers.cfg | 목록에 없는 호스트는 웹 서버 3종 자동 시작 해제 |
| `vrrp` | `site.vip` + `web` | keepalived | keepalived.conf | priority: `web` 목록 순서대로 150, 100, 50 \[추정\] |
| `users-auth` | `cluster.users_auth` | users-auth | users-auth.cfg, auth-private.pem, auth-public.pem | 모든 서버 같은 키 |
| `rtp` | `hosts[].roles` | 없음 | limits(`spuser hard nofile 8192`), 녹음 경로 | 선택: `/usr/lib/servicepattern/audio`를 별도 볼륨으로 심볼릭 링크 |
| `screen` | `hosts[].roles` | 없음 | 녹화 경로 | 선택: `/usr/lib/servicepattern/screens` 별도 볼륨 |
| `elastic` | `hosts[].roles` | elasticsearch | elasticsearch.yml | 선택 역할 (5.7.0부터 Full Text Search에 필수) |
| `elastic-sync` | `hosts[].roles` | elastic\_sync | cfgserver.cfg 사용 | DB·Elasticsearch가 없는 호스트 권장 |

**자동 시작 해제 규칙**은 설치 가이드의 "불필요한 Config/Web 서버 자동시작 비활성화"를 그대로 따릅니다. Config Server는 꺼져 있어도 양쪽 Config DB에 접속해 DB 연결을 늘리고, 웹 서버는 비활성이어도 JVM 메모리를 차지하기 때문입니다. 나머지 BP 서비스는 자동 시작을 유지하고 H&C에서 켜고 끕니다.

### 방화벽 규칙 (iptables)

가이드는 클러스터 내부 방화벽을 강력히 비권장하므로, 내부 대역은 통째로 허용하고 외부에서 들어오는 포트만 역할별로 엽니다.

| 조건 | 허용 (INPUT) | 근거 |
| --- | --- | --- |
| 모든 호스트 | `cluster_cidr`의 모든 트래픽, TCP 22(관리) | 설치 가이드 6단계, Firewalls |
| `web` | TCP 80, 443 | Firewalls |
| `vrrp` | VRRP 프로토콜(112) | Firewalls |
| BP 컴포넌트에 Agent Server | TCP 45025 (HTTPS 상담원 연결) | Firewalls, Component Port Usage |
| BP 컴포넌트에 SIP Processor | UDP 5060, TCP 5061, 선택 UDP 5080(Install·Deployment 가이드 방화벽 표에 있음, 트렁크가 5080을 쓸 때만 catalog 옵션 sip\_alt\_port로 염) | Firewalls |
| `rtp` | UDP 40000-65535(Install·Deployment 가이드의 Firewalls 기준. 같은 Deployment 가이드의 Port Usage 표는 40000-60000으로 서로 다름. catalog 상수 rtp\_port\_range 하나로 두고 기본값은 넓은 쪽 40000-65535, BP 확인 후 조정 \[추정\]) | Firewalls |
| `screen` | TCP 45170 (Collector가 있으면 45230) | Firewalls |
| 선택 `snmp_source` | UDP 161 (해당 출발지만) | 설치 가이드 9단계 |

### BP 컴포넌트 프리셋 (`catalog/presets.yaml`)

가이드의 최소 운영 구성(H1\~H10)을 그대로 프리셋으로 둡니다. 이 목록은 H&C 체크리스트와 방화벽 계산에만 쓰입니다.

| 프리셋 | 컴포넌트 | 가이드 위치 |
| --- | --- | --- |
| `rtp` | RTP Processor | H1, H2 |
| `sip-app` | SIP Processor, Scenario Engine, DB Access Server, SMS Server, Activity Server, CRM Server, Dialer | H3, H4 |
| `web-app` | Router, Agent Server, Stat Server, Agent Web Server, Portal Web Server, Client Web Server, Email Server | H5, H6 |
| `app` | `sip-app` + `web-app` (랩·소규모용) | \[추정\] |
| `screen` | Screen Recording Writer | H9 |
| `all` | 위 전부 + Aggregator, Scheduler, Provisioning Server, Real-Time Data Provider | single 모드 기본값 |

Aggregator, Scheduler, Provisioning Server, Real-Time Data Provider처럼 한두 대에만 두는 컴포넌트는 `bp_components`에 직접 적습니다.

## 입력 전달: OVF Properties와 seed ISO

입력은 세 가지이고 전달 경로가 다릅니다. **노드 식별값**은 VM마다 다르므로 OVF 속성 또는 VM별 seed ISO로, **응답 파일**은 사이트 공통이므로 seed ISO(또는 OVF 속성), **비밀 파일**은 seed ISO로 받거나, 비밀 파일 없이 OVF 속성의 사이트 암호문구 1개에서 계산합니다. OVF 속성은 VM 설정(.vmx)과 vCenter에 평문으로 남기 때문입니다.

`inputs.py`가 아래 순서로 찾아서 `/etc/bp-deploy/`에 정규화된 사본을 만들고, 이후 단계는 출처를 신경 쓰지 않습니다. 같은 값이 여러 곳에 있으면 위쪽이 이깁니다.

| 입력 | 1순위 | 2순위 | 없으면 |
| --- | --- | --- | --- |
| 노드 식별값(`node_name`, ip, prefix, gateway) | seed ISO의 `meta-data`(`local-hostname`) 또는 `node.yaml` | OVF 속성 `bp.*` | 30초 간격 10회 재시도 후 종료 코드 3 |
| 응답 파일 | seed ISO `answer.yaml` | OVF 속성 `bp.answer_b64` | 종료 코드 3 |
| 비밀 파일 | seed ISO `secrets.input.yaml` | OVF 속성 `bp.site_passphrase` → derive.py 계산값(J40이 만드는 Users Auth 키쌍·server.pem 제외) | 종료 코드 3 |

노드의 IP·prefix·gateway는 응답 파일 `hosts[]`에도 있으므로, 식별값에는 `node_name`만 있어도 됩니다. 둘 다 있고 값이 다르면 V-04 계열 ERROR로 멈춥니다.

### VMware: OVF 속성 (vApp Options)

`packaging/bp.ovf.j2`에 `ProductSection`을 넣고 `ovf:transport="com.vmware.guestInfo"`를 켭니다. 배포 마법사가 아래 값을 묻습니다.

| 키 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `bp.node_name` | string | 예 | 응답 파일 `hosts[].name` 중 하나 |
| `bp.ip` | string | 아니오 | 비우면 응답 파일 값 사용 |
| `bp.prefix` | uint8 | 아니오 |  |
| `bp.gateway` | string | 아니오 |  |
| `bp.answer_b64` | string | 아니오 | `gzip` 후 base64한 `answer.yaml`. seed ISO가 없을 때만 사용 |

VM 안에서는 `vmtoolsd --cmd "info-get guestinfo.ovfEnv"`로 XML을 읽고 `PropertySection`의 `oe:key`/`oe:value`를 파싱합니다. 비밀 파일은 데이터스토어에 올린 seed ISO를 VM CD-ROM에 연결해 전달하거나, 사이트 암호문구(bp.site\_passphrase) 속성에서 계산합니다. ESXi 단독 호스트(vCenter 없음)는 OVF 속성을 VM에 전달하지 않으므로(guestinfo.ovfEnv가 비어 있음), 배포 관리자가 seed ISO를 붙이거나 VM extraConfig에 guestinfo.bp.<키>를 직접 써 넣습니다. inputs.py는 guestinfo.ovfEnv가 없으면 vmtoolsd --cmd 'info-get guestinfo.bp.<키>'로 같은 값을 읽습니다 \[환경 확인 필요: 대상 ESXi 버전에서 T-21로 확인\]. OVF 속성 문자열 길이 제한이 있을 수 있어 \[추정\] 응답 파일은 seed ISO를 기본으로 합니다.

### KVM: NoCloud 형식 seed ISO

볼륨 레이블 `cidata`(NoCloud 호환) 또는 `BPSEED`인 ISO를 찾습니다. 이미지에 cloud-init은 **설치하지 않습니다**. 네트워크와 호스트명은 우리 도구가 직접 설정하므로, cloud-init이 같이 돌면 같은 파일을 두 주체가 고치게 됩니다. 형식만 NoCloud를 따르기 때문에 `cloud-localds`나 `genisoimage`로 그대로 만들 수 있습니다.

```
seed-bp-db1.iso  (label: cidata)
├── meta-data        # instance-id: bp-db1-0001 / local-hostname: bp-db1
├── user-data        # "#cloud-config" 한 줄 (형식 호환용)
├── answer.yaml
└── secrets.input.yaml
```

`tools/make-seed-iso answer.yaml secrets.input.yaml --out ./seeds/`는 `hosts[]` 수만큼 VM별 ISO를 만듭니다. VMware에서도 같은 ISO를 쓸 수 있으며, 그 경우 OVF 속성은 비워도 됩니다.

### 비밀 값 처리

1. first-boot가 seed ISO를 `/run/bp-seed`에 읽기 전용으로 마운트하고 `secrets.`input.yaml을 /etc/bp-deploy/secrets.input`.yaml`(0600)로 복사한 뒤 바로 언마운트합니다.
2. 운영자는 first-boot 완료 후 VM에서 ISO를 분리합니다(README 절차).
3. cluster-join 성공 후 `bp-deploy purge-secrets`로 `/etc/bp-deploy/secrets.`input.yaml과 /etc/bp-deploy/ansible-secrets.yml을 둘 다 지울 수 있습니다. BP가 `cfgserver.cfg`에 DB 비밀번호를 평문으로 요구하므로 그 파일은 남습니다.
4. OVF 속성으로 비밀값을 받는 방식은 아래 "배포 마법사"의 사이트 암호문구 1개만 허용하고, 랩과 운영 환경 모두 이 방식을 허용합니다(2026-12-14 결정). 운영 환경에서는 cluster-join 뒤 vApp 옵션의 암호문구 값 삭제와 암호문구의 사이트 문서 보관을 J90 완료 체크리스트의 필수 항목으로 둡니다. seed ISO의 secrets.input.yaml은 값을 직접 지정하고 싶을 때 쓰는 선택 경로입니다.

### 배포 마법사: Avaya SDM Client 방식 입력 화면

Avaya SDM Client와 vCenter OVF 배포 마법사처럼, **VM을 배포하는 화면에서 바로 값을 입력하는 방식**을 함께 지원합니다. 입력받은 값은 내부에서 위의 응답 파일(`answer.yaml`)로 변환되므로, first-boot 이후 단계는 바뀌지 않습니다. 비유하면 응답 파일이 "서류 원본"이고 마법사는 그 서류를 칸칸이 채우게 해 주는 "접수 창구"입니다. 창구가 달라도 접수되는 서류 양식은 하나입니다.

**Avaya 마법사 화면과 BP 마법사 대응** (Avaya 자료 3-3 CM, 3-5 SMGR, 3-11 SBCE 배포 화면 기준)

| Avaya 화면 | Avaya 입력 항목 | BP 마법사에서 대응하는 것 |
| --- | --- | --- |
| Location & Platform Details | Location, Platform(FQDN), Data Store, Capacity Details(CPU·메모리·디스크 여유 확인) | vCenter의 이름·폴더·리소스·스토리지 단계 그대로 사용. 자원 확인은 first-boot F05에서 배포 옵션 최소치와 비교(WARN) |
| OVA/ISO Details | OVA 파일, Flexi Footprint(규모 프로필) | OVF **배포 옵션(구성)** = "토폴로지 + 슬롯". 규모(vCPU·메모리·디스크)도 함께 정해짐 |
| SBCE 6. 구성 | EMS / SBC / Small SBC 중 선택, 오른쪽에 사양 설명 | 같은 방식. 예: `HA-6 / db1 (Config DB master…) 4 vCPU, 16GB` |
| Config Parameters: 네트워크 | IPv4 Address·Netmask·Gateway, Hostname, NTP, DNS, Search Domain | 범주 "1. 이 서버", "2. 공통 네트워크·시간" |
| Config Parameters: 상대 서버 | WebLM Server IP, EMS Instance Type(none/primary/secondary), Virtual FQDN | 범주 "3. 클러스터 구성원"(슬롯별 호스트명·IP). primary/secondary는 슬롯이 정함 |
| Config Parameters: 계정 | Privileged Admin Login/Password + Confirm, Customer Root Password + Re-enter | 범주 "4. 보안": 사이트 암호문구 + 확인 1쌍 |
| Config Parameters: 기타 | EASG, Data Encryption, SNMPv3, Backup 예약 | 범주 "5. 선택 기능": Elasticsearch, monit, Mongo 인증, SNMP 출발지 |
| Network Parameters | Public / Out of Band Management 포트그룹 매핑 | OVF 네트워크 `Management`(필수) 1개. Public 분리는 v2 |
| EULA, 완료 준비 | 라이선스 동의, 요약 확인 | vCenter 완료 화면. first-boot가 콘솔에 **사이트 지문**을 출력 |

#### 배포 옵션 = 토폴로지 + 슬롯

Avaya의 "EMS Instance Type: primary/secondary"처럼 사람이 위치를 고르면 master를 두 대 고르는 실수가 생길 수 있습니다. 그래서 **위치를 따로 묻지 않고, 토폴로지 안의 슬롯을 고르게** 합니다. 슬롯마다 역할과 위치가 미리 정해져 있어 이중 master가 구조적으로 생기지 않습니다. 비유하면 "운전석/조수석을 각자 말하게" 하지 않고 "좌석 번호표"를 나눠 주는 방식입니다.

토폴로지는 `catalog/topologies.yaml`에 정의합니다.

| 토폴로지 | 슬롯 | 슬롯의 역할 (위치) | 근거 |
| --- | --- | --- | --- |
| `single` | `aio` | 전부 (복제 없음) | 배포 유형: 데모·교육 |
| single | aio-full | 전부 + elastic, elastic-sync, InfluxDB (복제 없음) | 개발기 전용 \[추정\] |
| `ha6-lab` | `app1` | config-server, users-auth, web, vrrp, mongo arbiter, sentinel, BP 프리셋 `app` | RTP 전용 2대 포함, 랩·소규모용 |
|  | `app2` | config-server, users-auth, web, vrrp, BP 프리셋 `app` |  |
|  | `db1` | config-db (master), reporting-db (master), mongo member, redis (master), sentinel, config-server, users-auth |  |
|  | `db2` | config-db (slave), reporting-db (slave), mongo member (rs.initiate 대상), redis (replica), sentinel |  |
|  | `rtp1` | rtp, BP 프리셋 `rtp` | 가이드 권장: RTP 전용 호스트 |
|  | `rtp2` | rtp, BP 프리셋 `rtp` |  |
| `ha10-min` | `h1`, `h2` | rtp | 최소 운영 구성 H1\~H10 |
|  | `h3` | sip-app, config-db (master), Dialer, Real-Time Data Provider |  |
|  | `h4` | sip-app, config-db (slave), config-server, users-auth, Aggregator |  |
|  | `h5` | web-app, web, vrrp, config-server, users-auth, Scheduler |  |
|  | `h6` | web-app, web, vrrp, config-server, users-auth, Provisioning Server, mongo arbiter, sentinel |  |
|  | `h7` | reporting-db (master), mongo member, redis (master), sentinel |  |
|  | `h8` | reporting-db (slave), mongo member (rs.initiate 대상), redis (replica), sentinel |  |
|  | `h9` | screen |  |
|  | `h10` | elastic, elastic-sync |  |
| ha16-max | h1 \~ h16 | '확장' 장의 '프리셋 ha16-max' 배치 그대로 (RTP h1\~h6, Config MySQL h13·h14, Reporting MySQL h15·h16, Mongo h14 arbiter·h15·h16, Redis·Sentinel h14\~h16) | 가이드 '솔루션 확장' 16호스트 구성. 범주 3 칸 대신 사이트 코드나 seed ISO로 입력 |
| `custom` | 응답 파일의 `hosts[]` | 응답 파일이 정함 (seed ISO 필수) |  |

2대짜리 HA(파일럿·스테이징)는 Mongo 투표 수와 Sentinel 3대를 서로 다른 호스트에 둘 수 없어 V-10, V-11을 통과하지 못하므로 프리셋으로 제공하지 않습니다.

OVF `DeploymentOptionSection`에는 슬롯마다 항목 하나를 만듭니다(`ha`6-lab 6개, `ha10-min` 10개, `ha16-max 16개, single 2개(aio, aio-full)`). 항목 설명에 역할과 규모를 적습니다. 규모는 가이드 값을 따릅니다.

| 슬롯 종류 | vCPU | 메모리 | 디스크 | 근거 |
| --- | --- | --- | --- | --- |
| `single` | 4 | 8GB | OS 50GB | 데모: Core i5, 8GB, 16GB 이상 \[vCPU 환산은 추정\] |
| 앱·웹·sip | 4 | 16GB | OS 50GB | 운영 최소: Quad Core, 16GB. 기타 호스트 30GB, OS 파티션 50GB 권장 |
| DB | 4 | 16GB | OS 50GB + 데이터 300GB | DB 호스트 300GB 이상 |
| RTP | 4 | 16GB | OS 50GB + 녹음 2TB(선택) | 대량 녹음 RTP 2TB. 베어메탈 강력 권장 |
| screen | 4 | 16GB | OS 50GB + 6TB | 화면 녹화 6TB |
| elastic | 4 | 16GB | 200GB | Elasticsearch 초기 4코어, 16GB, 200GB |

#### 템플릿 사용자 지정 화면 (OVF 속성)

vCenter "템플릿 사용자 지정" 단계에 범주별로 나옵니다. 범주 3은 `ovf:configuration`으로 해당 토폴로지의 배포 옵션에서만 보이게 합니다 \[추정: vCenter 버전별 동작 확인 필요\].

| 범주 | 키 | 화면 표시 | 타입 | 필수 | 검증 |
| --- | --- | --- | --- | --- | --- |
| 1. 이 서버 | `bp.hostname` | 호스트명 | string | 예 | 소문자 RFC1123, 범주 3의 이 슬롯 호스트명과 같아야 함 |
|  | `bp.ip` | 관리 IPv4 주소 | string | 예 | 범주 3의 이 슬롯 IP와 같아야 함 |
|  | `bp.prefix` | 넷마스크(접두어 길이) | uint8 | 예 | 8\~30 |
|  | `bp.gateway` | 기본 게이트웨이 | string | 예 | 같은 서브넷 |
| 2. 공통 네트워크·시간 | `bp.dns` | DNS 서버(쉼표 구분) | string | 예 | IPv4 목록 |
|  | `bp.search_domain` | 검색 도메인 | string | 아니오 |  |
|  | `bp.ntp` | NTP 서버(쉼표 구분) | string | 예 | 1개 이상 |
|  | `bp.timezone` | 시간대 | string 선택 목록 | 예 | 기본 UTC |
|  | `bp.cluster_cidr` | 클러스터 내부 대역 | string | 예 | CIDR |
|  | `bp.public_hostname` | 외부 접속 FQDN | string | 예 | FQDN |
|  | `bp.vip` | 웹 VIP | string | 아니오 | web 슬롯이 2개 이상이면 권장 |
|  | `bp.bp_version` | BP 버전 | string(기본값 = 이미지 버전, 읽기 전용) | 예 | V-21 |
| 3. 클러스터 구성원 | `bp.slot.<slot>.hostname`, `bp.slot.<slot>.ip` | 예: "db1 호스트명", "db1 IP" | string | 예 | 모든 VM에 같은 값 |
| 4. 보안 | `bp.site_passphrase`, `bp.site_passphrase_confirm` | 사이트 암호문구 / 확인 | password | 예(seed ISO가 없을 때) | 12자 이상, 두 값 일치 |
| 5. 선택 기능 | `bp.opt.mongo_auth`, `bp.opt.monit`, `bp.opt.snmp_source` | Mongo 인증, monit, SNMP 허용 출발지 | boolean / string | 아니오 |  |

#### 사이트 암호문구에서 비밀값 만들기

Avaya는 서버마다 관리자 비밀번호를 따로 묻지만, BP는 DB 계정·Redis 계정·`enc_key`가 **모든 서버에서 같아야** 합니다. 서버마다 10여 개 비밀번호를 똑같이 치게 하면 오타 한 번에 복제가 깨지므로, 암호문구 1개를 입력받아 나머지를 같은 규칙으로 계산합니다(`bpdeploy/derive.py`).

- 계산식은 두 단계입니다. ① 마스터 키 = Scrypt(암호문구, salt = 'bp-deploy/v1/' + site.name, n = 2^17, r = 8, p = 1, 길이 32바이트). ② 항목 값 = HKDF-SHA256(마스터 키, salt = site.name, info = 'bp-deploy/v1/<항목명>'). 항목명 예: mariadb.super, redis.password, users\_auth.enc\_key, deploy\_ssh.ed25519. Scrypt는 일부러 느리고 메모리를 많이 쓰는 함수라서, 지문이나 유출된 값 하나를 들고 짧은 암호문구를 대입해 보는 공격을 어렵게 만듭니다(복사하기 쉬운 일반 열쇠 대신 복제가 어려운 특수 열쇠를 쓰는 것과 같습니다). 계산은 VM당 한 번, 1초 안팎입니다 \[추정: 이미지 사양에서 측정\].
- HKDF 출력에서 비밀번호는 32자 영숫자로, `enc_key`는 64자 hex로, cluster-join용 SSH 키는 ed25519 시드 32바이트로 변환합니다(`python3-cryptography` 필요 \[추정: 이미지에 포함\]).
- Users Auth RSA 키쌍과 `server.pem`은 암호문구로 만들 수 없으므로 cluster-join J40에서 컨트롤러가 만들어 다른 노드에 복사합니다. 인증서는 우선 자체 서명으로 만들고, 정식 인증서는 `bp-deploy install-cert`로 교체합니다.
- seed ISO `secrets.input.yaml`에 값을 직접 적으면 그 값이 계산값보다 우선합니다.
- `enc_key`는 바꿀 수 없으므로 **암호문구는 사이트 문서에 보관해야** 합니다. 잃어버리면 노드 추가 시 같은 값을 만들 수 없습니다.
- OVF 속성은 vCenter와 VM 설정에 남습니다. cluster-join이 끝나면 README 절차에 따라 vApp 옵션에서 암호문구 값을 지우게 합니다.

#### 사이트 지문으로 VM 간 입력 불일치 잡기

각 VM에서 따로 입력하므로, 한 VM에서만 IP를 잘못 치는 일이 생길 수 있습니다. first-boot F05는 변환된 `answer.yaml`에서 노드별 값(`bp.hostname`, `bp.ip` 등)을 뺀 사이트 공통 부분과 **마스터 키로 사이트 지문(HMAC-SHA256(마스터 키, 'fingerprint' + 공통 부분)의** 앞 8자리)을 만들어 콘솔과 `report.json`에 남깁니다. cluster-join J00은 모든 노드의 지문이 같은지 확인하고, 다르면 어느 노드가 다른지와 다른 필드를 보여 주고 멈춥니다(V-23).

#### KVM과 사전 준비용: `bp-deploy-client`

KVM에는 vCenter 같은 입력 화면이 없으므로, SDM Client 역할을 하는 작은 명령행 도구를 운영자 PC(Windows는 Python 설치 필요, Linux)에서 씁니다.

1. `bp-deploy-client new` : 위 표와 같은 순서로 질문하는 대화형 입력(토폴로지 → 슬롯별 호스트명·IP → 공통 네트워크·시간 → 암호문구 2회). 입력 즉시 V-규칙으로 검증합니다.
2. `bp-deploy-client import install-sheet.csv` : Avaya 자료의 "2-1 설치 정보" 표처럼 정리한 설치 정보 시트(슬롯, 호스트명, IP, 넷마스크, G/W, DNS, NTP, 도메인)를 읽어 같은 결과를 만듭니다. 비밀번호 열은 읽지 않습니다.
3. 출력: `answer.yaml`, 슬롯별 seed ISO(KVM), 슬롯별 `ovftool --prop:bp.*=` 명령 줄(VMware를 명령행으로 배포할 때), `virt-install` 예시 명령, 설치 정보 시트(CSV).
4. v2 후보: SDM의 Location & Platform처럼 ESXi/vCenter·KVM 호스트에 직접 접속해 자원 여유를 확인하고 배포까지 실행.

## 배포 관리자 (bp-deploy-manager, Windows exe)

Avaya SDM Client처럼 설치 PC에서 exe를 실행하면 로컬 웹 화면이 열리고, 그 화면에서 하이퍼바이저에 접속해 골든 이미지를 올리고, 서버별 옵션을 모두 정한 뒤 \[배포\]를 누르면 VM 생성부터 클러스터 구성까지 진행하는 도구입니다(2026-12-14 사용자 요청). 비유하면 지금까지는 현장마다 주문서를 손으로 써서 넣었다면, 배포 관리자는 주문서를 화면에서 채우고 현장 배송·시공 지시까지 한 번에 하는 "통합 발주 프로그램"입니다.

기존 경로(vCenter 마법사 직접 입력, seed ISO + 명령행 `bp-deploy-client`)는 그대로 남깁니다. 배포 관리자는 같은 `bpdeploy` 코드(model, validate, derive, inventory)를 화면으로 감싼 것이라, 어느 경로로 배포해도 VM 안에서 일어나는 일(first-boot, cluster-join)은 같습니다.

### 구조

| 구성 요소 | 위치 | 하는 일 |
| --- | --- | --- |
| `bp-deploy-manager.exe` | 설치 PC (Windows 10/11) | Python + 웹 서버(FastAPI) + 화면(정적 웹 파일)을 PyInstaller로 묶은 단일 실행 파일. 실행하면 `127.0.0.1`의 빈 포트에 로컬 웹을 띄우고 기본 브라우저를 엽니다. |
| 하이퍼바이저 연결 | 설치 PC → KVM 호스트, ESXi/vCenter | KVM은 SSH, VMware는 vSphere API(HTTPS 443)로 VM을 만듭니다. |
| VM 안의 bp-deploy | 각 VM | 지금 설계 그대로: first-boot(Python 입력 + Ansible), cluster-join(컨트롤러 VM의 Ansible). |
| VM 접속 | 설치 PC → 각 VM SSH | 진행 상태 조회(`bp-status --json`), 컨트롤러에서 `bp-cluster-join` 실행, 로그 실시간 표시. |

Ansible은 Windows에서 제어 노드로 돌지 않으므로 exe 안에서 Ansible을 실행하지 않습니다. exe는 "지시와 감시"만 하고, 실제 설정은 항상 VM 안의 Ansible이 합니다.

### 하이퍼바이저별 배포 방식

**KVM (SSH)**

1. 연결 확인: SSH 로그인, `virsh version`, 저장소 풀·네트워크(bridge) 목록, 남은 디스크·메모리 조회.
2. 이미지 올리기: qcow2를 SFTP로 저장소 풀에 한 번만 올리고 SHA-256을 확인합니다. 같은 이미지가 이미 있으면 건너뜁니다.
3. VM마다: 골든 이미지를 백킹 파일로 한 OS 디스크 생성(`qemu-img create -b`, 운영은 전체 복사 선택 가능), 데이터 디스크 생성, exe가 만든 seed ISO(NoCloud, `pycdlib`로 PC에서 생성) 업로드, `virt-install --import`로 정의 후 시작.
4. 필요 권한: libvirt 그룹 사용자 또는 root \[추정: 고객 정책에 맞춰 sudo 허용 범위 결정\].

**VMware (vSphere API)**

1. 연결 확인: ESXi 단독 또는 vCenter에 로그인(pyVmomi), 데이터센터·클러스터·호스트·데이터스토어·포트그룹 목록 조회.
2. 배포: OVA를 `ImportVApp` + HttpNfcLease로 업로드합니다. 이때 배포 옵션(토폴로지 + 슬롯)과 OVF 속성 값(범주 1\~5)을 함께 넘기므로, vCenter 마법사에서 손으로 칠 값을 exe가 대신 채웁니다.
3. VM마다: vCPU·메모리 변경, 데이터 디스크 추가 후 전원 켜기. ESXi 단독(vCenter 없음)이면 OVF 속성이 VM에 전달되지 않으므로, 전원 켜기 전에 VM별 seed ISO를 데이터스토어에 올려 CD-ROM에 연결하거나 extraConfig에 guestinfo.bp.\* 키를 써 넣습니다 \[환경 확인 필요\].
4. ESXi SSH는 쓰지 않습니다. OVA 배포와 VM 설정은 API로 하는 것이 공식 방식이고 ESXi 무료 버전 제약도 피할 수 있습니다 \[추정: 대상 ESXi 라이선스의 API 쓰기 허용 여부 확인\].

### 화면 흐름 (SDM Client 방식)

| 순서 | 화면 | 입력·동작 |
| --- | --- | --- |
| 1 | 프로젝트 | 새 프로젝트 또는 저장한 프로젝트 파일(`.bpproj`) 열기. 설치 정보 시트(CSV) 가져오기 |
| 2 | 하이퍼바이저 | 종류(KVM/ESXi/vCenter), 주소, 계정, \[연결 테스트\]. 여러 대 등록 가능 |
| 3 | 이미지 | 골든 이미지(qcow2/OVA) 선택, 버전·체크섬 표시, 업로드 상태 |
| 4 | 토폴로지 | single(aio, aio-full), ha6-lab, ha10-min, ha16-max, custom 중 선택. 고르면 서버 목록(슬롯)이 자동으로 생김 |
| 5 | 서버별 설정 | 표 한 장에 슬롯마다 호스트명, IP, 배치할 하이퍼바이저·데이터스토어·네트워크, vCPU·메모리·데이터 디스크. 사양은 배포 옵션 기본값이 미리 채워지고 직접 바꿀 수 있음(최소치보다 작으면 노란 경고, V-26) |
| 6 | 공통 네트워크·시간 | 게이트웨이, DNS, NTP, 시간대, 도메인, VIP, 외부 접속 이름 |
| 7 | 보안 | 사이트 암호문구 + 확인 |
| 8 | 선택 기능 | Elasticsearch, monit, Mongo 인증, SNMP 출발지 |
| 9 | 검토 | V-xx 검증 결과, 하이퍼바이저 자원 충분 여부, 호스트 CPU의 AVX 지원(MongoDB 5.0 이상 필요, 없으면 WARN), 사이트 지문, 만들어질 VM 요약. ERROR가 있으면 \[배포\] 버튼 비활성 |
| 10 | 배포 진행 | VM별 진행 막대: 디스크 생성 → 전원 켜기 → first-boot 단계(F00\~F90) → 완료. 실패하면 단계·오류·다음 할 일 표시, \[재시도\] |
| 11 | 클러스터 구성 | 모든 VM 완료 시 컨트롤러에 SSH로 `bp-cluster-join` 실행, 로그 실시간 표시 |
| 12 | H&C 등록 | J70 체크리스트를 화면과 파일로 보여 주고, 사람이 Service Provider에서 등록한 뒤 \[등록 완료\] → J80, J90 실행 |

### 배포 이후 VM 접속

VM에 SSH로 접속하는 키는 사이트 암호문구에서 계산되는 `deploy_ssh` 키('사이트 암호문구' 절)를 그대로 씁니다. exe도 같은 암호문구로 같은 Scrypt + HKDF 계산을 해서 같은 키를 얻으므로, VM에 비밀번호 로그인을 열지 않아도 됩니다. first-boot가 끝나기 전에는 VM 콘솔 대신 하이퍼바이저 API(KVM은 `virsh domifaddr`·시리얼 로그, VMware는 VMware Tools 상태)로 진행을 봅니다 \[추정: first-boot 단계 상태를 guestinfo·시리얼 콘솔로 내보내는 방식은 구현 시 결정\].

### 보안 규칙

- 로컬 웹은 `127.0.0.1`에만 열고, 실행할 때마다 만든 임의 토큰이 있는 주소로만 접속됩니다. 다른 PC에서는 화면을 열 수 없습니다.
- 하이퍼바이저 계정, 암호문구는 메모리에만 두고 디스크에 저장하지 않습니다. 프로젝트 파일(`.bpproj`)에는 비밀값이 들어가지 않습니다.
- 로그는 `%LOCALAPPDATA%\bp-deploy-manager\logs`에 남기고 비밀값은 가립니다.
- 하이퍼바이저 SSH 호스트 키는 처음 접속 때 지문을 보여 주고 확인받습니다. vCenter 인증서도 같은 방식입니다.
- exe는 코드 서명을 권장합니다(Windows SmartScreen 경고 방지) \[추정: 사내 인증서 유무\].

### 기술 선택

| 항목 | 선택 | 이유 |
| --- | --- | --- |
| 언어 | Python 3.11 + FastAPI + uvicorn | `bpdeploy` 패키지(검증, 비밀값 계산, inventory)를 그대로 재사용 |
| 화면 | 정적 HTML + 가벼운 JS(빌드 도구 없이) | exe에 함께 묶기 쉽고 폐쇄망에서 동작 |
| 묶기 | PyInstaller 단일 exe | Python 설치 없이 더블클릭 실행 |
| SSH | paramiko | Windows에서 별도 OpenSSH 불필요 |
| VMware | pyVmomi | ovftool을 함께 배포하지 않아도 됨(라이선스 부담 없음) |
| seed ISO | pycdlib | Windows에서 ISO 생성 도구 불필요 |

긴 작업(이미지 업로드, VM 생성, cluster-join)은 백그라운드 작업으로 돌리고 화면은 진행 상태를 주기적으로 받아 그립니다. 작업 상태는 프로젝트 폴더에 저장해 exe를 껐다 켜도 이어서 볼 수 있게 합니다.

### 물리 호스트 배치 검사

이중화 짝(config-db master/slave, reporting-db master/slave, mongo 멤버·arbiter, redis master/replica, sentinel, web 2대)이 같은 물리 호스트(같은 ESXi 또는 같은 KVM 호스트)에 놓이면, 그 호스트 하나가 죽을 때 짝이 함께 죽습니다. 보통 현장에서는 분산 설치를 하므로 막지는 않고, 서버별 설정 화면과 검토 화면에서 경고(V-31)만 띄웁니다. 비유하면 비상구 두 개가 같은 벽에 있으면 "괜찮으세요?"라고 한 번 묻는 정도입니다.

- 판단 기준: KVM은 SSH로 접속한 호스트, VMware는 VM이 놓일 ESXi 호스트(vCenter에서 클러스터만 지정하면 DRS가 정하므로 검사 불가 → 안내 문구 표시).
- vCenter라면 선택 기능으로 짝 VM에 DRS anti-affinity 규칙(VM-VM 분리)을 만들어 줍니다. 기본값은 끔.
- `single`·개발기는 검사하지 않습니다.

### 배포 실패 시 정리

배포 관리자는 이번 배포에서 자기가 만든 자원(VM, 디스크, seed ISO, 업로드한 이미지)을 프로젝트 폴더의 `deploy-ledger.json`에 하나씩 기록합니다. 실패하면 세 가지 중 하나를 고릅니다.

| 선택 | 동작 |
| --- | --- |
| 이어서 하기 | 실패한 VM의 실패 단계부터 다시 실행 (기본) |
| 실패한 VM만 다시 만들기 | 그 VM과 디스크를 지우고 처음부터 다시 배포 |
| 이번 배포 전체 정리 | ledger에 적힌 자원만 지움. 이미 있던 VM·이미지는 건드리지 않음 |

- 지우기 전에 지울 목록을 보여 주고 확인을 받습니다. 이름이 같더라도 ledger에 없는 VM은 지우지 않습니다(다른 사람이 만든 VM 보호).
- cluster-join이 시작된 뒤에는 "전체 정리"를 막고, 실패 단계부터 이어서 하기만 허용합니다(DB 복제가 걸린 상태에서 일부만 지우면 더 꼬이기 때문).
- 명령행 경로에서도 같은 기능을 `bp-deploy-client cleanup --ledger <파일>`로 제공합니다.

### 이미지 버전 관리와 증설

운영 중인 클러스터에 나중에 서버를 추가할 때 새 이미지로 만들면 BP 버전이 섞입니다. 비유하면 같은 아파트 동을 증축하면서 다른 설계도로 짓는 것과 같습니다.

- 출고한 이미지는 버전별로 보관합니다(`images/bp-<BP버전>-ol<OS>-b<빌드>.{qcow2,ova,sha256}`). 오래된 이미지도 그 버전 클러스터가 운영 중이면 지우지 않습니다.
- cluster-join이 끝나면 컨트롤러에 `/etc/bp-deploy/cluster-release.json`(BP 버전, 이미지 이름, 빌드 번호, 날짜)을 남깁니다.
- `--add-node`나 배포 관리자의 증설 화면은 먼저 컨트롤러의 `cluster-release.json`을 읽고, 고른 이미지의 BP 버전이 다르면 멈춥니다(V-32). 빌드 번호만 다르면(OS 패치) 경고만 합니다.
- 클러스터를 업그레이드한 뒤에는 가이드의 업그레이드 절차를 마친 다음 `bp-deploy record-release`로 `cluster-release.json`을 새 버전으로 갱신합니다.

### 이미지 제작 메뉴

배포 관리자에 "이미지 제작" 메뉴를 두어 골든 이미지 제작부터 배포까지 프로그램 하나로 할 수 있게 합니다(2026-12-14 사용자 요청). 제작 자체는 Windows에서 할 수 없으므로(virt-sysprep, qemu-img는 Linux 전용), exe가 KVM 빌드 서버에 SSH로 접속해 그 서버에서 "골든 이미지 제작 (OVA·qcow2)" 장의 B00\~B90을 실행하고 진행만 보여 줍니다. 비유하면 exe는 공장 관제실이고, 실제 생산 라인은 빌드 서버입니다.

| 순서 | 화면 | 입력·동작 |
| --- | --- | --- |
| 1 | 빌드 서버 | KVM 호스트 선택(배포용과 같은 목록), 사전 점검: KVM 사용 가능, `virt-install`·`virt-sysprep`·`qemu-img`·`xorriso` 설치 여부, 디스크 여유 100GB 이상 \[추정\], 인터넷 또는 오프라인 저장소 |
| 2 | 재료 | OL9 ISO, BP RPM(core, web, Users Auth, 선택 List API), 선택 패키지 파일을 PC에서 골라 빌드 서버로 업로드(SHA-256 확인, 이미 있으면 건너뜀) |
| 3 | 빌드 설정 | BP 버전(RPM에서 자동 읽기), 선택 패키지(Elasticsearch, InfluxDB, FFmpeg, monit), 저장소 모드(online/offline), 빌드 번호. 화면 값으로 `build.yaml`을 만들어 올림 |
| 4 | 점검 | `bp-image-build --check build.yaml` 결과 표시. ERROR가 있으면 \[제작\] 비활성 |
| 5 | 제작 진행 | B10\~B90 단계별 진행 막대와 로그 실시간 표시. 실패하면 단계·원인·다음 할 일, \[이어서 하기\] |
| 6 | 출고 검사 | "이미지 출고 전 검사" 표 중 자동으로 가능한 것(봉인 상태 T-13, 서비스 상태, 체크섬) 실행 |
| 7 | 결과물 | qcow2, OVA, SHA-256 목록. \[PC로 내려받기\], \[이미지 보관소에 등록\]("이미지 버전 관리와 증설"의 버전별 보관), \[이 이미지로 배포 시작\] |

- 빌드 서버에는 OVA 서명·검증용 `ovftool`이 없어도 됩니다. OVA는 `tar`로 묶고 `.mf`(SHA-256)를 만들며, `ovftool --schemaValidate` 검사는 도구가 있을 때만 실행합니다 \[추정: 배포 대상 vCenter에서 서명 없는 OVA 허용 여부 확인\].
- 제작 중 exe를 꺼도 빌드는 빌드 서버에서 계속됩니다(`systemd-run`으로 실행). 다시 켜면 진행 상태를 이어서 보여 줍니다.
- 빌드 서버 쪽 실행은 기존 `bp-image-build`(내부적으로 `image-build.yml`, `image-seal.yml`)를 그대로 씁니다. exe는 새 빌드 로직을 갖지 않습니다.
- 구현 위치: `manager/imagebuild.py`, 화면 `manager/web/imagebuild/`. 테스트 T-25: exe로 빌드 서버에서 이미지 제작 → 출고 검사 통과 → 같은 이미지로 single 배포 성공.

## 스크립트 모듈 설계

구현은 두 층으로 나눕니다. Python 입력 도구가 F00(입력 수집)과 F05(검증·inventory 생성)를 끝내면, 그다음 단계는 모두 Ansible playbook이 실행합니다. 시공팀(Ansible)은 "이미 되어 있으면 손대지 않는다"가 기본 규칙이라, 다시 돌려도 같은 결과가 나오는 성질(멱등성)을 단계마다 따로 짤 필요가 거의 없습니다.

| 구분 | Python (bpdeploy) | Ansible |
| --- | --- | --- |
| 단계 | F00, F05, 증설 입력 확인 | F10\~F90, J00\~J90, B20\~B80 |
| 하는 일 | 입력 수집, OVF 변환, 비밀값 계산, V-xx 검증, inventory 생성 | 설정 파일, 패키지, 서비스, DB 계정·복제, 방화벽 |
| 출력 | `/etc/bp-deploy/inventory.yml`, `group_vars/`, `host_vars/`, ansible-`secrets.yml`(0600) | 단계 상태 JSON, `report.json`, 로그 |
| 실패 시 종료 코드 | 2, 3, 6 | 4, 5, 7, 8 (진입점이 콜백 결과를 보고 변환) |

**firstboot.yml 골격** (각 VM에서 `-c local`로 실행. `when` 조건은 아래 F 표의 적용 대상을 그대로 옮긴다)

```yaml
- hosts: localhost
  connection: local
  gather_facts: true
  vars_files:
    - /etc/bp-deploy/ansible-secrets.yml          # Python이 계산한 비밀값, 0600
  roles:
    - { role: bp_identity,   tags: [F10] }   # 호스트명, /etc/hosts
    - { role: bp_network,    tags: [F15] }   # nmcli, 첫 이더넷 장치
    - { role: bp_time,       tags: [F20] }   # chrony
    - { role: bp_tuning,     tags: [F25] }   # sysctl, limits
    - { role: bp_firewall,   tags: [F30] }   # iptables.rules.j2
    - { role: bp_storage,    tags: [F35] }   # 데이터 디스크 마운트
    - { role: bp_config,     tags: [F40] }   # Configuration.cfg, cfgserver.cfg
    - { role: bp_mariadb,    tags: [F45], when: "'config-db' in bp_roles or 'reporting-db' in bp_roles" }
    - { role: bp_mongo,      tags: [F50], when: "'mongo' in bp_roles" }
    - { role: bp_redis,      tags: [F55], when: "'redis' in bp_roles or 'sentinel' in bp_roles" }
    - { role: bp_users_auth, tags: [F60], when: "'users-auth' in bp_roles" }
    - { role: bp_web,        tags: [F65], when: "'web' in bp_roles or 'vrrp' in bp_roles" }
    - { role: bp_elastic,    tags: [F70], when: "'elastic' in bp_roles" }
    - { role: bp_autostart,  tags: [F75] }   # 역할별 서비스 enable
    - { role: bp_dbcreate,   tags: [F80], when: bp_run_dbcreate }
    - { role: bp_finalize,   tags: [F90] }   # 완료 표시, bp-firstboot.service disable
```

**inventory 구성** (inventory.py가 응답 파일에서 생성)

- 위치 그룹: `config_db_master`, `config_db_slave`, `reporting_db_master`, `reporting_db_slave`, `mongo_members`, `mongo_arbiter`, `redis_master`, `redis_replica`, `sentinels`, `config_servers`, `users_auth`, `web`, `rtp`, `screen`, `elastic`.
- 클러스터 그룹(schema v2): `cluster_<name>`. cluster-join은 `--limit cluster_<name>`으로 클러스터 하나씩 처리한다.
- `host_vars/<node>.yml`: `bp_roles`(역할 목록), `bp_ip`, `mariadb_server_id`, `mongo_priority`, `vrrp_priority`.
- `group_vars/all.yml`: 사이트 공통값(도메인, NTP, DNS, BP 버전, 사이트 지문). 비밀값은 group\_vars·host\_vars에 쓰지 않고 ansible-`secrets.yml`(0600)로만 넘긴다.

**role 작성 계약**

- 각 role은 `tasks/main.yml`, `templates/`, `handlers/main.yml`, `defaults/main.yml`만 쓴다. 포트·서비스 이름 같은 상수는 catalog에서 읽고 role에 직접 적지 않는다.
- role의 마지막 task들은 검증이다: `wait_for`로 포트, `systemd`로 서비스 상태, 쿼리 결과를 `assert`로 확인한다.
- 실패는 `fail` 모듈의 msg에 "무엇이 / 왜 / 다음 할 일" 세 줄로 쓴다.

### first-boot 단계 (`bp-firstboot`, 각 VM)

| ID | 이름 | 대상 | 하는 일 | 확인 |
| --- | --- | --- | --- | --- |
| F00 | inputs | 전체 | 잠금, seed ISO·OVF에서 입력 수집, `/etc/bp-deploy/`에 저장 | 세 입력 모두 존재 |
| F05 | validate | 전체 | V-01\~V-32 중 이 노드에 해당하는 규칙 실행, CPU에 avx 플래그가 없으면 WARN(MongoDB 5.0 이상은 AVX 필요) | ERROR 0건 |
| F10 | identity | 전체 | `hostnamectl set-hostname`, machine-id가 비어 있지 않은지 확인(봉인 때 비운 파일은 systemd가 첫 부팅에 이미 새로 만듬. 비어 있을 때만 `systemd-machine-id-setup`), `ssh-keygen -A`, `/etc/hosts`에 전체 호스트 기록(자기 이름은 실제 IP) | `getent hosts <자기 이름>`이 127.0.0.1이 아님 |
| F15 | network | 전체 | `nmcli`로 고정 IP 프로파일 생성, DNS 설정 | 게이트웨이 ping(실패는 WARN) |
| F20 | time | 전체 | timezone, `chrony.conf`, chronyd enable | `chronyc tracking` 동기화(5분 대기, 실패는 WARN. J00에서 ERROR로 재확인) |
| F25 | os-tuning | 전체 | sysctl 재적용, `rtp`면 limits 확인, `/usr/tmp` 존재 | `sysctl -n` 값 일치 |
| F30 | firewall | 전체 | iptables 규칙 렌더링 → `iptables-restore --test` → 적용 → 저장, 서비스 enable | 규칙 수 일치 |
| F35 | storage | `rtp`, `screen`, `config-db`, `reporting-db`, `mongo` | `hosts[].volumes`가 있으면 데이터 디스크를 /data에 마운트하고, 이 VM 역할의 경로(mysql, mongo, audio, screens)를 /data 아래 하위 디렉터리로 bind mount(서비스 시작 전에만. 한 VM에 여러 역할이면 디스크 하나를 나눠 씀), `spuser` 쓰기 권한 | 링크·권한 |
| F40 | bp-config | 전체 | `Configuration.cfg`, `cfgserver.cfg`, `webservers.cfg``  렌더링. server.pem은 secrets에 있으면 그대로 쓰고, 없으면(암호문구 경로) 임시 자체 서명 인증서를 만든 뒤 J40에서 모든 노드 공통 인증서로 교체 ` | 파일 해시 |
| F45 | mariadb | `config-db`, `reporting-db` | `server.cnf` 렌더링(server-id = 10 + hosts 순번), /var/lib/mysql이 비어 있으면 mariadb-install-db --user=mysql --datadir=/var/lib/mysql 실행, 시작, root 비밀번호, 익명 사용자·test DB 삭제, `super`·`readerwriter`·`replicator` 생성(가이드 권한 그대로), tz 테이블 로드, 재시작 | 세 계정 로그인 성공, `@@server_id` 일치 |
| F50 | mongo | `mongo` | `mongod.conf`(bind 전체, wiredTiger, `replSetName`), 인증 시 keyfile, 시작 | 27017 응답. **rs.initiate는 하지 않음** |
| F55 | redis | `redis`, `sentinel` | conf·acl은 파일이 없을 때만 렌더링(force: false), 시작(replica는 master를 스스로 재시도). 파일이 이미 있으면 redis-cli CONFIG GET으로 값만 확인하고 다르면 CONFIG SET + CONFIG REWRITE. 템플릿 필수 키(가이드 Redis 절): redis.conf에 masteruser·masterauth, replica-announce-ip \<hostname>, replica만 replicaof \<master> 6379. sentinel.conf에 sentinel monitor, sentinel auth-user·auth-pass, sentinel-user·sentinel-pass, sentinel resolve-hostnames yes, sentinel announce-hostnames yes | 로컬 `PING` |
| F60 | users-auth | `users-auth` | `users-auth.cfg`, 키 파일 작성(secrets에 키가 있을 때만, chown spuser:spuser, chmod 600). 암호문구 경로에서는 키가 없어도 실패하지 않고 J40이 만들어 배포. **시작은 J40** | 파일 존재 |
| F65 | web | `web`, `vrrp` | nginx conf·upstream 렌더링, `nginx -t`, keepalived conf | `nginx -t` 성공 |
| F70 | elastic | `elastic` | `elasticsearch.yml` 렌더링, enable | 선택 역할 |
| F75 | bp-autostart | 전체 | 역할이 없는 호스트에서 `configserver`, `webportal`, `webagentdesktop`, `clientweb` 자동 시작 해제 | `systemctl is-enabled` |
| F80 | db-create | `config_db.master` (single은 그 1대) | `/usr/lib/servicepattern/setup/dbCreate.sh` 실행 | `sp_config` DB 존재 |
| F90 | finalize | 전체 | report 작성, 상태 `done`, `bp-firstboot.service` disable, 콘솔 배너, 재부팅 |  |

`single` 모드는 F90 후 재부팅되면 `bp-cluster-join`-local.service(Type=oneshot, After=network-online.target bp-firstboot.service, ConditionPathExists=!/var/lib/bp-deploy/state/J90.json, F90이 enable)가 bp-cluster-join --local을 자동으로 한 번 실행해 J40, J50, J60, J70만 수행합니다.

### cluster-join 단계 (`bp-cluster-join`, 컨트롤러 1대)

컨트롤러는 `secrets.deploy_ssh` 키로 다른 노드에 SSH 접속합니다. 이 공개키는 first-boot F10에서 각 노드 `/root/.ssh/authorized_keys`에 `from="<cluster_cidr>"` 제한을 붙여 등록합니다 \[추정: 운영 보안 정책에 맞게 조정\].

| ID | 이름 | 하는 일 | 확인 |
| --- | --- | --- | --- |
| J00 | preflight | 모든 노드 SSH 접속, first-boot 상태 `done`, BP 버전 동일, 시간 오차 1초 미만, 이름 해석 확인 | 하나라도 실패하면 중단(코드 6) |
| J10 | config-db-repl | 가이드 Config DB 복제 4\~9단계: Config Server·Portal 중지 → master에서 `mysqldump --single-transaction --master-data=2 --hex-blob --default-character-set=utf8 --databases sp_config sp_reporting` → slave에 복원 → slave의 `sp_config.data_availability`를 `STATE='SLAVE'`, DATE\_MASTER='2011-01-01 00:00:00'으로(가이드 SQL 그대로) → 덤프 헤더의 파일·위치로 `CHANGE MASTER TO ... MASTER_USER='replicator'` → `START SLAVE` | `Slave_IO_Running=Yes`, `Slave_SQL_Running=Yes`, `Seconds_Behind_Master`가 NULL 아님 |
| J15 | reporting-db-repl | Reporting DB가 Config DB와 다른 호스트일 때만. 같은 호스트면 sp\_reporting이 이미 J10 덤프에 들어 있으므로 skip. 새 설치라 테넌트 DB가 아직 없으므로, master의 현재 위치(`SHOW MASTER STATUS`)로 바로 복제를 건다 \[추정\] | J10과 같음 |
| J20 | mongo-rs | `members[0]`에서 `rs.initiate()``  → rs.add(members[1]) → db.adminCommand({setDefaultRWConcern: 1, defaultWriteConcern: {w: 1}}) → rs.addArb(arbiter) 순서(Mongo 5.0 이상은 기본 write concern을 먼저 정하지 않으면 arbiter 추가가 거부됨). mongo.auth_enabled이면 이어서 localhost 예외로 bpadmin(root)과 super(clusterMonitor) 사용자를 만들고, 이미 있으면 건너뜀 ` | `rs.status()`에 PRIMARY 1, SECONDARY 1, ARBITER 1 (30초 내 수렴, 최대 120초 대기) |
| J30 | redis-ha | 재시작 없이 상태 확인 | master `INFO replication`: `role:master`, `connected_slaves:1`; `sentinel masters` flags가 `master`만; sentinel 3대 |
| J40 | users-auth | 암호문구 경로면 먼저 Users Auth 키쌍과 모든 노드 공통 server.pem을 만들어 해당 노드에 배포(F40 임시 인증서 교체, chown spuser:spuser, chmod 600) → `users_auth` 호스트에서 `systemctl enable --now users-auth` | TCP 45390 수신, 로그에 오류 없음 |
| J50 | bp-start | Config Server를 `config_servers` 순서로 시작 → Portal Web Server 재시작(Redis 설정 반영) → 나머지 호스트 `sp_servers.sh restart` | Config Server TCP 45000 수신 |
| J60 | web-start | nginx, keepalived 시작 | VIP가 한 대에만 있음, `https://<public_hostname>/agentdesktop` 응답 |
| J70 | hc-checklist | H&C 등록 체크리스트 생성·출력 후 **멈춤**(상태 `waiting_operator`) |  |
| J80 | post-verify | `--confirm hc`로 재개. 복제 상태 재확인, 웹 URL 응답, 보고서 작성 |  |
| J90 | finalize | report.json, 선택적으로 `purge-secrets` |  |

**H&C 체크리스트**(`/var/lib/bp-deploy/hc-checklist.md`)에는 호스트마다 다음을 적습니다: `Add host`(Internal host name = `hosts[].name`) → `Bring into service` → 켤 컴포넌트 목록(`bp_components`) → Config Server·Portal이 없는 호스트는 `Mark as Disabled`. 이어서 Users Auth 활성화(테넌트 Advanced 옵션에 {"use\_new\_authentication": true}), Redis Master 1대·Sentinel 전부 Up 확인, `elastic`이 있으면 Full Text Search 설정을 적습니다.

가이드 설치 순서에서는 호스트 등록(4단계)이 복제(10단계)보다 앞입니다. 이 설계는 복제를 먼저 끝내고 등록을 마지막에 하는데, 새 설치에서는 순서를 바꿔도 문제가 없을 것으로 봅니다 \[추정: 랩 테스트 T-07로 확인\].

## 실행 순서, 멱등성, 재시도, 로깅, 오류 처리

### 현장 실행 순서

1. 사전: `bp-deploy-client`로 응답 파일(또는 설치 정보 시트)을 만들고 `bp-validate`로 검증한다.
2. 배포: 모든 VM을 배포한다(VMware는 마법사 입력, KVM은 VM별 seed ISO 연결). 순서는 상관없다.
3. first-boot: 각 VM이 스스로 F00\~F90을 실행하고 재부팅한다. 콘솔에 결과와 사이트 지문이 표시된다.
4. cluster-join: 모든 VM이 `done`이 되면 컨트롤러에서 `bp-cluster-join`을 실행한다. J00이 다른 노드의 상태를 확인하므로, 덜 끝난 노드가 있으면 최대 30분까지 1분 간격으로 기다린다.
5. H&C 등록: J70이 출력한 체크리스트대로 Service Provider에서 등록하고 `bp-cluster-join --confirm hc`로 J80, J90을 마친다.
6. 정리: seed ISO 분리, vApp 암호문구 삭제, 필요하면 `purge-secrets`.

### 멱등성 (다시 돌려도 같은 결과)

- 설정 파일은 `template` 모듈(`backup: yes`)로만 쓴다. 내용이 같으면 손대지 않고(changed=false), 다르면 원본을 백업한 뒤 원자적으로 바꾼다. 실제로 바뀐 경우에만 handler가 서비스를 재시작한다.
- 예외: redis.conf와 sentinel.conf는 서비스가 실행 중에 스스로 고쳐 씁니다(Sentinel은 장애 조치 때 master 주소와 known-replica를, Redis는 replicaof를 기록). template로 매번 덮어쓰면 장애 조치 결과를 되돌리고 매번 changed가 납니다. 그래서 이 두 파일은 처음 만들 때만 template(force: false)으로 쓰고, 그 뒤에는 redis-cli CONFIG GET/SET과 SENTINEL SET으로 필요한 값만 확인하고 맞춥니다. T-10, T-19의 'changed 0건, mtime 변화 없음' 검사에서도 두 파일은 뺍니다. 비유하면, 공장에서 처음 한 번 맞춰 주는 시계 설정은 template, 그 뒤 시계가 스스로 맞추는 시간은 건드리지 않는 것입니다.
- 패키지·서비스·사용자는 `dnf`, `systemd`, `user` 모듈로 원하는 상태만 선언한다.
- DB 계정은 `community.mysql.mysql_user`, 복제 상태는 `community.mysql.mysql_replication`(mode: getreplica)으로 확인해 이미 정상이면 J10을 건너뛴다. Mongo는 `community.mongodb.mongodb_replicaset`이 이미 원하는 멤버 구성이면 아무것도 하지 않는다.
- 모듈이 없는 명령(`command`)은 반드시 `creates:`/`removes:` 또는 앞선 확인 task + `when`으로 감싸고 `changed_when`을 적는다. ansible-lint가 이를 검사한다.
- 되돌리기 어려운 단계(J10의 덤프·복원, F80의 dbCreate.sh)는 "이미 데이터가 있음"을 확인하는 task가 먼저 돌고, `bp_force` 변수에 그 단계 ID가 없으면 `fail`로 멈춘다(종료 코드 8). 비유하면 금고 문은 열쇠가 하나 더 있어야 여는 것과 같다.
- 단계 상태는 `bp_state` 콜백이 태그(단계 ID)별로 `/var/lib/bp-deploy/state/<step>.json`에 남긴다. Ansible 자체가 멱등이므로 완료 단계를 해시로 건너뛰는 로직은 두지 않는다.
- `bp-firstboot --rerun <step>`은 `--tags <step>`으로, `bp-cluster-join --from <step>`은 그 단계부터의 태그 목록으로 바꿔 ansible-playbook에 넘긴다. `--check --diff`로 실제 변경 없이 바뀔 내용만 볼 수 있다(이전 설계의 --dry-run).

### 재시도와 대기

| 대상 | 정책 |
| --- | --- |
| seed ISO·OVF 입력 읽기 | 30초 간격 10회 |
| 서비스 기동 후 포트 대기 (3306, 27017, 6379, 26379, 45390, 45000) | 2초 간격, 최대 120초 |
| chrony 동기화 | 10초 간격, 최대 5분 (first-boot는 WARN, J00은 ERROR) |
| J00 다른 노드 first-boot 완료 대기 | 1분 간격, 최대 30분 |
| Mongo `rs.status()` 수렴 | 5초 간격, 최대 120초 |
| Config DB 복제 `Seconds_Behind_Master` | 5초 간격, 최대 300초 |
| 그 밖의 명령 | 재시도 없음. 실패하면 바로 StepError |

구현: 반복 대기는 `until` + `retries` + `delay`, 포트 대기는 `wait_for`(timeout), J00의 다른 노드 대기는 각 노드의 `state/F90.json`을 읽는 `until` 루프로 만든다. 표에 없는 task는 재시도하지 않는다.

### 로깅

- 사람이 읽는 로그: `ansible.cfg`의 `log_path`로 `/var/log/bp-deploy/firstboot.log`, `join.log`에 남긴다. `bp_state` 콜백이 한 줄 요약(`2026-12-14T13:05:22+0900 INFO F45 mariadb  CREATE USER super ... ok`)을 같은 파일에 덧붙인다.
- 기계가 읽는 요약: `bp_state` 콜백이 `/var/lib/bp-deploy/report.json`(단계별 상태, 소요 시간, 경고 목록, 사이트 지문)을 쓴다.
- 콘솔: 콜백이 진행 단계와 최종 결과를 `/dev/console`과 `/etc/issue`(로그인 화면)에 표시한다. 실패하면 실패 단계, 종료 코드, 로그 경로, 다음 할 일을 보여 준다.
- 비밀값: 비밀값을 다루는 task에는 모두 `no_log: true`를 붙인다. MySQL·Mongo 모듈에는 `login_password` 인자로 넘기고 명령줄에 넣지 않는다. Python 입력 도구도 비밀값을 로그에 쓰지 않는다.
- 로그 레벨: 기본은 일반 출력, `--debug`면 `-vv`로 실행한다. `no_log` task는 자세히 출력해도 가려진다.

### 오류 처리와 종료 코드

오류 메시지는 한 형식으로 통일합니다. Python 단계는 `BpError(code, message, hint)`, Ansible task는 `fail` 모듈의 msg에 같은 세 항목을 씁니다. hint에는 현장 엔지니어가 바로 할 일을 적습니다. 예: "bp-db2가 아직 first-boot 중입니다. 'bp-status'로 확인 후 다시 실행하세요." ansible-playbook의 종료 코드는 그대로 돌려주지 않고, `bin/` 진입점이 `bp_state` 콜백 결과를 보고 아래 코드로 바꿉니다.

| 종료 코드 | 뜻 |
| --- | --- |
| 0 | 성공 |
| 2 | 검증 실패 (V-xx ERROR). 아무것도 바꾸지 않음 |
| 3 | 입력 없음 (seed ISO, OVF 속성, 비밀 값) |
| 4 | 단계 실행 실패 |
| 5 | 다른 실행이 잠금을 잡고 있음 |
| 6 | 다른 노드 대기 시간 초과 또는 사이트 지문 불일치 |
| 7 | 운영자 확인 필요 (J70에서 멈춤, 오류 아님) |
| 8 | 되돌리기 어려운 단계를 `--force` 없이 실행하려 함 |

실패한 단계 뒤의 단계는 실행하지 않습니다. first-boot가 실패하면 `bp-firstboot.service`는 disable하지 않고 상태를 `failed`로 남겨, 원인을 고친 뒤 `systemctl start bp-firstboot` 또는 재부팅으로 실패한 단계부터 이어서 실행합니다.

### 전체 흐름

&#91;embedded content: 배포 전체 흐름 · 4단계\]

서버별 설정은 각 VM이 스스로 끝내고, 서로를 알아야 하는 연결만 마지막에 컨트롤러가 한 번에 처리합니다.

다이어그램이 보이지 않는 곳(markdown 내보내기, Claude Code의 docs/design.md)을 위한 같은 흐름의 텍스트 버전:

```mermaid
flowchart LR
  B[골든 이미지 빌드 B00~B90<br/>KVM 1회 → qcow2·OVA] --> D[VM 배포<br/>이미지 + 배포 옵션 + 입력]
  D --> F[first-boot F00~F90<br/>각 VM이 스스로 설정]
  F --> J[cluster-join J00~J60<br/>컨트롤러가 복제·클러스터 연결]
  J --> H[J70 H&C 체크리스트<br/>사람이 Service Provider에서 등록]
  H --> E[J80·J90 확인과 정리]
```

## 테스트 계획과 Sonnet 개발 지시사항

### 테스트 계획

| ID | 종류 | 내용 | 통과 기준 |
| --- | --- | --- | --- |
| T-01 | 단위 | V-01\~V-32 규칙마다 통과·실패 fixture 1개씩 (`tests/fixtures/`) | 모든 규칙이 기대한 ID로 실패를 보고 |
| T-02 | 단위 | 템플릿 골든 테스트: `answer-single`, `answer-ha`6-lab, answer-`ha10-min` 입력으로 노드별 렌더링 결과를 `tests/golden/`과 비교 | diff 없음 |
| T-03 | 단위 | `derive.py`: 같은 암호문구·사이트명이면 같은 값, 하나라도 다르면 다른 값. 사이트 지문이 노드별 필드에 영향받지 않음. 고정 테스트 벡터(암호문구·사이트명 → 마스터 키·항목 값·지문)와 일치 |  |
| T-04 | 단위 | `ovf.py`: 샘플 `ovfEnv` XML(VMware 형식) → `answer.yaml` 변환 | 기대 YAML과 일치 |
| T-05 | 단위 | `no_log·bp_state 콜백 마스킹: 비밀값이 로그·ansible 출력·report.json`에 남지 않음 | 로그 grep 결과 0건 |
| T-06 | 통합(KVM) | `single` 1대 배포 → first-boot → 자동 join | Service Provider·Agent Desktop 로그인, 내선 8001 안내멘트 (설치 가이드 "로그인 확인") |
| T-07 | 통합(KVM) | `ha`6-lab 6대 배포 → join → H&C 등록 | Config DB Master/Slave 표시, Mongo PRIMARY·SECONDARY·ARBITER, Redis Master 1·Sentinel 전부 Up, Users Auth Running, RTP 2대 Running |
| T-08 | 장애 주입 | 한 VM의 슬롯 IP를 다르게 입력 | J00이 V-23으로 멈추고 해당 노드·필드를 보고 |
| T-09 | 장애 주입 | db2를 늦게 켬 | J00이 기다렸다가 진행, 30분 초과 시 코드 6 |
| T-10 | 멱등성 | first-boot와 cluster-join을 성공 후 다시 실행 | 모든 단계 skip, 설정 파일 mtime 변화 없음(redis.conf·sentinel.conf 제외) |
| T-11 | 멱등성 | F45 도중 VM 강제 종료 후 재부팅 | 실패 단계부터 이어서 성공 |
| T-12 | 통합(VMware) | OVA를 vCenter 마법사로 배포 (`ha6-lab` 중 1대 이상) | 마법사에 배포 옵션·범주 1\~5가 보이고, VM 안에서 값이 정확히 읽힘 |
| T-13 | 이미지 | 봉인한 이미지 2개를 동시에 부팅 | machine-id, SSH host key, MariaDB `@@server_id 모두 서로 다름(MariaDB에는 server_uuid가 없으므로 server_id로 확인)` |
| T-14 | 페일오버 | Config DB master VM 정지 | Config Server가 slave를 master로 선출 (가이드 Config DB 복제 주의사항과 같은 동작) |

### Sonnet 개발 지시사항

**구현 순서** (각 단계마다 테스트까지 끝내고 다음으로)

1. model.py, validate.py, bp-validate + T-01. 실제 서버 없이 개발할 수 있는 부분부터 만든다.
2. catalog/\*.yaml, roles.py, inventory.py + T-02(노드별 inventory·host\_vars 골든 비교).
3. derive.py, ovf.py, inputs.py, cli.py + T-03, T-04.
4. ansible.cfg, bp\_state 콜백, 오프라인 컬렉션 번들 + T-05.
5. firstboot.yml과 role F10\~F90. role마다 molecule 시나리오와 템플릿 골든 테스트를 함께 만든다.
6. cluster-join.yml J00\~J90.
7. image-build.yml, image-seal.yml, packaging/bp.ovf.j2, tools/make-seed-iso.
8. client/bp-deploy-client.
9. README.md(운영자용) 작성.

**추가 구현 순서** (위 9단계 뒤)

10. 골든 이미지 제작 파이프라인: `packaging/ks/bp-ol9.ks`, Packer 템플릿, 내보내기 스크립트 + T-18.
11. `single / aio`, `aio-full` 배포 옵션과 개발기 전용 값 + T-15.
12. `schema_version: 2`(`clusters[]`), `ha16-max` 프리셋, `--ovftool-batch`, `--add-node`, V-27\~V-30 + T-16, T-17.
13. Windows 배포 관리자(manager/): KVM 경로 먼저, 그다음 VMware 경로, 마지막에 PyInstaller exe 묶기와 코드 서명 + T-20\~T-22.

**규칙**

- Ansible은 ansible-core와 이미지에 묶은 컬렉션(ansible.posix, community.general, community.mysql, community.mongodb)만 쓴다. 현장에서 ansible-galaxy나 pip로 내려받지 않는다(폐쇄망).
- Python 입력 도구는 Python 3.9 표준 라이브러리 + PyYAML + Jinja2 + cryptography만 쓴다. 서버 설정을 바꾸는 코드는 Python에 두지 않는다.
- 모듈이 있는 작업은 모듈로 한다. `command`는 모듈이 없을 때만 쓰고 `creates`/`removes` 또는 `changed_when`을 반드시 붙인다. `shell`은 파이프가 꼭 필요할 때만 쓴다.
- 설정 파일은 `template` 모듈(`backup: yes`, mode 지정)로만 쓴다. `lineinfile`은 BP RPM이 설치한 파일의 키 하나만 바꿀 때 쓴다.
- 비밀값을 다루는 task는 모두 `no_log: true`. 비밀값은 `ansible-secrets.yml(0600) 변수로만 받는다. 이름이 비슷한 두 파일을 헷갈리지 않게: secrets.input.yaml은 사람이 넣는 입력(선택), ansible-secrets.yml은 Python(F05)이 입력과 암호문구를 합쳐 Ansible에 넘기는 결과`다.
- 모든 task에 영어 name을 붙이고, 태그는 단계 ID(F45, J10 등)를 쓴다.
- 이 문서에 없는 BP 설정 키나 서비스 이름을 새로 만들지 않는다. 필요하면 # TODO(BP 확인) 주석과 함께 catalog에 상수로 두고 README의 확인 목록에 추가한다.
- &#91;추정\] 표시 항목은 catalog 상수나 role defaults 변수로 분리해, BP 확인 후 코드 수정 없이 바꿀 수 있게 한다.
- 모든 playbook은 `--check --diff`로 실행해도 실패하지 않아야 한다. check 모드에서 건너뛸 task는 `when: not ansible_check_mode`로 표시한다.
- 메시지(콘솔, hint, fail msg)는 한국어, 코드 주석과 식별자는 영어.
- ansible-lint(production 프로파일)와 yamllint 경고 0건.
- 완료 기준: T-01\~T-05와 T-19 자동 테스트 통과, T-06·T-07 랩 통과, bp-validate examples/\*.yaml이 ERROR 0건.

## 골든 이미지 제작 (OVA·qcow2)

골든 이미지는 **KVM에서 한 번 만들고, 같은 디스크를 qcow2와 OVA 두 형식으로 내보냅니다.** 플랫폼마다 따로 만들면 두 이미지의 패키지 버전이 조금씩 어긋나기 쉽습니다. 비유하면 원본 금형은 하나만 두고 거기서 찍어 낸 제품을 두 가지 상자에 담는 방식입니다. 이 장은 '사전 조건과 골든 이미지 빌드' 장의 빌드 단계를 실제 제작 파이프라인으로 구체화한 것입니다.

### 제작 흐름

| 단계 | ID | 하는 일 | 산출물·확인 |
| --- | --- | --- | --- |
| 준비 | B00 | `build.yaml` 작성: BP 버전, RPM 경로(core, web, Users Auth, 선택 List API), 선택 패키지(Elasticsearch, InfluxDB, FFmpeg, monit), 저장소 모드(online, offline) | `bp-image-build --check build.yaml` 통과 |
| OS 설치 | B10 | KVM에서 빌드 VM 생성(4 vCPU, 8GB, 디스크 50GB, BIOS 부팅 \[추정: OVA 호환성\]), OL 9.6 이상 ISO + kickstart(`packaging/ks/bp-ol9.ks`)로 무인 설치 | 설치 완료 후 SSH 접속 가능 |
| OS 기본 | B20 | `dnf -y update`, 재부팅, RHCK 기본 커널, SELinux 비활성, firewalld mask, chrony, `open-vm-tools`와 `qemu-guest-agent` 둘 다 설치, dracut-config-generic 설치 후 dracut -f --regenerate-all | `uname -r`에 `uek` 없음, `getenforce` = Disabled |
| 튜닝 | B30 | sysctl(`/etc/sysctl.d/90-bp.conf`), limits, core dump 경로, 폰트 | `sysctl -n` 값 일치 |
| 서드파티 | B40 | Java 11, MariaDB 10.6, MongoDB, Redis 7.2, Nginx, keepalived, iptables-services, 선택 패키지 | `rpm -q` 버전 기록 |
| BP | B50 | BP RPM 설치, `bp-deploy` 도구 설치(ansible-core, 오프라인 컬렉션 번들 포함), `bp-firstboot.service` enable | `rpm -q servicepattern-core` |
| 고정 | B60 | `dnf versionlock`으로 서드파티 버전 고정, offline 모드면 설치한 RPM을 `/opt/bp-repo`에 로컬 저장소로 보관 | `dnf versionlock list` |
| 서비스 끔 | B70 | '사전 조건과 골든 이미지 빌드' 장 10단계의 모든 서비스 disable, `/etc/bp-image-release`(JSON: BP 버전, RPM 목록, 빌드 일시, 도구 버전) 기록 | `systemctl list-unit-files --state=enabled`에 BP·DB 서비스 없음 |
| 봉인 | B80 | `bp-image-seal` 실행 후 종료 | '사전 조건과 골든 이미지 빌드' 장의 봉인 표 항목이 모두 비어 있음 |
| 내보내기 | B90 | 아래 "내보내기" 참고 | qcow2, OVA, SHA-256 파일 |

B10\~B90 전체를 손으로 하지 않도록 **HashiCorp Packer(qemu 빌더)**로 묶는 것을 권장합니다. Packer가 VM 생성, kickstart 설치, `bp-image-build` 실행, 봉인, 종료까지 한 번에 하고, 내보내기 스크립트가 뒤를 잇습니다 \[추정: 도구 선택은 팀 표준에 맞게 조정\]. Packer를 쓰지 않으면 B10만 손으로 하고 B20\~B80은 `bp-image-build build.yaml` 한 번으로 실행합니다(내부적으로 image-build.yml, image-seal.yml playbook을 실행하므로 Packer의 ansible-local provisioner로도 그대로 호출할 수 있습니다).

### 한 이미지로 두 플랫폼을 지원하기 위한 조건

- 드라이버: OL9 기본 커널에 virtio(KVM)와 vmxnet3·pvscsi(VMware) 드라이버 모듈이 모두 들어 있지만, 빌드한 하이퍼바이저(KVM)에 맞춘 host-only initramfs에는 vmw\_pvscsi·vmxnet3가 빠질 수 있습니다(KVM에서 만든 이미지를 VMware에서 띄우면 루트 디스크를 못 찾는 원인). 그래서 B20에서 dracut-config-generic을 설치하고(또는 /etc/dracut.conf.d/90-bp.conf에 add\_drivers+=' vmw\_pvscsi vmxnet3 virtio\_blk virtio\_scsi virtio\_net ') dracut -f --regenerate-all로 다시 만들며, 커널이 바뀌었으면 B70 봉인 직전에 한 번 더 실행합니다. 확인: lsinitrd | grep -E 'pvscsi|vmxnet3|virtio' \[T-12에서 확인\].
- 게스트 도구: `open-vm-tools`(VMware에서 OVF 속성을 읽는 데 필요)와 `qemu-guest-agent`를 둘 다 설치합니다. 각자 자기 플랫폼에서만 동작합니다.
- NIC 이름: KVM은 `ens3`, VMware는 `ens192`처럼 이름이 다르므로 이미지에 NIC 이름을 고정하지 않습니다. first-boot F15가 첫 번째 이더넷 장치를 찾아 설정합니다.
- 디스크: OVA·qcow2에는 OS 디스크(50GB) 하나만 넣습니다. DB·RTP·화면 녹화용 데이터 디스크는 배포할 때 두 번째 디스크로 추가하고, first-boot F35가 비어 있는 두 번째 디스크를 찾아 /data에 마운트하고 역할 경로(`/var/lib/mysql`, `/var/lib/mongo`, `/usr/lib/servicepattern/audio`, `/usr/lib/servicepattern/screens`)를 /data 아래 하위 디렉터리로 bind mount합니다. 데이터 디스크는 VM당 1개이고 같은 VM의 DB·녹음 역할은 그 디스크를 나눠 씁니다(성능을 나눠야 하면 hosts\[\].volumes에 경로별 디스크를 따로 적음).

### 내보내기

**KVM (qcow2)**

1. `virt-sysprep -a build.qcow2 --operations machine-id,ssh-hostkeys,logfiles,bash-history`
2. `virt-sparsify --compress build.qcow2 bp-<버전>.qcow2`
3. `sha256sum bp-<버전>.qcow2 > bp-<버전>.qcow2.sha256`

**VMware (OVA)**

1. `qemu-img convert -O vmdk -o subformat=streamOptimized build.qcow2 bp-<버전>-disk1.vmdk`
2. `packaging/bp.ovf.j2`를 렌더링해 `bp-<버전>.ovf`를 만듭니다. 들어가는 내용:
   - `VirtualHardwareSection`: 기본 사양과 배포 옵션별 CPU·메모리(`ovf:configuration` 지정 Item), vmxnet3 NIC 1개, 디스크 1개
   - `DeploymentOptionSection`: '입력 전달' 장의 "배포 옵션 = 토폴로지 + 슬롯" 목록
   - `ProductSection`: OVF 속성과 범주 1\~5, `ovf:transport="com.vmware.guestInfo"`
   - `NetworkSection`: `Management` 1개
3. SHA-256 manifest(`.mf`) 생성 후 `ovftool bp-<버전>.ovf bp-<버전>.ova`
4. `ovftool --schemaValidate bp-<버전>.ovf`로 형식 검증

**파일 이름 규칙**: `bp-<BP버전>-ol<OS 부버전>-b<빌드번호>` (예: `bp-5.x.y-ol9.6-b03.ova`). 같은 이름의 qcow2와 OVA는 반드시 같은 빌드에서 나와야 합니다.

### 이미지 출고 전 검사

| 검사 | 기준 |
| --- | --- |
| 봉인 상태 | 이미지를 두 번 띄워 machine-id, SSH host key, MariaDB `@@server_id가 노드별 값(10 + hosts 순번)으로` 서로 다름 (T-13) |
| 서비스 상태 | 첫 부팅 직후 BP·DB 서비스가 하나도 떠 있지 않고 `bp-firstboot`만 실행 |
| 1대 설치 | `single` 토폴로지로 배포해 로그인, 내선 8001 안내멘트까지 확인 (T-06) |
| VMware 마법사 | vCenter에서 배포 옵션과 범주 1\~5가 보이고 값이 VM 안에 전달됨 (T-12) |
| 무결성 | SHA-256 파일과 일치 |

### 이미지 갱신 주기

- BP 버전이 바뀌거나 OS 보안 패치를 반영할 때 이미지를 새로 만듭니다. 이미 설치된 서버는 이미지로 갱신하지 않고 가이드의 업그레이드 절차를 따릅니다.
- 이미지 버전과 응답 파일의 `bp_version`이 다르면 V-21에서 멈추므로, 낡은 이미지로 잘못 배포하는 일을 막을 수 있습니다.

## 개발기 1대 올인원

개발·테스트용으로는 **`single` 토폴로지 하나로 모든 구성요소를 1대에 올립니다.** 배포 마법사에서 배포 옵션 `single / aio`를 고르거나, 응답 파일에 `hosts` 1개만 적으면 됩니다. 가이드의 "데모·교육·기능 테스트" 유형(단일 PC/VM에 DB 포함 전부 설치, i5 이상, 8GB RAM, 디스크 16GB 이상)과 같은 형태입니다.

| 항목 | 개발기 동작 | 운영(HA)과 다른 점 |
| --- | --- | --- |
| 역할 | '역할 정의' 장의 모든 인프라 역할 + BP 프리셋 `all` | 서버 1대가 전부 맡음 |
| Config DB | MariaDB 1개, 복제 없음, `read_only` 해제, `cfgserver.cfg`에 secondary(`*2`) 키 없음 | J10, J15 생략 |
| Reporting DB | Config DB 사용 (가이드: 데모 테넌트는 Config MySQL을 히스토리컬 DB로 사용) | 별도 서버 없음 |
| MongoDB | 1대 단일 멤버 replica set(`rs0`) \[추정: Elastic Sync 호환을 위해. BP 확인 필요\] | arbiter 없음 |
| Redis | master 1 + Sentinel 1, 쿼럼 1 (가이드: 비운영 단일 구성) | replica 없음 |
| Config Server·웹 | 1대에서 모두 자동 시작, VIP 없음, nginx upstream은 자기 자신 | keepalived 없음 |
| Elasticsearch | 선택. 켜면 메모리 16GB 권장 \[추정\] | 별도 호스트 없음 |
| InfluxDB | 선택. 켜면 backup 포트 8088을 반드시 끔 (가이드: Config Server와 8088 충돌) |  |
| 메모리 | `innodb_buffer_pool_size` 1G, BP JVM 힙은 `/etc/servicepattern/jvm.opts/<컴포넌트>`로 조정 가능 \[추정: 기본값 유지 후 부족할 때만\] | 운영은 가이드 값(4G) |
| cluster-join | 첫 부팅 뒤 `--local`로 자동 실행(J40, J50, J60, J70) | 수동 실행 없음 |
| H&C | 호스트 1개에 모든 컴포넌트 활성 |  |

개발기에 필요한 입력은 호스트명, IP, 게이트웨이, DNS, NTP, 시간대, 외부 접속 이름, 사이트 암호문구뿐입니다. 클러스터 구성원 범주(3번)는 보이지 않습니다.

개발기 사양 배포 옵션은 두 가지로 둡니다.

| 배포 옵션 | vCPU | 메모리 | 디스크 | 용도 |
| --- | --- | --- | --- | --- |
| `single / aio` | 4 | 8GB | 50GB | 기능 확인, 교육 |
| `single / aio-full` | 4 | 16GB | 50GB + 데이터 100GB | Elasticsearch·InfluxDB까지 켠 개발 \[추정\] |

## 확장 (30대 이상, 다중 클러스터, 증설)

**가이드상 클러스터 1개의 최대 검증 규모는 16대**(동시 통화 6000, 상담원 세션 5000, RTP 6 + DB 2 + 기타 8)이고, 이를 넘으면 클러스터를 추가합니다. 그래서 30대 규모는 "클러스터 여러 개를 한 사이트로 관리"하는 문제가 됩니다. 비유하면 한 층에 책상을 무한정 놓을 수 없어 두 번째 층을 여는 것과 같습니다. 층마다 관리실(Config DB, Mongo, Redis)이 따로 있어야 합니다.

### 응답 파일: `clusters[]`

`schema_version: 2`에서 `cluster` 하나 대신 `clusters[]`를 허용합니다. v1 파일(`cluster` 하나)은 이름 `default`인 클러스터 1개로 읽습니다.

```yaml
schema_version: 2
site:
  name: acme-seoul
  mode: ha
  ...                         # 공통 값은 그대로
clusters:
  - name: c1
    topology: ha16-max        # 또는 custom
    controller: c1-db1
    public_hostname: cc1.example.com
    cluster_cidr: 10.0.6.0/24 # 클러스터마다 따로 (없으면 site.cluster_cidr)
    vip: {address: 10.0.6.100, virtual_router_id: 51}
    hosts: [...]              # 이 클러스터의 서버만
  - name: c2
    topology: ha16-max
    controller: c2-db1
    public_hostname: cc2.example.com
    cluster_cidr: 10.0.7.0/24
    vip: {address: 10.0.7.100, virtual_router_id: 52}
    hosts: [...]
```

- 클러스터마다 Config DB, Mongo, Redis, Config Server가 따로 있고 cluster-join도 따로 실행합니다.
- 사이트 암호문구는 하나지만, 계산할 때 클러스터 이름을 넣어(`info = "bp-deploy/v2/<클러스터>/<항목>"`) 클러스터마다 다른 비밀값이 나오게 합니다.
- 테넌트를 어느 클러스터에 둘지는 이 도구의 범위 밖입니다. 가이드의 테넌트 export/import 절차를 따릅니다.

### 프리셋 `ha16-max`

가이드 "솔루션 확장"의 16호스트 구성을 그대로 프리셋으로 둡니다: RTP H1–H6, SIP H7·H8, Scenario Engine H7·H8·H10, Router H9·H10·H13·H14, Agent Server H8–H10, Stat H11·H12, Agent Web·Portal·Client Web H11·H12, Config Server H7·H9·H10, Config MySQL H13 master·H14 slave, Reporting MySQL H15 master·H16 slave, MongoDB H14 arbiter·H15·H16, Aggregator H13, Scheduler H13·H14. Redis·Sentinel 배치는 가이드에 16호스트 예시가 없으므로 Mongo와 같은 H14·H15·H16에 둡니다 \[추정\].

### 대규모 배포의 입력 방식

30대에 클러스터 구성원 칸(범주 3)을 VM마다 채우게 하면 VM 하나에 60칸, 이를 30번 반복해야 합니다. 그래서 대규모에서는 마법사 입력을 줄입니다.

- **사이트 코드**: `bp-deploy-client`가 만든 응답 파일을 압축·base64한 문자열(`bp.answer_b64`)을 범주 3 대신 한 칸에 붙여 넣습니다. VM마다 따로 입력하는 값은 호스트명, IP, 배포 옵션, 암호문구뿐입니다.
- 문자열이 OVF 속성 길이 제한을 넘으면 seed ISO를 씁니다. 같은 ISO를 모든 VM에 연결하면 됩니다.
- 범주 3(슬롯별 칸)은 슬롯 10개 이하 토폴로지(`single`, `ha6-lab`, `ha10-min`)에서만 보이게 합니다.
- `bp-deploy-client`에 `--ovftool-batch` 옵션을 두어 서버 30대의 `ovftool` 배포 명령을 한 번에 만들어, 마법사를 30번 열지 않고 명령행으로 배포할 수 있게 합니다.

### cluster-join의 대규모 처리

- J00 사전 점검은 노드 전체에 병렬로 SSH 접속합니다(동시 10개).
- J50의 `sp_servers.sh restart`는 RTP 호스트를 2대씩 나눠 재시작하고, 나머지 호스트는 병렬로 처리합니다.
- J70 H&C 체크리스트는 호스트별 표 외에 컴포넌트별 표("SIP Processor: H7, H8")도 출력해, 수동 등록할 때 화면을 덜 오가게 합니다.

### 운영 중 서버 추가 (증설)

RTP, 상담원 연결 멀티플렉서 같은 서버를 운영 중에 추가하는 절차입니다. 가이드의 N+1 확장에 해당합니다.

1. 응답 파일 `hosts[]`에 새 서버를 추가하고 `bp-validate`로 검증합니다.
2. 새 VM을 같은 이미지로 배포합니다. first-boot는 새 서버만 설정합니다.
3. 컨트롤러에서 `bp-cluster-join --add-node <이름>`를 실행합니다.
   - 기존 노드들의 `/etc/hosts`와 iptables에 새 서버를 반영합니다. 설정 파일만 다시 쓰고 서비스는 재시작하지 않습니다.
   - 새 서버에만 J40\~J60 중 해당 역할 단계를 실행합니다.
   - 새 서버의 H&C 체크리스트만 출력합니다.
4. DB·Mongo·Redis·Config Server처럼 **짝이 있는 역할은 증설 대상이 아닙니다.** `--add-node`는 그런 역할이 있으면 V-27 오류로 멈춥니다.

### 추가 검증 규칙

| ID | 수준 | 규칙 | 근거 |
| --- | --- | --- | --- |
| V-27 | ERROR | `--add-node` 대상에 짝이 있는 역할(config-db, reporting-db, mongo, redis, sentinel, config-server)이 있음 | 증설은 N+1 역할만 |
| V-28 | WARN | 클러스터 하나의 호스트가 16대 초과, 또는 RTP가 6대 초과 | 솔루션 확장: 단일 클러스터 최대 검증 용량 |
| V-29 | ERROR | 클러스터 간 호스트명·IP·VIP·`virtual_router_id` 중복 |  |
| V-30 | ERROR | 한 호스트가 두 클러스터에 속함 |  |
| V-31 | WARN | 이중화 짝 역할이 같은 물리 호스트에 배치됨 | 배포 관리자 "물리 호스트 배치 검사" |
| V-32 | ERROR | 증설 이미지의 BP 버전이 cluster-release.json과 다름 (빌드 번호만 다르면 WARN) | "이미지 버전 관리와 증설" |

### 추가 테스트

| ID | 내용 | 통과 기준 |
| --- | --- | --- |
| T-15 | `single / aio` 개발기에서 Elasticsearch·InfluxDB 켜고 설치 | Full Text Search 동작, 8088 충돌 없음 |
| T-16 | `ha6-lab`에 RTP 1대를 `--add-node`로 증설 | 기존 서비스 재시작 없이 새 RTP가 H&C에서 Running |
| T-17 | `clusters[]` 2개 응답 파일로 검증·렌더링 (단위) | 클러스터별 비밀값이 서로 다르고 V-29, V-30 동작 |
| T-18 | 이미지 출고 전 검사 전체 | 위 "이미지 출고 전 검사" 표 모두 통과 |
| T-19 | ansible-lint(production 프로파일), yamllint, role별 molecule 시나리오, firstboot.yml을 실제로 두 번 실행(--check가 아닌 실제 실행, 두 번째는 --diff로 변경 내용 표시) | 경고 0건, 두 번째 실행에서 changed 0건(redis.conf·sentinel.conf 제외) |
| T-20 | Python이 없는 Windows PC에서 exe로 KVM 호스트에 ha6-lab 배포 (이미지 업로드부터 H&C 체크리스트까지) | T-07과 같은 결과, 손으로 친 명령 0개 |
| T-21 | exe로 vCenter와 ESXi 단독 각각에 OVA 배포(ESXi 단독은 seed ISO 방식과 guestinfo.bp.\* 방식 둘 다) | 배포 옵션·OVF 속성이 VM 안에서 정확히 읽힘(T-12 기준), 사양·데이터 디스크가 화면 값과 같음 |
| T-22 | 보안: 다른 PC에서 로컬 웹 접속 시도, 토큰 없는 요청, 로그·.bpproj에 비밀값 검색 | 접속 거부, 비밀값 0건 |
| T-23 | ha6-lab 배포 중 4번째 VM에서 강제 실패 → "이번 배포 전체 정리". 같은 이름의 기존 VM 1대를 미리 만들어 둠 | 만든 자원만 삭제, 기존 VM은 남음 |
| T-24 | 다른 BP 버전 이미지로 --add-node, db1·db2를 같은 호스트에 배치 | V-32로 멈춤, V-31 경고 표시 |

## 미확정 항목과 출처

### BP에 확인해야 할 것

- [ ] 골든 이미지(OVA/qcow2) 배포 방식이 라이선스·지원 정책상 허용되는지. 배포 가이드에는 "Ansible 스크립트로 자동화 가능(지원팀 문의)"만 있습니다.
- [ ] MongoDB 버전: 설치 페이지 7.0 vs 서드파티 페이지 4.4(Power Dialer는 4.4 필수라고 기재).
- [ ] `Hosts & Components` 등록을 자동화할 API 유무. 없으면 v1처럼 체크리스트로 수동 등록.
- [ ] Users Auth RPM 이름과 입수처, BP 서비스의 정확한 systemd 이름 목록(`configserver`, `webportal`, `webagentdesktop`, `clientweb`, `agentserver`, `scheduler`, `users-auth`, `elastic_sync`, `listapi` 외).
- [ ] `dbCreate.sh`가 대화 없이 실행되는지, 다시 실행하면 어떻게 되는지.
- [ ] 호스트 등록(H&C)을 DB 복제 뒤에 해도 되는지 (가이드 설치 순서는 등록이 먼저).
- [ ] 새 설치에서 Reporting DB 복제를 덤프 없이 현재 위치부터 걸어도 되는지 (J15).

* [ ] 개발기 1대에서 MongoDB를 단일 멤버 replica set으로 돌려도 되는지, Elastic Sync가 replica set을 요구하는지.
* [ ] 16대 구성(솔루션 확장)에서 Redis·Sentinel 권장 배치.

### 환경에서 확인해야 할 것

- [ ] `python3-pyyaml`, `python3-jinja2`, `python3-cryptography`가 OL9 저장소에 있는지. ansible-core, python3-PyMySQL, python3-pymongo도 같이 확인하고, 묶어 넣을 컬렉션(community.mysql, community.mongodb) 버전이 OL9의 ansible-core 버전을 지원하는지.
- [ ] vCenter 버전에서 `ovf:configuration`으로 배포 옵션별 속성 표시가 되는지, OVF 속성 문자열 길이 제한.
- [ ] RHCK 전환·SELinux 비활성 명령, `dnf versionlock` 사용이 고객 보안 정책과 맞는지.
- [ ] cluster-join용 SSH 키(`from=` 제한)가 고객 보안 정책에 맞는지.
- [ ] 배포 관리자: 고객 KVM 호스트에 SSH 계정(libvirt 그룹 또는 sudo)을 받을 수 있는지, 대상 ESXi가 API 쓰기를 허용하는 라이선스인지, 사내 코드 서명 인증서가 있는지, 백신이 PyInstaller exe를 막지 않는지.

### 출처

BP 지식 베이스(공식 가이드 한국어 요약) 기준이며, 원문은 `https://help.brightpattern.com/latest:<Guide>/<slug>`입니다.

- [Installation-guide-linux/BrightPatternContactCenterInstallationontheFirstHost](https://help.brightpattern.com/latest:Installation-guide-linux/BrightPatternContactCenterInstallationontheFirstHost)
- [Installation-guide-linux/InstallationontheRemainingHosts](https://help.brightpattern.com/latest:Installation-guide-linux/InstallationontheRemainingHosts)
- [Installation-guide-linux/OperatingSystemInstallation](https://help.brightpattern.com/latest:Installation-guide-linux/OperatingSystemInstallation)
- [Installation-guide-linux/DisablingAuto-StartofUnnecessaryConfigandWebServers](https://help.brightpattern.com/latest:Installation-guide-linux/DisablingAuto-StartofUnnecessaryConfigandWebServers)
- [Installation-guide-linux/MariaDBInstallation](https://help.brightpattern.com/latest:Installation-guide-linux/MariaDBInstallation)
- [Installation-guide-linux/MongoDBInstallation](https://help.brightpattern.com/latest:Installation-guide-linux/MongoDBInstallation)
- [Installation-guide-linux/JavaRuntimeEnvironmentInstallation](https://help.brightpattern.com/latest:Installation-guide-linux/JavaRuntimeEnvironmentInstallation)
- [Installation-guide-linux/ThirdPartySoftware](https://help.brightpattern.com/latest:Installation-guide-linux/ThirdPartySoftware)
- [Installation-guide-linux/NginxConfiguration](https://help.brightpattern.com/latest:Installation-guide-linux/NginxConfiguration)
- [Installation-guide-linux/VRRPConfiguration](https://help.brightpattern.com/latest:Installation-guide-linux/VRRPConfiguration)
- [Installation-guide-linux/HostRegistrationandComponentsAssignment](https://help.brightpattern.com/latest:Installation-guide-linux/HostRegistrationandComponentsAssignment)
- [Installation-guide-linux/LoggingIn](https://help.brightpattern.com/latest:Installation-guide-linux/LoggingIn)
- [Deployment-guide/InstallationProcess](https://help.brightpattern.com/latest:Deployment-guide/InstallationProcess)
- [Deployment-guide/ConfigDatabaseReplication](https://help.brightpattern.com/latest:Deployment-guide/ConfigDatabaseReplication)
- [Deployment-guide/ReportingDatabaseReplication](https://help.brightpattern.com/latest:Deployment-guide/ReportingDatabaseReplication)
- [Deployment-guide/MongoDBReplication](https://help.brightpattern.com/latest:Deployment-guide/MongoDBReplication)
- [Deployment-guide/RedisInstallation](https://help.brightpattern.com/latest:Deployment-guide/RedisInstallation)
- [Deployment-guide/AuthenticationServiceInstallation](https://help.brightpattern.com/latest:Deployment-guide/AuthenticationServiceInstallation)
- [Deployment-guide/Firewalls](https://help.brightpattern.com/latest:Deployment-guide/Firewalls)
- [Deployment-guide/ServerPortUsage](https://help.brightpattern.com/latest:Deployment-guide/ServerPortUsage)
- [Deployment-guide/MinimumProductionConfiguration](https://help.brightpattern.com/latest:Deployment-guide/MinimumProductionConfiguration)
- [Deployment-guide/DeploymentTypes](https://help.brightpattern.com/latest:Deployment-guide/DeploymentTypes)
- [Deployment-guide/SolutionExpansion](https://help.brightpattern.com/latest:Deployment-guide/SolutionExpansion)
- [Deployment-guide/Prerequisites](https://help.brightpattern.com/latest:Deployment-guide/Prerequisites)
- [Service-provider-guide/HostsandComponents](https://help.brightpattern.com/latest:Service-provider-guide/HostsandComponents)
- 배포 마법사 입력 화면 참고: 프로젝트 파일 "Avaya 나도 할수 있다\_무작정 따라 하기\_v1.3.pdf" 3-3 CM 설치, 3-5 SMGR 설치, 3-11-1 SBCE OVA 배포
