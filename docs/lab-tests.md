# 랩 테스트 절차 (사람이 KVM 랩에서 실행)

상태: 3단계 갱신. 대상: T-13(봉인), T-06(single) (2단계), T-07(ha6-lab), T-12(vCenter 마법사), T-16(증설), T-17(2클러스터), T-20~T-25(배포 관리자, 이미지 제작) (3단계, 아래 5~14장).
3단계 시험은 대부분 사람이 실제 KVM 랩, vCenter, ESXi, Windows PC에서만 할 수 있습니다. 개발 환경은 모의 객체로만 확인했습니다.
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

---

# 3단계 시험 (5~15장)

각 시험의 형식: 목적, 사전 조건, 절차, 기대 결과, 리드에게 붙여 줄 것. 공통으로 붙일 로그는 이 문서 맨 위 목록(각 VM의 `firstboot.log`, `join.log`, `report.json`, `bp-status --json`)과 같습니다. 암호문구와 `secrets` 파일 내용은 붙이지 않습니다.

시험 전 한 번: 컨트롤러에서 `cat /var/lib/bp-deploy/hc-checklist.md`로 체크리스트 문구를 Service Provider 화면의 실제 용어와 대조해 어긋난 문구를 적어 둡니다(OI-40).

## 5. T-07 ha6-lab 6대 배포 → cluster-join → H&C 등록 (KVM)

목적: 이중화 6대(app1, app2, db1, db2, rtp1, rtp2)가 first-boot 후 cluster-join과 H&C 등록까지 가서 설계서 T-07 기준을 모두 만족하는지. OI-06(복제를 먼저 하고 등록을 나중에 해도 되는지), OI-07(J15), OI-05(dbCreate.sh)도 이 시험에서 확인합니다.

사전 조건:
- 0장 준비물, 1장의 qcow2 이미지(`<이미지>`). 고정 IP 6개와 VIP 1개(같은 `cluster_cidr` 안), 브리지 `br0`.
- 설치 PC의 `examples/answer-ha6-lab.yaml`을 복사해 랩 값으로 고친 `answer.yaml`, 사이트 암호문구 파일 `site-passphrase.txt`(0600).

절차:
1. 검증: `bin/bp-validate answer.yaml --passphrase-file site-passphrase.txt`가 ERROR 0건. 출력의 사이트 지문을 적어 둡니다.
2. seed ISO 6개: `tools/make-seed-iso answer.yaml --passphrase-file site-passphrase.txt --out seeds/`.
3. VM 6대를 3장(T-06)과 같은 방식으로 만듭니다. DB 2대와 RTP 2대는 데이터 디스크(DB 100GB 이상, RTP 50GB 이상 등 랩 사정에 맞게)를 `--disk`로 더 붙입니다. **켜는 순서는 일부러 섞습니다**(예: rtp2, app1, db2, db1, app2, rtp1).
4. 각 VM에서 `bp-status`가 `done`이 될 때까지 기다립니다. 콘솔 사이트 지문 6개가 1단계 값과 같은지 확인합니다.
5. 컨트롤러(`bp-db1`)에서 `bp-cluster-join`. J70에서 종료 코드 7, `waiting_operator`로 멈추는지 봅니다. J00 로그에서 덜 끝난 VM을 기다린 흔적(있다면)을 봅니다.
6. `hc-checklist.md`대로 Service Provider에서 호스트 6대 등록. Config DB Master/Slave, Redis Master 1·Sentinel, Users Auth, RTP 2대가 모두 켜지는지 봅니다.
7. `bp-cluster-join --confirm hc`(J80, J90).
8. 아래 "확인" 명령을 실행합니다.
9. seed ISO 6개를 분리·삭제(`virsh change-media <VM> sda --eject` 등, 장치 이름은 `virsh domblklist <VM>`).

확인(명령은 root, 비밀번호는 프롬프트로 입력, 화면에 비밀값을 붙여 넣지 않음):
```bash
mysql -e 'SHOW SLAVE STATUS\G' | grep -E 'Slave_IO_Running|Slave_SQL_Running|Seconds_Behind_Master'   # db2
mongosh --quiet --eval 'rs.status().members.map(m => m.name + " " + m.stateStr)'   # db1 (인증을 켰다면 계정 필요)
redis-cli --user <계정> --askpass INFO replication      # db1: role:master, connected_slaves:1
ip -4 addr | grep <VIP>                                  # app1, app2 중 한 대에만 있어야 함
curl -k -sS -o /dev/null -w '%{http_code}\n' https://<VIP>/agentdesktop
```

기대 결과(설계서 T-07):
- Config DB Master/Slave 표시(H&C), `Slave_IO_Running`과 `Slave_SQL_Running`이 Yes.
- Mongo PRIMARY 1, SECONDARY 1, ARBITER 1.
- Redis Master 1, Sentinel 3대 모두 Up.
- Users Auth Running, RTP 2대 Running.
- VIP가 한 대에만 있고 `https://<VIP>/agentdesktop`이 응답.
- 로그인 확인: Service Provider, Agent Desktop.

붙여 줄 것: 각 VM `report.json`, `bp-status --json`, 컨트롤러 `join.log`와 `state/J*.json`, `hc-checklist.md`(비밀값 없음), 위 확인 명령 출력, H&C 화면 캡처, OI-06·OI-07·OI-05 판단(되었다/안 되었다). 체크리스트 문구가 Service Provider 화면 용어와 다르면 그 목록.

함께 볼 장애 주입(선택, 여력이 있을 때):
- T-08: 한 VM의 슬롯 IP나 범주 2 값을 다르게 넣고 배포 → J00이 V-23(종료 코드 6)으로 멈추고 어느 노드·어느 필드가 다른지 보고하는지.
- T-09: db2를 늦게 켠다 → J00이 기다렸다가 진행하고, 30분을 넘기면 종료 코드 6.
- T-10/T-19: 성공 뒤 `bp-firstboot --rerun F10,F15,...,F80`과 `bp-cluster-join --from J00`을 다시 실행해 changed 0건(redis.conf, sentinel.conf, J50은 예외, D-50).

## 6. T-12 vCenter 마법사 배포 (`ha6-lab` 중 1대 이상)

목적: vCenter "OVF 템플릿 배포" 마법사에 배포 옵션과 범주 1~5가 보이고, 입력한 값이 VM 안에서 정확히 읽히는지. OI-11(속성 길이 제한), OI-24(initramfs 드라이버), OI-31, OI-33(고른 옵션의 속성만 ovfEnv에 오는지)을 확인합니다.

사전 조건: vCenter, OVA(`bp-<BP버전>-ol<OS>-b<빌드>.ova`, 1장에서 `tools/export-ova`로 만든 것), 데이터스토어와 포트 그룹, 설치 PC에 `answer.yaml`.

절차:
1. vCenter에서 OVA 배포를 시작합니다. "구성" 단계에 슬롯별 배포 옵션(`ha6-lab-app1` 등 6개, 항목 설명에 역할과 규모)이 보이는지 봅니다. `db1`을 고릅니다.
2. 네트워크 `Management`를 포트 그룹에 매핑합니다.
3. "템플릿 사용자 지정"에 범주 1~5가 보이는지 봅니다. 범주 3(클러스터 구성원)이 `ha6-lab`에서 보이는지, 다른 토폴로지의 슬롯 칸이 안 보이는지(OI-31)를 적습니다. 값을 채웁니다. 일부러 `bp.prefix` 범위 밖(예: 40), 암호문구 12자 미만, 확인 값 불일치를 넣어 마법사 또는 V-24가 막는지도 봅니다.
4. 전원을 켜기 전에 데이터 디스크(100GB)를 추가하고 켭니다.
5. VM 안에서 읽힌 값을 확인합니다.
   ```bash
   vmtoolsd --cmd 'info-get guestinfo.ovfEnv' | grep -E 'oe:key="bp\.(option|hostname|ip|prefix|gateway|slot|site_name|bp_version)'
   lsinitrd /boot/initramfs-$(uname -r).img | grep -E 'pvscsi|vmxnet3|virtio'
   bp-status
   ```
   (`bp.site_passphrase*` 값은 붙이지 않습니다.)
6. 나머지 5대도 같은 방식으로 배포해 모든 VM의 사이트 지문이 같은지 봅니다(ha6-lab 6대 전체를 하면 T-07을 vCenter에서 반복하는 것이 됩니다).
7. 긴 응답 파일: `ha16-max` 또는 `custom`의 사이트 코드(`bp-deploy-client site-code --answer answer.yaml`)를 `bp.answer_b64` 칸에 붙여 넣어 봅니다. 길이 제한에 걸리면 어느 길이에서 걸렸는지 적습니다.

기대 결과:
- 배포 옵션 6개와 범주 1~5가 보임. 고른 옵션(`ha6-lab-db1`)의 CPU·메모리가 설명과 같음.
- ovfEnv에 입력값이 정확히 있고, 고른 옵션의 숨김 속성 `bp.option.ha6-lab.db1`만 있음(다른 옵션 표시는 없음, OI-33).
- first-boot가 F05를 통과하고 `done`. KVM에서 만든 이미지가 VMware에서 루트 디스크를 찾아 부팅됨(OI-24).

붙여 줄 것: 마법사 화면 캡처(옵션 목록, 사용자 지정 범주), ovfEnv 발췌(암호문구 제외), `lsinitrd` 출력, `bp-status --json`, `bp.answer_b64` 길이 한계(OI-11), OI-31·OI-33 판단.

## 7. T-16 ha6-lab에 RTP 1대 증설

목적: 운영 중인 ha6-lab에 RTP 1대를 `bp-cluster-join --add-node`로 더할 때 기존 서비스가 재시작되지 않고 새 RTP가 H&C에서 Running이 되는지.

사전 조건: 5장(T-07)이 끝난 ha6-lab(J90까지, `cluster-release.json` 있음). 같은 이미지. `answer-new.yaml` = `answer.yaml` + `bp-rtp3`(IP 하나 추가, `roles: [rtp]`, `bp_components: preset:rtp`).

절차:
1. **증설 전** 기존 서버(app1, app2, db1, db2, rtp1, rtp2)에서 BP 서비스 PID와 시작 시각, iptables 규칙, 연결 상태를 저장합니다.
   ```bash
   systemctl show configserver webportal webagentdesktop clientweb -p Id -p MainPID -p ActiveEnterTimestamp > /root/before-svc.txt
   ps -eo pid,lstart,args --sort=pid | grep -E 'servicepattern' | grep -v grep > /root/before-ps.txt
   iptables-save | grep -c . > /root/before-iptables-count.txt
   ss -tn state established | wc -l > /root/before-conn.txt
   ```
   (서비스 이름이 없는 서버에서는 오류가 나도 괜찮습니다. 오류 내용을 붙입니다. OI-04)
2. 설치 PC에서 `bin/bp-validate answer-new.yaml`. 새 VM(`bp-rtp3`)을 같은 이미지로 배포하고 first-boot `done`까지 기다립니다.
3. 컨트롤러에 `answer-new.yaml`을 복사하고 실행합니다(placement 파일은 5장의 `placement.yaml` 사용 가능).
   ```bash
   bp-cluster-join --add-node bp-rtp3 --answer /root/answer-new.yaml --check     # 먼저 변경 없이 확인
   bp-cluster-join --add-node bp-rtp3 --answer /root/answer-new.yaml
   ```
4. `hc-checklist.md`(새 서버만)대로 H&C에 등록하고 RTP가 Running이 되는지 봅니다.
5. 1번과 같은 명령을 기존 서버에서 다시 저장해(`after-*.txt`) 비교합니다. `diff before-svc.txt after-svc.txt`, `diff before-ps.txt after-ps.txt`.
6. 방화벽 갱신 확인: 기존 서버의 iptables 규칙에 `bp-rtp3` IP가 들어갔는지, 증설 중 열어 둔 SSH 세션과 통화(가능하면)가 끊기지 않았는지. 새 서버의 `iptables-restore --test` 기반 갱신이 성공했는지는 `join.log`에서 봅니다.
7. 새 RTP에서 재시작 표식 확인과 재실행:
   ```bash
   ls -l /var/lib/bp-deploy/markers/add-node-restarted      # 새 RTP에 있어야 함
   ```
   컨트롤러에서 같은 `--add-node bp-rtp3` 명령을 한 번 더 실행해 `sp_servers.sh restart`가 다시 실행되지 않는지 `join.log`로 봅니다.
8. 짝이 있는 역할(V-27) 확인(선택): `answer-new.yaml`에 `bp-db3`(`config-db` 역할)를 넣고 `--add-node bp-db3`를 실행하면 종료 코드 2와 V-27로 멈추고 아무것도 바뀌지 않아야 합니다.

기대 결과:
- 기존 서버의 서비스 PID와 시작 시각이 증설 전후 같음(재시작 없음).
- 기존 서버의 `/etc/hosts`와 iptables에 `bp-rtp3`가 추가됨. 기존 연결은 유지됨.
- 새 RTP가 H&C에서 Running. 새 RTP에서 `sp_servers.sh restart`는 한 번만 실행됨(표식 파일 있음).
- 같은 명령을 다시 실행해도 기존 서버에 changed가 없음(새 서버 쪽 changed도 없음).

붙여 줄 것: 증설 전후 `diff` 결과, 증설 명령 출력 전체(`--check` 포함), `join.log`의 add-node 구간, H&C 화면 캡처, `ls -l .../add-node-restarted`, 기존 서버의 `iptables-save` 중 `bp-rtp3` 줄.

## 8. T-17 두 클러스터 응답 파일 (실 VM)

목적: `examples/answer-2clusters.yaml`로 클러스터 두 개를 배포해 클러스터마다 비밀값이 다르고, 사이트 지문은 같고, cluster-join이 컨트롤러별로 따로 도는지 확인합니다(단위 테스트는 개발 환경에서 통과). 대규모 J00 병렬 대기도 여력이 있으면 확인합니다.

사전 조건: 랩에 VM 12대(ha6-lab 2벌) 또는 최소 구성. IP 대역 2개(`10.0.6.0/24`, `10.0.7.0/24` 등)와 VIP 2개, 서로 다른 `virtual_router_id`. 메모리가 부족하면 `hosts`를 줄인 `custom`(각 클러스터 2~3대)으로 대체하고 그 구성을 적습니다.

절차:
1. `bin/bp-validate answer-2clusters.yaml --passphrase-file site-passphrase.txt` ERROR 0건. 일부러 V-29(두 클러스터의 IP 중복), V-30(한 호스트를 두 클러스터에 넣음)을 만들어 각각 종료 코드 2가 되는지도 봅니다.
2. 각 클러스터에서 VM 한 대(컨트롤러)를 우선 배포하고 first-boot를 실행합니다(전체 12대를 배포해도 됩니다).
3. 두 VM의 사이트 지문이 같은지 확인합니다(`bp-status --json`의 `site_fingerprint`).
4. 클러스터별 비밀값이 다른지 확인합니다. **값은 붙이지 않고** 해시만 비교합니다.
   ```bash
   # c1 컨트롤러와 c2 컨트롤러에서 각각 (같은 항목의 해시가 서로 달라야 함)
   python3 -c "import hashlib,yaml; d=yaml.safe_load(open('/etc/bp-deploy/ansible-secrets.yml'))['bp_secrets']; print(hashlib.sha256(str(d['mariadb']['super_password']).encode()).hexdigest()[:12])"
   ```
   (키 이름이 다르면 `ansible-secrets.yml`의 구조를 보고 같은 방식으로 다른 항목 하나를 고릅니다. 값 자체는 화면에 출력하지 않습니다.)
5. 모든 VM이 `done`이 되면 c1 컨트롤러에서 `bp-cluster-join --cluster c1`, c2 컨트롤러에서 `bp-cluster-join --cluster c2`. 각각 J70에서 7로 멈추는지 봅니다.
6. 잘못된 컨트롤러 시험: c1 컨트롤러에서 `bp-cluster-join --cluster c2` → 종료 코드 3과 "inventory에 클러스터 'c2'가 없습니다" 안내.
7. 각 클러스터를 H&C에 등록하고 `bp-cluster-join --cluster c1 --confirm hc`, c2도 같게.
8. (선택, 대규모) 30대 규모 J00: 가능하면 VM 30대(작은 사양)에서 `bp-cluster-join`을 실행해 J00 병렬 접속(동시 10개, forks 10)과 전체 대기 시간이 30분 이하인지 `join.log`에서 봅니다. 불가능하면 "미실행"으로 적습니다.

기대 결과: 사이트 지문 같음, 클러스터별 비밀값 해시 다름, `--cluster` 이름이 맞는 컨트롤러에서만 성공(아니면 3), 클러스터마다 독립된 Config DB·Mongo·Redis, V-29·V-30 ERROR 동작, (선택) 30대 J00 대기 ≤ 30분.

붙여 줄 것: 두 컨트롤러의 `bp-status --json`(지문), 해시 12자 두 개, 3번 코드 출력, 각 클러스터 `join.log`, (선택) 30대 J00 소요 시간.

### 8-1. 명령행 도구 `bp-deploy-client` (실 vCenter, T-17 입력 항목)

1. `bp-deploy-client --ovftool-batch --answer answer.yaml --ova <OVA> --target 'vi://<계정>@<vcenter>/<Datacenter>/host/<Cluster>' --datastore <ds> --network <net> --shell sh --output deploy.sh`로 만들고, `deploy.sh`를 열어 `--prop:bp.*`, `--net:Management=`, `--deploymentOption=<토폴로지>-<슬롯>`이 서버마다 있고 **비밀번호·암호문구 값이 없는지** 확인합니다.
2. `sh deploy.sh` 실행: 서버마다 vCenter 비밀번호를 묻는지, 배포 옵션이 맞게 선택되는지, `--prop`이 거절되지 않는지. 배포 뒤 vCenter에서 속성 값이 입력대로인지.
3. 암호문구: 스크립트에 암호문구가 없고(D-74), seed ISO `site-passphrase`로 넣었을 때 VM 안에서 읽히는지. `--passphrase-env`를 주면 거절되는지.
4. 긴 사이트 코드: 사이트 코드 길이가 OVF 속성 길이 제한(OI-11)에 걸리는지, 걸리면 어느 길이인지.
5. Windows: 같은 명령을 `--shell cmd`, `--shell powershell`로 만들어 PC에서 실행. 30대 규모에서 `cmd`는 한 줄 8191자 제한에 걸리므로 `sh`/`powershell`을 써야 하는지 확인.
6. `--add-node`의 SSH 이미지 확인: `--image-release`를 주지 않고 `bp-cluster-join --add-node <이름>`을 실행했을 때 새 서버의 `/etc/bp-image-release`를 키 인증으로 읽는지(비밀번호 입력 요구 없음).
7. `bp-deploy record-release`: 업그레이드(또는 시험용으로 `--bp-version`)를 한 뒤 실행해 `cluster-release.json`의 `history`가 남고, J90과 `record-release`가 서로의 파일을 덮어쓰지 않고 갱신하는지.

붙여 줄 것: `deploy.sh`(비밀값 없음 확인 후), 실행 로그, vCenter 속성 캡처, `cluster-release.json`(전후).

## 9. T-20 Python 없는 Windows PC에서 exe로 KVM에 ha6-lab 배포

목적: Python이 없는 Windows PC에서 `bp-deploy-manager.exe`만으로 KVM 호스트에 ha6-lab을 이미지 업로드부터 H&C 체크리스트까지 배포합니다. 결과는 T-07과 같아야 합니다.

사전 조건: 빌드한 exe(`manager/packaging/BUILD.md`로 사람이 Windows에서 빌드), Python이 설치되지 않은 Windows 10/11 PC, KVM 호스트(SSH 계정, libvirt 풀, 브리지), qcow2 이미지, 사이트 암호문구.

절차:
1. exe 더블클릭. 콘솔에 주소가 나오고 브라우저가 열리는지. `%LOCALAPPDATA%\bp-deploy-manager\logs\manager.log` 생성 확인.
2. 1단계 새 프로젝트 → 2단계 KVM 추가, [연결 테스트], 지문을 `ssh-keygen -lf`(KVM 호스트에서 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`) 값과 비교한 뒤 신뢰.
3. 3단계 이미지 경로 → 4단계 `ha6-lab` → 5단계 슬롯 6개의 IP, 풀, 네트워크, 사양 → 6단계 → 7단계 암호문구(사이트 지문 적기) → 8단계 → 9단계 검토(오류 0건, AVX `예`).
4. [배포]. 10단계에서 이미지 업로드(수 GB 진행률), 디스크 생성, seed ISO 업로드, 전원 켬, first-boot 단계 진행을 봅니다.
5. 11단계 [클러스터 구성 시작] → J70에서 `사람의 확인 필요` 표시.
6. H&C 체크리스트: 12단계에는 아직 표시가 없으므로 컨트롤러의 `/var/lib/bp-deploy/hc-checklist.md`를 엽니다(이 한 번의 파일 읽기는 "손으로 친 명령 0개" 기준의 예외로 기록).
7. Service Provider 등록 후 12단계 [등록 완료] → J80, J90 성공.
8. 12단계 [seed ISO 분리·삭제]: 목록 확인 후 [삭제 확인]. 5장과 같은 확인 명령 실행.
9. `deploy-ledger.json`에 VM 6개, 디스크, seed ISO, 업로드한 이미지가 기록되는지 봅니다.

기대 결과: 5장(T-07)과 같은 결과. 사람이 터미널에서 친 명령이 없음(위 6번 예외 제외). first-boot와 join 로그가 화면에 실시간으로 나옴. 비밀값이 로그와 `.bpproj`에 없음(12장).

붙여 줄 것: `manager.log`(끝 200줄), 10~12단계 화면 캡처, `deploy-ledger.json`(비밀값 없음), 컨트롤러 `join.log`, 5장의 확인 명령 출력. KVM 쪽 확인 항목(4장 "배포 관리자 KVM")에서 어긋난 것: `virt-install --print-xml`/`virsh define` 동작, AVX 노출, 파일 권한, 업로드 중단 시 `.part` 잔재, SSH 끊김.

## 10. T-21 exe로 vCenter와 ESXi 단독 배포

목적: exe가 vCenter와 ESXi 단독 각각에 OVA를 배포해 배포 옵션·OVF 속성·사양·데이터 디스크가 화면 값대로 VM에 전달되는지(T-12 기준). OI-23(ESXi guestinfo), OI-33(`bp.option.*`), OI-11을 확인합니다.

사전 조건: vCenter와 ESXi 단독 호스트 각각(API 쓰기 허용 라이선스, OI-14), OVA, 데이터스토어·포트 그룹, exe가 도는 PC.

절차(vCenter):
1. 2단계에서 vCenter를 추가·[연결 테스트]·지문 신뢰. 3단계 `.ova`, 4단계 `ha6-lab`(또는 `single`), 5단계 슬롯별 사양을 기본값에서 일부러 바꿉니다(예: db1 vCPU 6, 메모리 20GB, 데이터 디스크 150GB). 8단계 "VMware 입력 전달 방식"은 `OVF 속성 (vCenter)`.
2. [배포] 후 vCenter 클라이언트에서 VM의 배포 옵션이 `<토폴로지>-<슬롯>`(예: `ha6-lab-db1`)인지, vApp 옵션 속성이 입력대로인지, CPU·메모리·데이터 디스크가 5단계 값과 같은지 봅니다.
3. VM 안에서 `vmtoolsd --cmd 'info-get guestinfo.ovfEnv'`로 값을 확인하고(암호문구 제외), `bp.option.*` 표식이 고른 옵션에만 있는지(OI-33) 봅니다. `bp-status`로 first-boot `done`.
4. 8단계에서 DRS anti-affinity를 켠 배포: 짝 VM(db1, db2)에 규칙 `bp-<사이트>-<그룹>`이 생기는지, 12단계 정리·전체 정리 때 규칙이 지워지는지 봅니다.
5. `ha16-max` 또는 `custom`: `bp.answer_b64`가 길이 제한에 걸리는지 봅니다. 걸리면 `seed ISO` 방식으로 바꿔 재시도.

절차(ESXi 단독):
6. 2단계에서 종류 `ESXi`로 추가. 8단계 방식을 `seed ISO`로 하고 `single`(`aio`)을 배포 → VM의 CD-ROM에 seed ISO가 연결되고(데이터스토어에 `/folder` 업로드가 됨), VM 안의 `bp-firstboot`가 seed에서 입력을 읽어 `done`이 되는지.
7. 같은 호스트에 방식을 `guestinfo`로 바꿔 다시 배포 → `vmtoolsd --cmd 'info-get guestinfo.bp.node_name'` 등 값이 읽히고 first-boot가 `done`이 되는지(OI-23).
8. NFC 업로드의 `sslThumbprint` 고정이 통과하는지(지문이 맞으면 성공, 일부러 틀리면 거절되는지).

기대 결과: 배포 옵션·속성·사양·디스크가 화면 값과 같음. ESXi 단독은 seed ISO, guestinfo 두 방식 모두 first-boot가 입력을 읽음(하나만 되면 어느 것인지 기록). DRS 규칙이 만들어지고 정리 때 삭제됨.

붙여 줄 것: vCenter/ESXi VM 설정 캡처(배포 옵션, 속성, CPU/메모리/디스크), `guestinfo` 읽기 출력(암호문구 제외), `manager.log` 관련 구간, 각 방식의 `bp-status --json`, OI-23·OI-33·OI-11 판단.

## 11. T-22 보안: 다른 PC 접속, 토큰, 비밀값 검색

목적: 로컬 웹이 다른 PC에서 열리지 않고, 토큰 없이는 API를 쓸 수 없고, 로그와 `.bpproj`에 비밀값이 없는지.

절차:
1. exe 실행 후 콘솔의 포트를 적습니다(`<포트>`). 같은 PC에서:
   ```
   curl -i http://127.0.0.1:<포트>/api/app
   curl -i -H "Host: evil.example" -H "X-BP-Token: x" http://127.0.0.1:<포트>/api/app
   ```
   (Windows 10/11 기본 `curl.exe`) 기대: 첫 번째 401, 두 번째 401 또는 403.
2. 토큰이 없는 주소(`http://127.0.0.1:<포트>/`)를 새 브라우저 탭에서 열면 "exe가 연 주소로 다시 접속하세요"만 보이는지.
3. **다른 PC**에서 `http://<설치 PC IP>:<포트>/`와 `curl http://<설치 PC IP>:<포트>/api/app`이 연결 거부 또는 시간 초과인지(`127.0.0.1`에만 열려 있음).
4. 5단계 값, 하이퍼바이저 비밀번호, 사이트 암호문구를 넣어 배포(또는 9단계까지 진행)한 뒤, 사용한 비밀번호·암호문구의 일부를 검색합니다(**검색어를 결과에 붙이지 않습니다**).
   ```
   findstr /s /i /c:"<암호문구 일부>" "%LOCALAPPDATA%\bp-deploy-manager\logs\*" "<프로젝트 폴더>\*"
   ```
   VM에서는 `grep -rF '<암호문구 일부>' /var/log/bp-deploy /var/lib/bp-deploy/report.json /var/lib/bp-deploy/state`.
5. `.bpproj`를 메모장으로 열어 비밀번호·암호문구 항목이 없는지 봅니다. 프로젝트를 닫았다 다시 열면 비밀번호와 암호문구를 다시 입력해야 하는지.
6. Python이 없는 다른 Windows PC에서 같은 exe로 1~3이 되는지. 백신, SmartScreen 경고 여부를 적습니다(코드 서명, OI-14).

기대 결과: 토큰 없는 요청 401, 잘못된 Host 403 또는 401, 다른 PC 접속 불가, 로그·`.bpproj`·VM 로그·`report.json`에서 비밀값 0건.

붙여 줄 것: curl 출력, 다른 PC 접속 시도 결과, 검색 결과 건수(0건이어야 함, 찾은 줄은 붙이되 비밀값은 `***`로 가림), 백신·SmartScreen 경고 여부.

## 12. T-23 배포 실패 → "이번 배포 전체 정리", 같은 이름 VM 보호

목적: 배포 도중 실패했을 때 [이번 배포 전체 정리]가 이번에 만든 자원만 지우고, 같은 이름의 기존 VM은 남기는지. KVM과 vCenter 각각, 그리고 명령행 `bp-deploy-client cleanup`으로 확인합니다.

사전 조건: 5장과 같은 ha6-lab 배포 준비. 미리 **같은 이름의 VM 1대**를 하이퍼바이저에 직접 만들어 둡니다(예: `bp-rtp2`라는 이름의 빈 VM, 이 VM은 배포 계획의 슬롯 이름과 같아야 함). 이 VM의 UUID(KVM `virsh domuuid bp-rtp2`) 또는 moref를 적어 둡니다.

절차(KVM):
1. 배포를 시작하되 4번째 슬롯이 실패하도록 합니다. 방법 예: 5단계에서 4번째 슬롯의 네트워크 이름을 없는 이름으로 바꾸기, 또는 배포 중 4번째 VM이 만들어지는 시점에 호스트의 해당 디스크 경로 권한을 막기. (어떤 방법을 썼는지 적습니다.)
2. 10단계에서 VM 3개는 성공하고 4번째가 `실패`로 표시되는지 봅니다. 프로젝트 폴더의 `deploy-ledger.json`을 열어 만든 VM·디스크·seed ISO·이미지가 `created`로, 실패한 것이 `creating` 또는 `created`로 기록됐는지 확인합니다(직접 고치지 않음).
3. [이번 배포 전체 정리]를 누릅니다. **지울 목록**에 같은 이름의 기존 VM이 없는지 확인한 뒤 [삭제 확인].
4. 확인: `virsh list --all`에 만든 VM이 모두 사라지고 기존 VM(`bp-rtp2`)이 같은 UUID로 남아 있는지, 풀 디렉터리에 이번에 만든 디스크, seed ISO, 업로드한 이미지(이전에 있던 이미지는 제외)가 지워졌는지, `deploy-ledger.json`의 `state`가 `deleted`인지.
5. 명령행 경로: 다시 배포해 4번째에서 실패시키고, 이번에는 미리보기부터 합니다.
   ```bash
   bp-deploy-client cleanup --ledger <프로젝트 폴더>/deploy-ledger.json                       # 미리보기: 아무것도 지우지 않음
   bp-deploy-client cleanup --ledger <프로젝트 폴더>/deploy-ledger.json --hypervisors hypervisors.yaml --confirm-delete <잘못된 ID>   # 거절(코드 3)
   bp-deploy-client cleanup --ledger <프로젝트 폴더>/deploy-ledger.json --hypervisors hypervisors.yaml --confirm-delete <deploy_id>
   ```
   (`hypervisors.yaml` 예: `kvm-01: {type: kvm, ssh: root@<KVM 호스트>}`, SSH는 키 로그인.) 같은 이름의 기존 VM이 살아남는지 다시 확인.
6. cluster-join이 시작된 뒤 차단: 별도 배포를 cluster-join까지 진행시킨 뒤 [이번 배포 전체 정리]를 누르면 거절되는지(HTTP 409, 화면 오류)와 `bp-deploy-client cleanup`이 "클러스터 구성이 이미 시작되어 전체 정리를 할 수 없습니다"(종료 코드 4)로 거절하는지.
7. seed ISO 정리 모드(KVM): 정상 배포가 끝난 뒤 12단계 [seed ISO 분리·삭제]로 VM에서 ISO가 분리되고(`virsh domblklist`에서 cdrom이 비어 있음, CD-ROM 대상이 `sda`라는 가정이 맞는지) 파일이 삭제되는지. VM은 그대로 있어야 합니다.
8. [이 VM만 다시 만들기](한 슬롯): 같은 IP로 VM을 다시 만든 뒤 컨트롤러 J00이 SSH 호스트 키 때문에 실패하는지 확인하고 `ssh-keygen -R <IP>`로 해결되는지(OI-44).

절차(vCenter): 위 1~4를 vCenter에서 반복합니다. 같은 이름 VM은 다른 폴더에 둡니다. 삭제 후 vCenter에서 이번에 만든 VM이 사라지고 기존 VM이 남는지, DRS 규칙이 있었다면 지워지는지. seed ISO 모드는 "CD-ROM 분리 후 데이터스토어 파일 삭제" 순서로 되는지.

기대 결과: 만든 자원만 삭제, 이름이 같은 기존 VM은 남음, 삭제 전에 목록을 보여 주고 확인을 요구함, cluster-join 시작 후 전체 정리 거절.

붙여 줄 것: 정리 전후 `virsh list --all`(또는 vCenter 캡처), `deploy-ledger.json` 전후, 삭제 목록 화면 캡처, 명령행 미리보기·실행 출력, 4번째 슬롯을 실패시킨 방법.

## 13. T-24 다른 BP 버전 이미지로 증설, 같은 호스트 배치 경고

목적: (1) 다른 BP 버전 이미지로 `--add-node`하면 V-32로 멈추고 아무것도 바뀌지 않는지, (2) db1·db2가 같은 물리 호스트에 있으면 V-31 경고가 뜨는지.

사전 조건: 7장(T-16)이 끝난 ha6-lab. BP 버전이 다른 이미지(가능하면 정말 다른 버전, 어려우면 `/etc/bp-image-release`의 `bp_version`만 바꾼 시험용 파일, 이때는 그렇게 했다고 적습니다). 빌드 번호만 다른 이미지(OS 패치 시험).

절차:
1. 증설 전 상태 저장(T-16 1번과 같은 명령).
2. 다른 버전 이미지로 새 VM(`bp-rtp4`)을 배포하거나, 시험용 릴리스 파일을 만들어 지정합니다.
   ```bash
   bp-deploy release-check --image-release-file /root/other-image-release
   bp-cluster-join --add-node bp-rtp4 --answer /root/answer-new2.yaml --image-release /root/other-image-release
   ```
   배포 관리자에서는 "증설" 화면에서 다른 버전 이미지 경로를 넣고 [검사] → V-32 오류가 보이고 [증설 시작]이 거절되는지.
3. 기대: `ERROR V-32 ...` 출력과 종료 코드 2. 기존 서버의 `/etc/hosts`, iptables, 서비스 PID가 전과 같고 H&C 체크리스트가 새로 생성되지 않음(`report.json`의 `phase`가 `add-node`, `exit_code` 2).
4. 빌드 번호만 다른 이미지: V-32 WARN만 나오고 증설이 진행되는지.
5. V-31: db1과 db2를 같은 물리 호스트로 적은 `placement.yaml`(`bp-db1: kvm-01`, `bp-db2: kvm-01`)을 만들어
   ```bash
   bin/bp-validate answer.yaml --placement placement.yaml
   bp-cluster-join --add-node bp-rtp3 --answer /root/answer-new.yaml --placement /root/placement.yaml --check
   ```
   `WARN V-31`이 나오되 진행을 막지 않는지. 배포 관리자에서는 5단계에서 db1과 db2를 같은 KVM 호스트(또는 같은 ESXi 호스트)로 지정하면 9단계 검토와 10단계 위쪽에 `배치 경고`가 보이는지. vCenter에서 클러스터만 지정한 경우 검사가 불가능하다는 안내가 나오는지.

기대 결과: V-32로 멈추고 아무것도 바뀌지 않음(종료 코드 2), V-31은 경고만 표시.

붙여 줄 것: 위 명령 출력 전체, 증설 전후 비교(`diff`), 배포 관리자 [검사] 화면 캡처.

## 14. T-25 배포 관리자 이미지 제작 메뉴

목적: exe로 KVM 빌드 서버에서 골든 이미지를 만들고(B00~B90), 출고 검사를 통과한 뒤 같은 이미지로 single을 배포해 성공하는지.

사전 조건: KVM 빌드 서버(0장 준비물, 여유 디스크 100GB 이상), 재료(OL 9.6 이상 ISO, BP RPM 3종, 필요하면 선택 패키지), 컬렉션 번들(0-1장), 2단계에서 신뢰한 KVM 호스트가 있는 exe.

절차:
1. "이미지 제작" 메뉴 1. 빌드 서버: [사전 점검]에서 KVM 사용 가능, 도구(`virt-install`, `virt-sysprep`, `qemu-img`, `xorriso`), 디스크 여유가 통과로 나오는지.
2. 2. 재료: PC 파일 경로를 적고 [빌드 서버로 올리기]. SHA-256 확인과, 같은 파일을 다시 올릴 때 건너뛰는지.
3. 3. 빌드 설정 → 4. 점검 [bp-image-build --check]에서 ERROR 0건이어야 [제작]이 켜지는지(일부러 RPM 하나를 빼서 ERROR가 나고 [제작]이 꺼지는지도 확인).
4. 5. 제작 진행: [제작]. B10~B90 단계 표가 진행되고 로그가 실시간으로 나오는지. **Packer 템플릿과 래퍼**가 빌드 서버의 RPM 경로를 올바르게 찾는지(RPM 경로 문제가 있으면 실패 로그와 경로를 적습니다).
5. B20 뒤 재부팅(종료 코드 7)이 필요하면 [이어서 하기]로 계속되는지.
6. **exe 재시작 시험**: 제작 도중(B40 등) exe 창을 닫고 다시 실행해 같은 프로젝트의 "이미지 제작"을 열면 진행 상태가 이어서 보이고 빌드 서버의 빌드가 계속되는지(`systemd-run`으로 실행됨). 빌드 서버에서 `systemctl list-units 'run-*' --all` 등으로 유닛이 살아 있는지.
7. 6. 출고 검사: [출고 검사 실행]이 봉인 상태, 서비스 상태, 체크섬을 `virt-cat`/`virt-ls`로 읽어 판정하는지. 빌드 서버에서 직접 `virt-ls -a <build.qcow2> /etc/ssh | grep ssh_host`(없어야 함)와 `virt-cat -a <build.qcow2> /etc/machine-id`(빈 파일)로 확인해 화면 결과와 일치하는지.
8. 7. 결과물: qcow2, OVA, `.sha256` 목록과 [PC로 내려받기], [이미지 보관소에 등록]. 내려받은 파일의 `sha256sum`(Windows는 `certutil -hashfile <파일> SHA256`)이 목록과 같은지.
9. [이 이미지로 배포 시작]으로 3단계로 가서 `single / aio`를 배포하고 first-boot와 join-local이 끝나는지(T-06 기준). 이어서 T-13(이미지 두 번 띄워 machine-id 비교)도 사람이 합니다(2장).

기대 결과: 사전 점검과 `--check` 통과, 제작 B10~B90 완료, exe를 껐다 켜도 진행 상태 유지, 출고 검사 통과, 같은 이미지로 single 배포 성공. 결과물 이름이 `bp-<BP버전>-ol<OS>-b<빌드>.{qcow2,ova}` 규칙을 따르고 `.sha256`이 있음.

붙여 줄 것: [사전 점검]과 [점검] 화면 캡처(또는 JSON), 빌드 서버 Packer/빌드 로그 끝 100줄, B 단계 표 화면, exe 재시작 전후 화면, [출고 검사] 결과와 `virt-ls`/`virt-cat` 출력, 결과물 목록과 체크섬, single 배포의 `bp-status --json`.

## 15. 3단계에서 모의로만 확인한 항목 (랩에서 볼 것)

### 배포 관리자 VMware
- `ImportVApp` + HttpNfcLease 업로드(`sslThumbprint` 고정), 배포 옵션과 OVF 속성 전달, `ovf:configuration` 표시(OI-31, OI-33).
- ESXi 단독: `/folder` PUT으로 seed ISO 업로드, CD-ROM 연결, VM extraConfig `guestinfo.bp.*`(OI-23).
- DRS anti-affinity 규칙 생성·삭제(규칙 이름 `bp-<사이트>-<그룹>`).
- vCPU·메모리 변경, 데이터 디스크 추가(씬/씩), 전원 켜기, 정리 모드 `seed_iso`의 CD-ROM 분리 후 파일 삭제.

### 배포 관리자 KVM·정리
- 정리 모드 `seed_iso`의 `virsh change-media --eject`(CD-ROM 대상 `sda` 가정), 풀 밖 파일 삭제 거부, ledger `ref`(UUID) 기반 삭제.
- 같은 이름 VM 보호(T-23)와 cluster-join 시작 뒤 전체 정리 거절.

### 증설·릴리스
- `--add-node`의 `add-node.yml`: 기존 노드 `/etc/hosts`·iptables 갱신(서비스 재시작 없음), `iptables-restore --test`와 reload로 기존 연결 유지, 새 RTP의 `sp_servers.sh restart`가 표식(`/var/lib/bp-deploy/markers/add-node-restarted`)으로 한 번만 실행됨(T-16, T-24).
- J00 병렬 접속(동시 10개): 30대에서 전체 대기 ≤ 30분.
- `bp-deploy record-release`와 J90이 `cluster-release.json`을 서로 덮어쓰지 않고 `history`를 남김.

### 이미지 제작 메뉴
- Packer 템플릿과 래퍼의 RPM 경로, exe 재시작 후 빌드 진행 재연결, `virt-cat`/`virt-ls` 출고 검사(T-25).

### Windows exe
- `pyinstaller manager/packaging/manager.spec`로 빌드, Python 없는 PC에서 실행, 다른 PC 접속 거부(T-22). 빌드 절차는 `manager/packaging/BUILD.md`.

## 16. 3단계 qa 수정 후 추가 확인

1. `bp-cluster-join --add-node <새 이름> --answer <늘어난 응답 파일> --check`: 임시 inventory로 돌고 `/etc/bp-deploy`의 파일이 바뀌지 않는지.
2. 증설이 도중에 실패한 뒤 같은 명령을 다시 실행: `/etc/bp-deploy/add-node-pending.json` 덕분에 다시 진행되고, 성공하면 그 파일이 지워지는지.
3. 기존 서버 이름을 `--add-node`에 주면 V-27로 멈추고 서비스가 재시작되지 않는지(J90이 남긴 `/var/lib/bp-deploy/markers/cluster-joined` 확인).
4. 새 VM끼리는 지문이 같고 컨트롤러와는 달라도 add-node J00을 통과하는지(D-72).
5. VMware 증설(rtp3): 배포 옵션 `ha6-lab-rtp1`이 골라지고 VM 안에서 `bp.answer_b64`, `bp.node_name`이 읽히는지. ledger에 `instance_uuid`가 채워지는지.
6. DRS anti-affinity를 켠 상태에서 db2를 다시 만들면 `bp-<site>-config-db` 규칙에 다시 들어가는지.
7. 새 VM에 `/var/lib/bp-deploy/markers/cluster-joined`가 생기고, 같은 이름으로 `--add-node`를 다시 실행하면 "이미 끝남"(0) 또는 V-27로 멈추는지.
8. `bp-cluster-join --abandon-add-node <이름>`: (가) 꺼진 VM(표식 없음으로 봄)이면 컨트롤러의 answer.yaml·inventory·`add-node-pending.json`에서 빠지는지, (나) 표식이 있는 VM이면 V-27(2)로 거절되는지. 배포 관리자 [증설 포기] 뒤 VM이 "실패한 VM만 다시 만들기" 확인 절차로만 지워지는지.
9. 배포 관리자: 증설로 들어간 VM에 대해 이어서 하기·재시도·슬롯 정리가 409 `already_joined`, 새 VM을 끈 상태에서 슬롯 정리가 409 `join_state_unknown`인지. 마법사 경로 클러스터에서 증설 check가 통과하는지(컨트롤러 answer.yaml 사용, D-78).
