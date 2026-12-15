# 랩 테스트 절차 (사람이 KVM 랩에서 실행)

상태: 2단계 작성 (리드). 대상: T-13(봉인), T-06(single). 3단계에서 T-07, T-12, T-20~T-25를 덧붙입니다.
기준: `docs/design.md` "테스트 계획", "골든 이미지 제작", "이미지 출고 전 검사", "개발기 1대 올인원".

결과는 리드 세션에 그대로 붙여 넣습니다. 비밀값(암호문구, secrets 파일 내용)은 붙이지 않습니다.

- 각 VM: `/var/log/bp-deploy/firstboot.log`, `/var/log/bp-deploy/join.log`, `/var/lib/bp-deploy/report.json`, `bp-status --json` 출력
- 실패했으면 실패 단계의 `state/<step>.json`과 `journalctl -u bp-firstboot -b` 끝 200줄

## 0. 준비

| 항목 | 내용 |
| --- | --- |
| KVM 호스트 | OL9 또는 RHEL9 계열, `virt-install`, `virt-sysprep`, `virt-sparsify`, `qemu-img`, `xorriso`(또는 genisoimage), 여유 디스크 100GB 이상 |
| 빌드 PC | 저장소 체크아웃, Packer(qemu 플러그인), 인터넷 또는 컬렉션 tarball |
| 재료 | OL 9.6 이상 ISO, BP RPM(`servicepattern-core`, `servicepattern-web`, Users Auth) |
| 네트워크 | 브리지 1개(예: `br0`), 고정 IP 3개(빌드 VM과 T-13용 2개, T-06용 1개는 재사용 가능) |

### 0-1. 오프라인 컬렉션 번들 만들기 (D-51, 빌드 PC에서 한 번)

```bash
# Galaxy에 접속되는 경우
tools/bundle-collections.sh download /tmp/bp-collections
tools/bundle-collections.sh install /tmp/bp-collections
# Galaxy가 막히고 GitHub만 되는 경우
tools/bundle-collections.sh git
# 공통: 고정 버전과 일치하는지 확인 (Packer도 같은 검사를 먼저 함)
tools/bundle-collections.sh verify
```

기대: `verify`가 네 컬렉션(ansible.posix 1.5.4, community.general 8.6.0, community.mysql 3.9.0, community.mongodb 1.7.4)을 모두 OK로 표시.

## 1. 이미지 만들기 (B00~B90)

1. `build.yaml`을 작성하고 빌드 서버에서 `bp-image-build --check build.yaml`이 ERROR 0건인지 확인합니다.
2. Packer로 B10~B80을 실행합니다.
   ```bash
   packer init packaging/packer/
   packer build -var iso_url=<OL9 ISO> -var iso_checksum=sha256:<값> \
     -var ssh_pubkey_file=<빌드용 공개키> -var ssh_private_key_file=<빌드용 개인키> \
     -var build_yaml=build.yaml packaging/packer/
   ```
3. 내보내기: `tools/export-qcow2 --src <build.qcow2> --out-dir images/` (먼저 `--dry-run`으로 명령 확인).
4. 기록할 것: Packer 출력 끝 100줄, B50의 컬렉션 검사와 syntax-check 결과(ok), 결과물 이름(`bp-<BP버전>-ol<OS>-b<빌드>.qcow2`)과 `.sha256`.

통과 기준:
- B50 "collection bundle" 검사와 `firstboot.yml`·`cluster-join.yml` syntax-check가 ok.
- B70 뒤 `systemctl list-unit-files --state=enabled`에 BP·DB 서비스가 없고 `bp-firstboot.service`만 enabled.
- `sha256sum -c bp-<BP버전>-ol<OS>-b<빌드>.qcow2.sha256` 일치. 아래에서 `<이미지>`는 이 qcow2 경로입니다.

## 2. T-13 봉인 확인 (이미지 2개 동시 부팅)

목적: 봉인한 이미지로 만든 두 VM의 machine-id, SSH host key, MariaDB `@@server_id`가 서로 다른지(설계서 T-13, "이미지 출고 전 검사").

1. `examples/answer-ha6-lab.yaml`을 복사해 랩 IP로 고치고, DB 두 대(config-db master·slave 슬롯)의 seed ISO만 만듭니다.
   ```bash
   bp-validate answer.yaml                       # ERROR 0건
   tools/make-seed-iso answer.yaml secrets.input.yaml --out seeds/ --only <db1 이름> --only <db2 이름>
   ```
   암호문구 경로로 시험하려면 secrets 파일 대신 암호문구 1줄이 든 파일(0600)을 `--passphrase-file`로 줍니다(D-43, seed의 `site-passphrase` 파일이 됨). 배포 관리자 KVM 경로가 이 방식입니다.
   ```bash
   tools/make-seed-iso answer.yaml --passphrase-file ./site-passphrase.txt --out seeds/ --only <db1 이름> --only <db2 이름>
   ```
   만들어지는 ISO 이름은 `seeds/seed-<호스트명>.iso`입니다.
2. 같은 qcow2를 백킹으로 디스크 2개를 만들고 각 VM에 자기 seed ISO를 붙여 **동시에** 켭니다.
   ```bash
   qemu-img create -f qcow2 -F qcow2 -b <이미지> db1.qcow2
   qemu-img create -f qcow2 -F qcow2 -b <이미지> db2.qcow2
   virt-install --name db1 --memory 8192 --vcpus 4 --import --disk db1.qcow2 \
     --disk seeds/seed-<db1 이름>.iso,device=cdrom --network bridge=br0 --os-variant generic --noautoconsole
   # db2도 같은 방식
   ```
3. 첫 부팅 직후(F45 전) 서비스 상태: `systemctl --type=service --state=running | grep -E 'maria|mongo|redis|nginx|servicepattern'`가 비어 있고 `bp-firstboot`만 실행 중.
4. first-boot가 끝나면(`bp-status`의 overall `done`) 두 VM에서 각각:
   ```bash
   cat /etc/machine-id
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   mysql -e 'SELECT @@server_id'        # root 소켓 인증이 막혀 있으면 super 계정으로
   ```

통과 기준: machine-id 다름, SSH host key 지문 다름, `@@server_id`가 각각 `10 + hosts 순번`이고 서로 다름. 두 VM 모두 `report.json`의 F 단계가 `done`(해당 없는 단계는 `skipped`).

시험 뒤 두 VM은 지웁니다. 이 VM들로 cluster-join을 하지 않습니다(ha6-lab 나머지 4대가 없음).

## 3. T-06 single 1대 배포 → first-boot → 자동 join

목적: `single` 1대가 사람 손 없이 first-boot와 cluster-join(--local)까지 가고, 로그인과 내선 8001 안내멘트가 되는지(설계서 T-06, "개발기 1대 올인원").

### 3-1. 명령행 경로

1. `examples/answer-single.yaml`을 복사해 IP·게이트웨이·DNS·NTP·`public_hostname`을 랩 값으로 바꾸고 `bp-validate answer.yaml`.
2. seed ISO를 만들고(암호문구 경로면 secrets 파일 대신 `--passphrase-file <파일>`) VM을 만듭니다. 사양은 catalog `aio` 기본값 이상.
   ```bash
   tools/make-seed-iso answer.yaml secrets.input.yaml --out seeds/
   qemu-img create -f qcow2 -F qcow2 -b <이미지> bp-aio.qcow2
   qemu-img create -f qcow2 bp-aio-data.qcow2 100G          # 데이터 디스크를 쓸 때만
   virt-install --name bp-aio --memory 16384 --vcpus 8 --cpu host-model --import \
     --disk bp-aio.qcow2 --disk bp-aio-data.qcow2 --disk seeds/seed-bp-aio.iso,device=cdrom \
     --network bridge=br0 --os-variant generic --noautoconsole
   ```
3. 콘솔(`virsh console bp-aio`)이나 SSH로 진행을 봅니다: `bp-status`(사람용), `bp-status --json`.
4. 기대 흐름:
   - first-boot F00~F90이 `done`, F90 뒤 약 15초 후 재부팅(D-47).
   - 재부팅 뒤 `bp-cluster-join-local.service`가 `bp-cluster-join --local`로 **J20, J40, J50, J60, J70**을 실행(D-42).
   - J70에서 멈춤: `bp-status`의 overall `waiting_operator`, 종료 코드 7, `/var/lib/bp-deploy/hc-checklist.md` 생성.
5. `/var/lib/bp-deploy/hc-checklist.md`대로 Service Provider에서 호스트 등록을 하고 `bp-cluster-join --local --confirm hc`(J80, J90).
6. 정리(설계서 "현장 실행 순서" 6): seed ISO를 분리하고 KVM 호스트에서 지웁니다(`virsh change-media bp-aio sda --eject` 등, 장치 이름은 `virsh domblklist bp-aio`로 확인). 암호문구 평문이 들어 있으므로 반드시 지웁니다(OI-47).
7. 로그인 확인(설치 가이드 "로그인 확인"): Service Provider 로그인, Agent Desktop(`https://<public_hostname>/agentdesktop`) 로그인, 내선 8001 안내멘트.

### 3-2. 배포 관리자 경로(선택, exe 빌드 후)

1~9단계 화면에서 KVM 호스트 등록(지문 확인) → qcow2 업로드 → `single` 선택 → 배포. 10단계에서 F 단계 진행 막대, 11단계에서 join-local 진행 감시, 12단계에서 체크리스트 확인 후 [등록 완료]. `deploy-ledger.json`에 VM·디스크·seed ISO가 기록되는지 확인합니다.

### 3-3. 재실행·장애 확인 (T-06과 함께)

| 확인 | 방법 | 기대 |
| --- | --- | --- |
| T-19 실서버 | J70 대기 상태에서 `bp-firstboot --rerun F10,F15,F20,F25,F30,F35,F40,F45,F50,F55,F60,F65,F70,F75,F80` | 모든 단계 changed 0. redis.conf·sentinel.conf mtime 그대로 |
| F80 보호 | 위 재실행에서 F80 | 마커로 건너뜀. 마커를 지우면 `[E8]`, 종료 코드 8 |
| J70 대기 중 재부팅 | `reboot` | join-local이 ansible을 돌리지 않고 7로 끝나고 BP가 재시작되지 않음(D-50) |
| first-boot 실패 뒤 재개 | 실습용 VM에서 F45 전에 mariadb 바이너리 이름을 바꿔 실패시킨 뒤 원복, 재부팅 | `bp-firstboot.service`가 다시 돌아 F00부터 실행하되 끝난 단계는 changed 0, F45부터 실제 작업 후 F90 `done`(unit Condition 제거, qa M2) |
| 비밀값 | `grep -rF '<암호문구 일부>' /var/log/bp-deploy /var/lib/bp-deploy/report.json /var/lib/bp-deploy/state` | 0건(T-05) |

## 4. 2단계에서 모의로만 확인한 항목 (랩에서 볼 것)

### first-boot (F10~F90)
- F10: `hostnamectl`, machine-id 재생성, authorized_keys(D-44: 기본 `from=` 없음)로 컨트롤러·설치 PC 접속.
- F15: 실제 `nmcli -t -f ipv4.*` 출력(DNS 여러 개)과 프로파일 비교, `connection up` 뒤 IP 유지.
- F20: `chronyc tracking`의 `Leap status : Normal` 판정, `timedatectl set-timezone`(molecule은 UTC만).
- F25: 값이 다를 때 `sysctl -w` 적용 경로(molecule에서는 안 탐).
- F30: template validate의 `iptables-restore --test`, `systemctl reload iptables`, 규칙 수 비교.
- F35: 두 번째 디스크 자동 선택, mkfs.xfs, UUID 마운트, 기존 데이터 `cp -a` 후 bind mount, 재부팅 뒤 fstab.
- F40: 임시 자체 서명 server.pem(키+인증서)을 nginx·BP가 읽는지.
- F45(가장 중요): MariaDB 10.6에서 root 비밀번호 설정·익명 사용자 삭제·tz 로드의 첫 실행과 재실행 멱등, `mariadb-install-db` creates 경로, PyMySQL 포함 여부, 가이드 권한.
- F50: mongod 시작·27017, keyfile 권한 0400.
- F55: redis-cli `-x` stdin으로 CONFIG SET masterauth, SENTINEL CONFIG SET sentinel-pass, SENTINEL SET auth-pass가 개행 없이 들어가는지. 장애 조치 뒤 재실행해도 sentinel.conf를 덮지 않는지.
- F60·F65: users-auth 키 위치, 실제 `nginx -t`, keepalived.conf 문법.
- F75: BP 유닛 이름(configserver, webportal, webagentdesktop, clientweb) 존재.
- F80: `dbCreate.sh` 비대화 실행, 인자·stdin, 실행 시간(기본 제한 1800초).
- F90: `systemd-run` 예약 재부팅 전에 콜백이 F90.json을 `done`으로 쓰는지, 콘솔 `/etc/issue` 블록(옛 `/etc/issue.d` 배너 없음).

### cluster-join (J00~J90, T-07에서 본격 확인)
- J00: 30대 규모 병렬 접속, 같은 IP로 VM을 다시 만든 경우 known_hosts 안내(OI-44).
- J10: `--defaults-extra-file` 덤프·복원, `START SLAVE` 뒤 IO/SQL Yes, `data_availability` SQL, 데이터 있는 slave에서 `[E8]`, 정상 복제 시 재실행 건너뜀, 소켓 경로.
- J15: `SHOW MASTER STATUS` 위치로 복제(OI-07).
- J20: single 단일 멤버 initiate, ha 멤버 추가 → setDefaultRWConcern → arbiter, auth 사용자 생성과 재실행 멱등.
- J30: 실제 `INFO replication`, `SENTINEL master` 출력 형식.
- J40: users-auth 기동, 45390, 공통 server.pem으로 nginx 기동.
- J50: Config Server 순서 기동, 45000, Portal 재시작, `sp_servers.sh` 경로, RTP 2대씩(J50 재시작은 T-10 changed 0 예외, D-50).
- J60: VIP가 한 대에만, `https://<VIP>/agentdesktop` 응답.
- J70: 체크리스트 문구를 Service Provider 화면 용어와 대조.

### 배포 관리자 KVM
- `virt-install --print-xml` → `virsh define`, `--os-variant generic`, `--cpu host-model`, 게스트 AVX 노출.
- 백킹 파일과 seed ISO(0600) 권한이 qemu 사용자로 읽히는지, pool 디렉터리 SFTP 쓰기 권한.
- `virsh pool-info --bytes` 형식, `virsh domifaddr --source lease|agent|arp` 중 동작하는 것.
- 수 GB qcow2 업로드 진행률, 끊겼을 때 `.part` 잔재, SHA-256 확인 시간.
- 하이퍼바이저 지문이 `ssh-keygen -lf`(SHA256) 값과 같은지, deploy_ssh ed25519 키로 VM sshd 인증.
- cluster-join 로그 스트리밍과 긴 실행 중 SSH 끊김, 종료 코드 7 처리, single join-local 감시.
- Windows에서 `pyinstaller manager/packaging/manager.spec`에 paramiko, pycdlib 포함.
