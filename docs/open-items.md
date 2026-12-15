# 미확정 항목 (확인 필요 목록)

기준: `docs/design.md` "미확정 항목과 출처". 코드와 catalog의 `# TODO(BP 확인)` 주석은 이 목록의 항목을 가리킵니다.
확인되면 `[x]`로 바꾸고 결과와 출처(문서 URL, 담당자 답변 날짜)를 한 줄 덧붙입니다.

## BP에 확인해야 할 것

- [ ] OI-01 골든 이미지(OVA/qcow2) 배포 방식이 라이선스·지원 정책상 허용되는지. 배포 가이드에는 "Ansible 스크립트로 자동화 가능(지원팀 문의)"만 있음.
- [ ] OI-02 MongoDB 버전: 설치 페이지 7.0 vs 서드파티 페이지 4.4(Power Dialer는 4.4 필수라고 기재). v1은 7.0.
- [ ] OI-03 `Hosts & Components` 등록을 자동화할 API 유무. 없으면 v1처럼 체크리스트로 수동 등록.
- [ ] OI-04 Users Auth RPM 이름과 입수처, BP 서비스의 정확한 systemd 이름 목록(`configserver`, `webportal`, `webagentdesktop`, `clientweb`, `agentserver`, `scheduler`, `users-auth`, `elastic_sync`, `listapi` 외). → `catalog/roles.yaml` `bp_autostart_controlled`
- [ ] OI-05 `dbCreate.sh`가 대화 없이 실행되는지, 다시 실행하면 어떻게 되는지. (F80)
- [ ] OI-06 호스트 등록(H&C)을 DB 복제 뒤에 해도 되는지 (가이드 설치 순서는 등록이 먼저). 랩 T-07로 확인.
- [ ] OI-07 새 설치에서 Reporting DB 복제를 덤프 없이 현재 위치부터 걸어도 되는지 (J15).
- [ ] OI-08 개발기 1대에서 MongoDB를 단일 멤버 replica set으로 돌려도 되는지, Elastic Sync가 replica set을 요구하는지. (설계서 개정판은 single을 rs0 단일 멤버로 정함)
- [ ] OI-09 16대 구성(솔루션 확장)에서 Redis·Sentinel 권장 배치. → `catalog/topologies.yaml` `ha16-max` (임시: Redis master H15, replica H16, Sentinel H14~H16)

## 환경에서 확인해야 할 것

- [ ] OI-10 `python3-pyyaml`, `python3-jinja2`, `python3-cryptography`가 OL9 저장소에 있는지. ansible-core, python3-PyMySQL, python3-pymongo도 같이 확인하고, 묶어 넣을 컬렉션(community.mysql, community.mongodb) 버전이 OL9의 ansible-core 버전을 지원하는지.
- [ ] OI-11 vCenter 버전에서 `ovf:configuration`으로 배포 옵션별 속성 표시가 되는지, OVF 속성 문자열 길이 제한.
- [ ] OI-12 RHCK 전환·SELinux 비활성 명령, `dnf versionlock` 사용이 고객 보안 정책과 맞는지.
- [ ] OI-13 cluster-join용 SSH 키(`from=` 제한, root 접속)가 고객 보안 정책에 맞는지.
- [ ] OI-14 배포 관리자: 고객 KVM 호스트에 SSH 계정(libvirt 그룹 또는 sudo)을 받을 수 있는지, 대상 ESXi가 API 쓰기를 허용하는 라이선스인지, 사내 코드 서명 인증서가 있는지, 백신이 PyInstaller exe를 막지 않는지.

## 0단계에서 추가된 [추정] 값 (catalog·계약)

설계서에 값이 없어 리드가 임시로 정한 것입니다. 랩 또는 BP 확인 후 catalog 값만 바꾸면 됩니다.

- [ ] OI-15 `ha10-min`의 `config_servers` 순서(첫 cfgserver 호스트 = h4).
- [ ] OI-16 `ha16-max`의 Mongo `rs.initiate` 대상(h16)과 web 역할 위치(h11, h12).
- [ ] OI-17 `elastic` 슬롯 디스크 200GB를 데이터 디스크로 볼지 전체로 볼지.
- [ ] OI-18 `vrrp` priority 150/100/50, `mongo_priority` member 1·arbiter 0, `mariadb_server_id` 순번을 1부터 셀지.
- [ ] OI-19 `keepalived.auth_pass` 길이(VRRP PASS 인증 8자 제한).

## 설계서 개정판(bp-deploy-claude-kit)에서 [추정]·확인 필요로 표시된 것

- [ ] OI-20 RTP 포트 범위: Firewalls 40000-65535 vs Port Usage 40000-60000. → `catalog/roles.yaml` `rtp_port_range` (기본 넓은 쪽)
- [ ] OI-21 remi Redis 모듈 스트림 이름(`@redis:remi-7.2`)과 설치 후 7.2 이상 여부. 빌드 때 `dnf module list`로 확인 (B40)
- [ ] OI-22 Scrypt(n=2^17) 계산 시간이 이미지 사양에서 1초 안팎인지 측정 (F05, 배포 관리자)
- [ ] OI-23 ESXi 단독 호스트에서 `guestinfo.bp.*` extraConfig로 값이 VM 안에 전달되는지 (T-21)
- [ ] OI-24 KVM에서 만든 이미지를 VMware에서 띄울 때 initramfs에 `vmw_pvscsi`·`vmxnet3`가 들어 있는지 (`lsinitrd`, T-12)
- [ ] OI-25 `aio-full` 개발기 사양과 InfluxDB 8088 비활성 확인 (T-15)

## 1단계에서 추가된 확인 항목

- [ ] OI-26 BP systemd 유닛 이름과 Users Auth RPM 이름. B70은 BP RPM 파일 목록의 유닛과 catalog `bp_autostart_controlled`를 disable (`bp_image_services_extra`로 추가 가능)
- [ ] OI-27 VRRP `virtual_router_id` 기본값 51 (`catalog/roles.yaml` `roles.vrrp.default_virtual_router_id`), 고객망에서 겹치지 않는지
- [ ] OI-28 설계서 OVF 속성 표에 `bp.site_name`(D-30)과 숨김 속성 `bp.option.<topology>.<slot>`(D-31)을 추가할지 설계서 담당자 확인. 지금은 구현에만 있음
- [ ] OI-29 노드 이름 속성 `bp.node_name`(OVF 속성 표) vs `bp.hostname`(템플릿 사용자 지정 표) 통일 (D-25)
- [ ] OI-30 서드파티 저장소 baseurl·패키지 이름, 봉인 때 되돌릴 BP 설정 파일 목록 (`bp_image_thirdparty`, `bp_image_seal` defaults, [추정])
- [ ] OI-31 `Property`의 `ovf:configuration`(공백 구분)을 vCenter가 지키는지, `ValueMap`(시간대), `MinLen`, `uint8` 범위 표시 (T-12)
- [x] OI-32 `systemd/bp-firstboot.service`가 아직 없음 — 2단계 firstboot에서 만들어야 B50이 통과 (2단계 input에서 해결)
- [ ] OI-33 vCenter가 고른 배포 옵션(configuration)의 속성만 ovfEnv에 넣는지, 숨김 속성 `bp.option.<topology>.<slot>`으로 슬롯을 알 수 있는지 (D-31, T-12)
- [ ] OI-34 single `--local`에 J20(Mongo 단일 멤버 rs.initiate)을 넣은 것(D-42)과 seed ISO `site-passphrase` 파일(D-43)을 설계서에 반영할지 — 사람 확인
- [ ] OI-35 deploy_ssh 키 `from=` 제한 정책(D-44): 현장 보안 정책상 필요하면 설치 PC 대역을 응답 파일로 받는 필드가 필요
- [ ] OI-36 cfgserver.cfg, Configuration.cfg, users-auth.cfg, webservers.cfg의 실제 키 이름·줄 형식(`bp_config_keys`, `bp_users_auth_keys`, `bp_config_webservers` [추정])
- [ ] OI-37 MariaDB 계정 권한(`bp_mariadb_users`), server.cnf 기타 옵션, `dbCreate.sh` 인자·stdin·실행 시간(OI-05와 연결)
- [ ] OI-38 Redis ACL 규칙과 masteruser·auth-user·sentinel-user 계정 선택, `SENTINEL CONFIG GET/SET`이 대상 Redis 버전에 있는지
- [ ] OI-39 nginx upstream 이름·포트 대응, users-auth 경로, Users Auth 키 디렉터리·파일 이름(기본 `/usr/lib/servicepattern/conf` [추정])
- [ ] OI-40 `sp_servers.sh` 실제 경로, J10 `data_availability` UPDATE SQL 원문, H&C 컴포넌트 표시 이름(`Config Server`, `Portal Web Server`)
- [ ] OI-41 `bp-deploy purge-secrets`(3단계)가 `/var/lib/bp-deploy/generated/`도 지우게 할 것(D-49)
- [ ] OI-42 Mongo 계정: 계약에는 `mongo.password` 하나뿐이라 bpadmin(root)·super(clusterMonitor)·앱 계정이 같은 비밀번호 — 계정별 비밀번호가 필요한지
- [ ] OI-43 InfluxDB를 켤 때 backup 포트 8088을 끄는 설정 키(F70 주변, 미구현)
- [ ] OI-44 "실패한 VM만 다시 만들기"로 같은 IP에 VM을 다시 만들면 컨트롤러 known_hosts 때문에 J00이 실패 — 3단계 정리 기능에서 해당 항목 삭제 절차 필요
- [x] OI-45 (해결: `bp_add_nodes` 실행 변수, inventory.md 5-1) add-node.yml(3단계)에 증설 대상 노드 목록 변수(`bp_add_nodes` 등)가 계약에 없음
- [ ] OI-46 도구 자체 경로·이름(`/var/lib/bp-deploy/markers`, `/var/lib/bp-deploy/generated`, `virt-install --os-variant generic`)을 설계서에 적을지
- [x] OI-47 (해결: 정리 모드 `seed_iso`, D-70. VMware vApp·guestinfo 암호문구 자동 삭제는 미구현 → OI-55) 배포 관리자가 KVM seed ISO(암호문구 평문 `site-passphrase` 포함, D-43)를 cluster-join(J90) 뒤 자동으로 분리·삭제하지 않음 — 3단계 정리 기능에서 구현. 그전까지 T-06 절차의 수동 분리·삭제
- [x] OI-48 (해결: D-72) 증설로 응답 파일에 호스트가 늘면 사이트 지문이 바뀌어 새 VM과 기존 노드의 지문이 다름(V-23). 컨트롤러는 암호문구 없이 다시 계산할 수 없음 — 새 노드끼리만 비교할지 결정 필요(D-58)
- [ ] OI-49 add-node 중 기존 노드 하나가 SSH 불가면 종료 4로 멈춤 — V-23처럼 `[E6]`로 묶을지
- [ ] OI-50 `web`, `vrrp`, `users-auth`를 증설할 수 있는지 BP 확인(D-62)
- [ ] OI-51 ovftool이 명령마다 vCenter 비밀번호를 물음(30대 = 30번). 자격 증명 재사용 방법 확인. cmd.exe 명령 길이 8191자 제한 때문에 30대 v2는 sh·PowerShell 권장
- [ ] OI-52 Packer 템플릿이 BP RPM을 VM으로 복사하지 않는데 `build.yaml`의 RPM 경로는 VM 안에서 유효해야 함 — 템플릿 보완 필요(image 담당)
- [ ] OI-53 BP RPM 파일 이름 규칙(`imagebuild.py` `RPM_HINTS`, `version_from_rpm`, TODO(BP 확인))
- [ ] OI-54 출고 검사 서비스 목록에 `configserver`, `webportal` 같은 BP 서비스가 catalog에 없어 빠짐
- [ ] OI-55 VMware vApp 속성·`guestinfo.bp.site_passphrase`의 암호문구를 cluster-join 뒤 자동으로 지우지 않음(D-70)
- [ ] OI-56 `bp-cluster-join --add-node`가 H&C 대기로 7을 내는지(manager는 7을 성공으로 봄) 랩 확인
- [ ] OI-57 ESXi 단독 무료 라이선스에서 API 쓰기 허용 여부(T-21)
- [ ] OI-58 정리·내려받기 job `kind`가 `image_upload`로 겹침 — 계약 이름 정리 검토
- [ ] OI-59 `bp-deploy purge-secrets`, `install-cert` 미구현(종료 3). 설계서 "현장 실행 순서" 6이 purge-secrets를 전제함(OI-41과 함께)
- [ ] OI-60 `bp-deploy-client new`, `import install-sheet.csv` 미구현. 배포 관리자 12단계 화면의 체크리스트 표시 미구현이라 T-20 "손으로 친 명령 0개" 예외 1건
- [ ] OI-61 (add-node 새 노드는 D-79로 해결, 남은 것: 이 변경 전 클러스터) add-node로 들어온 노드와 이 변경 전에 구성된 클러스터의 노드에는 `cluster-joined` 표식이 없음 — add-node 끝에 새 노드에도 쓰거나 `record-release`가 만들게 할지(지금은 Python의 answer.yaml 검사가 막음)
- [ ] OI-62 증설 VM이 만들어졌지만 전원 켜기에 실패하면 재시도가 전원을 켜지 않고 first-boot를 기다림(일반 retry도 같음). 실패한 증설을 버리는 동작 없음(이어서 하기·다시 만들기만)
- [ ] OI-63 D-81 이전 형식 ledger(자원에 `hostname`·`ip` 없음)에 열린 증설 VM이 있으면 정리·재시도·포기가 막힘 — 컨트롤러에서 손으로 확인 필요
