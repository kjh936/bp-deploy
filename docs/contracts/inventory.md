# 계약: inventory, 변수, ansible-secrets.yml

상태: 0단계 초안 (리드 작성, 사람 승인 대기)
기준: `docs/design.md` "스크립트 모듈 설계"(inventory 구성, role 작성 계약), "응답 파일 스키마와 검증 규칙", "비밀 파일 (secrets.input.yaml)", "사이트 암호문구에서 비밀값 만들기"

**이름이 비슷한 두 파일**

| 파일 | 누가 만드나 | 뜻 |
| --- | --- | --- |
| `secrets.input.yaml` | 사람 (선택) | seed ISO로 넣는 **입력**. 값을 직접 지정할 때만 씀. F00이 `/etc/bp-deploy/secrets.input.yaml`(0600)로 복사 |
| `ansible-secrets.yml` | Python F05 | 입력 파일 값 + 암호문구 계산값을 합친 **결과**. Ansible이 `vars_files`로 읽음 |

이 문서는 Python 입력 도구(`bpdeploy/inventory.py`)가 **쓰고**, Ansible(firstboot, cluster-join, add-node)이 **읽는** 변수의 이름과 타입을 정합니다. 여기에 없는 변수를 role이 직접 만들어 읽지 않습니다. 새 변수가 필요하면 리드에게 요청해 이 문서를 먼저 고칩니다.

## 1. 생성 파일

`bp-firstboot`의 F05가 VM마다 `/etc/bp-deploy/` 아래에 만듭니다. 컨트롤러의 cluster-join도 같은 파일을 씁니다.

| 파일 | 권한 | 내용 |
| --- | --- | --- |
| `/etc/bp-deploy/inventory.yml` | 0644 root | 호스트 목록과 그룹 (비밀값 없음) |
| `/etc/bp-deploy/group_vars/all.yml` | 0644 root | 사이트 공통값 (비밀값 없음) |
| `/etc/bp-deploy/host_vars/<node>.yml` | 0644 root | 노드별 값 (비밀값 없음) |
| `/etc/bp-deploy/ansible-secrets.yml` | **0600 root** | 비밀값. playbook이 `vars_files`로만 읽음 |

- 모든 VM이 같은 응답 파일에서 같은 inventory를 만듭니다. 다른 점은 `bp_self` 그룹 하나뿐입니다(아래 2절).
- 사이트 암호문구와 Scrypt 마스터 키는 어떤 파일에도 쓰지 않습니다. 계산된 값만 `ansible-secrets.yml`에 씁니다.
- `bp-deploy purge-secrets`는 `secrets.input.yaml`과 `ansible-secrets.yml`을 둘 다 지웁니다(`cfgserver.cfg`의 DB 비밀번호는 BP 요구로 남음).

## 2. 그룹

호스트 이름(`inventory_hostname`)은 응답 파일 `hosts[].name`과 같습니다. 그룹은 비어 있어도 항상 정의합니다(빈 그룹 = `hosts: {}`).

| 그룹 | 멤버 | 출처 |
| --- | --- | --- |
| `bp_self` | 이 VM 1대 (`ansible_connection: local`) | first-boot 노드 식별값 |
| `config_db_master` | 0~1대 | `cluster.config_db.master` |
| `config_db_slave` | 0~1대 | `cluster.config_db.slave` |
| `reporting_db_master` | 0~1대 | `cluster.reporting_db.master` |
| `reporting_db_slave` | 0~1대 | `cluster.reporting_db.slave` |
| `mongo_members` | 순서 유지 | `cluster.mongo.members` (첫 번째가 rs.initiate). single은 그 1대 (단일 멤버 replica set `rs0`) |
| `mongo_arbiter` | 0~1대 | `cluster.mongo.arbiter` |
| `redis_master` | 1대 | `cluster.redis.master` |
| `redis_replica` | 0~1대 | `cluster.redis.replica` |
| `sentinels` | 1대 이상 | `cluster.redis.sentinels` |
| `config_servers` | 순서 유지 | `cluster.config_servers` |
| `users_auth` | | `cluster.users_auth` (생략 시 config_servers) |
| `web` | 순서 유지 | `cluster.web` |
| `rtp` | | `hosts[].roles`에 `rtp` |
| `screen` | | `hosts[].roles`에 `screen` |
| `elastic` | | `hosts[].roles`에 `elastic` |
| `cluster_<name>` | 그 클러스터의 모든 호스트 | schema v2 `clusters[].name`. v1은 `cluster_default` |

- `single` 모드: 호스트 1대가 위 그룹 중 `bp_self`, `config_db_master`, `mongo_members`, `redis_master`, `sentinels`, `config_servers`, `users_auth`, `web`, `cluster_default`에 들어갑니다. `*_slave`, `mongo_arbiter`, `redis_replica`는 비어 있습니다. 설계서 "개발기 1대 올인원"(모든 인프라 역할 + all)에 따라 `rtp`, `screen`에도 항상 들어갑니다. `elastic`만 응답 파일 `hosts[].roles`(aio-full)를 따릅니다(D-32).
- Ansible 그룹은 순서를 보장하지 않으므로, 순서가 의미 있는 목록(`config_servers`, `mongo_members`, `web`)은 role에서 그룹 대신 아래 `group_vars`의 목록 변수를 씁니다.
- **schema v2 (`clusters[]`)**: VM 한 대의 inventory, `group_vars`, `host_vars`, `ansible-secrets.yml`은 **자기 클러스터만** 담습니다. 그룹 `cluster_<name>`은 하나뿐이고, `group_vars/all.yml`의 `bp_schema_version`은 2입니다. 비밀값은 클러스터마다 다릅니다(HKDF info `bp-deploy/v2/<cluster>/<item>`). `cluster_cidr`, `public_hostname`, `vip`는 클러스터 값이 없으면 `site` 값을 씁니다(D-55).
- **설계서와 다른 점**: 설계서 firstboot.yml 골격은 `hosts: localhost`입니다. inventory의 `host_vars`와 그룹 멤버십을 그대로 쓰기 위해 `hosts: bp_self`, `connection: local`로 바꿉니다(`docs/decisions.md` D-03).

## 3. `group_vars/all.yml`

| 변수 | 타입 | 출처 | 비고 |
| --- | --- | --- | --- |
| `bp_schema_version` | int | `schema_version` | 1 또는 2 |
| `bp_site_name` | str | `site.name` | 비밀값 계산 salt |
| `bp_mode` | str | `site.mode` | `single` \| `ha` |
| `bp_version` | str | `site.bp_version` | V-21 비교값 |
| `bp_timezone` | str | `site.timezone` | 기본 `UTC` |
| `bp_domain` | str \| null | `site.domain` | |
| `bp_search_domain` | str \| null | 마법사 `bp.search_domain` | 응답 파일에 없으면 null |
| `bp_ntp_servers` | list[str] | `site.ntp_servers` | 1개 이상 |
| `bp_dns_servers` | list[str] | `site.dns_servers` | |
| `bp_cluster_cidr` | str | v2는 `clusters[].cluster_cidr`, 없으면 `site.cluster_cidr` | 예 `10.0.6.0/24` |
| `bp_interface` | str | `site.interface` | `auto` = 첫 번째 이더넷 장치 |
| `bp_public_hostname` | str | `site.public_hostname` (v2는 클러스터 값) | |
| `bp_vip` | dict \| null | `site.vip` | `{address: str, virtual_router_id: int}` |
| `bp_site_fingerprint` | str | F05 계산 | HMAC-SHA256(마스터 키) 앞 8자리 hex (5절). 암호문구가 없으면 SHA-256 |
| `bp_cluster_name` | str | v2 `clusters[].name` | v1은 `default` |
| `bp_controller` | str | `cluster.controller` | 기본값 config_db.master |
| `bp_hosts` | list[dict] | `hosts[]` | `{name, ip, prefix, gateway}`. `/etc/hosts`, iptables용. 이 클러스터 호스트 전부 |
| `bp_config_servers` | list[str] | `cluster.config_servers` | 순서 = Configuration.cfg 순서 |
| `bp_config_db` | dict \| null | `cluster.config_db` | `{master: str, slave: str \| null}` |
| `bp_reporting_db` | dict \| null | `cluster.reporting_db` | 없으면 null (Config DB 사용) |
| `bp_mongo` | dict | `cluster.mongo` | `{replset: str, members: list[str], arbiter: str \| null}` |
| `bp_redis` | dict | `cluster.redis` | `{master_name: str, master: str, replica: str \| null, sentinels: list[str]}` |
| `bp_sentinel_quorum` | int | catalog | ha 2, single 1 |
| `bp_users_auth_hosts` | list[str] | `cluster.users_auth` | |
| `bp_web_hosts` | list[str] | `cluster.web` | 순서 = VRRP priority 순서 |
| `bp_options` | dict | 마법사 범주 5 | 아래 표 |
| `bp_catalog_dir` | str | 고정 | `/opt/bp-deploy/catalog` |
| `bp_force` | list[str] | 진입점 `--force <step>` | 기본 `[]`. 예 `[F80]`. `-e`로 넘김 |
| `ansible_ssh_private_key_file` | str | 고정 | `/etc/bp-deploy/ssh/deploy_ed25519` (cluster-join용, 파일은 F10이 컨트롤러에 씀) |
| `ansible_user` | str | 고정 | `root` \[추정: 보안 정책에 따라 조정\] |

`single` 모드에서는 `bp_config_db.slave`, `bp_mongo.arbiter`, `bp_redis.replica`가 null이고 `bp_reporting_db`가 null입니다. `bp_mongo`는 `{replset: rs0, members: [<그 1대>], arbiter: null}`(단일 멤버 replica set)입니다.

`bp_options`

| 키 | 타입 | 기본 | 출처 |
| --- | --- | --- | --- |
| `mongo_auth` | bool | false | `bp.opt.mongo_auth` / `secrets.mongo.auth_enabled` |
| `monit` | bool | false | `bp.opt.monit` |
| `snmp_source` | str \| null | null | `bp.opt.snmp_source` (출발지 IP 또는 CIDR) |
| `influxdb` | bool | false | 토폴로지 슬롯 `options` (single `aio-full`은 true). 켜면 backup 포트 8088을 끔 |
| `sip_alt_port` | bool | false | catalog `sip_alt_port`. 트렁크가 UDP 5080을 쓸 때만 true |

catalog 상수 중 role이 쓰는 값(`rtp_port_range`, `data_mount`, `data_paths`, 포트)은 group_vars로 옮기지 않고 role이 `bp_catalog_dir`의 yaml을 읽습니다(role 작성 계약: 상수는 catalog에서).

## 4. `host_vars/<node>.yml`

| 변수 | 타입 | 비고 |
| --- | --- | --- |
| `bp_node_name` | str | `hosts[].name` |
| `ansible_host` | str | `bp_ip`와 같음 |
| `bp_ip` | str | IPv4 |
| `bp_prefix` | int | 8~30 |
| `bp_gateway` | str | IPv4 |
| `bp_roles` | list[str] | 인프라 역할 전부(`base` 포함). 이름은 `catalog/roles.yaml` 키 그대로(하이픈 포함, 예 `config-db`) |
| `bp_positions` | dict[str, str] | 위치가 있는 역할만. 예 `{config-db: master, reporting-db: master, mongo: member, redis: master}` |
| `bp_components` | list[str] | 프리셋을 펼친 BP 컴포넌트 이름 (H&C 체크리스트, 방화벽) |
| `bp_volumes` | list[dict] | `hosts[].volumes` 그대로. 항목 `{path: data\|mysql\|mongo\|audio\|screens, device: str}` 또는 `{path: ..., size_gb: int}`. 없으면 `[]` → F35가 비어 있는 두 번째 디스크 1개를 `/data`로 자동 사용 |
| `bp_data_roles` | list[str] | 이 VM에서 `/data` 아래로 bind mount할 경로 이름(`mysql`, `mongo`, `audio`, `screens`). 역할에서 계산 |
| `bp_run_dbcreate` | bool | config_db master(single은 그 1대)만 true |
| `mariadb_server_id` | int \| null | `config-db`/`reporting-db` 호스트만. `10 + hosts[] 1부터 센 순번` \[추정: 1부터 셈\] |
| `mongo_priority` | int \| null | members만. 기본 1, arbiter는 0 \[추정: role defaults로 조정\] |
| `vrrp_priority` | int \| null | `vrrp` 호스트만. `bp_web_hosts` 순서대로 150, 100, 50 \[추정\] |

## 5. `ansible-secrets.yml`

최상위 키는 **`bp_secrets` 하나**입니다. 그 안은 설계서 `secrets.input.yaml`과 같은 구조입니다. 응답 파일 변수와 이름이 겹치지 않게 하고, `no_log` 대상을 한눈에 알 수 있게 하기 위해서입니다.

```yaml
bp_secrets:
  mariadb:    {root_password: str, super_password: str, readerwriter_password: str, replicator_password: str}
  mongo:      {auth_enabled: bool, user: str, password: str, keyfile_b64: str}
  redis:      {username: str, password: str, admin_username: str, admin_password: str}
  users_auth: {enc_key: str, private_key_pem: str, public_key_pem: str}
  tls:        {server_pem: str}
  keepalived: {auth_pass: str}
  deploy_ssh: {private_key: str, public_key: str}
  elastic:    {elastic_sync_password: str}
```

**계산 방법** (`bpdeploy/derive.py`)

1. 마스터 키 = `Scrypt(암호문구, salt = "bp-deploy/v1/" + site.name, n = 2^17, r = 8, p = 1, 길이 32바이트)`
2. 항목 값 = `HKDF-SHA256(마스터 키, salt = site.name, info = "bp-deploy/v1/<항목명>")` → 아래 형식으로 변환
3. 사이트 지문 = `HMAC-SHA256(마스터 키, "fingerprint" + 사이트 공통 부분)`의 hex 앞 8자리 (`bp_site_fingerprint`)

배포 관리자(exe)도 같은 계산으로 `deploy_ssh` 키를 얻어 VM에 접속합니다.

| 키 | 필요한 역할 (V-17) | 암호문구 계산 항목명 | 형식 |
| --- | --- | --- | --- |
| `mariadb.root_password` | config-db, reporting-db | `mariadb.root` | 32자 영숫자 |
| `mariadb.super_password` | 전체(cfgserver.cfg) | `mariadb.super` | 32자 영숫자 |
| `mariadb.readerwriter_password` | 전체 | `mariadb.readerwriter` | 32자 영숫자 |
| `mariadb.replicator_password` | config-db, reporting-db | `mariadb.replicator` | 32자 영숫자 |
| `mongo.user` | mongo (auth 시) | 계산 안 함, 기본 `dbuser` | |
| `mongo.password` | mongo (auth 시) | `mongo.password` | 32자 영숫자 |
| `mongo.keyfile_b64` | mongo (auth 시) | `mongo.keyfile` | base64 |
| `redis.username` / `admin_username` | redis, sentinel | 계산 안 함, 기본 `bpuser` / `bpadmin` | |
| `redis.password` / `admin_password` | redis, sentinel, 전체(cfgserver.cfg) | `redis.password` / `redis.admin_password` | 32자 영숫자 |
| `users_auth.enc_key` | users-auth | `users_auth.enc_key` | 64자 hex (81자 이하, V-17) |
| `users_auth.private_key_pem` / `public_key_pem` | users-auth | 계산 불가. 암호문구 경로에서는 비어 있어도 됨(V-17 제외): F60은 건너뛰고 J40이 컨트롤러에서 만들어 배포 | PEM |
| `tls.server_pem` | 전체 | 계산 불가. 암호문구 경로에서는 비어 있어도 됨(V-17 제외): F40이 임시 자체 서명, J40이 모든 노드 공통 인증서로 교체 | 개인키 + 인증서 PEM |
| `keepalived.auth_pass` | vrrp | `keepalived.auth_pass` | \[추정\] 8자 영숫자 (keepalived 제한) |
| `deploy_ssh.private_key` / `public_key` | 전체 | `deploy_ssh.ed25519` (32바이트 시드) | OpenSSH 형식 |
| `elastic.elastic_sync_password` | elastic, elastic-sync | `elastic.elastic_sync_password` | 32자 영숫자 |

- schema v2는 HKDF `info = "bp-deploy/v2/<클러스터>/<항목명>"`입니다(클러스터마다 다른 값).
- seed ISO `secrets.input.yaml`에 값이 있으면 계산값보다 우선합니다.
- 비밀 파일 경로(암호문구 없음)에서 `users_auth.enc_key`가 비어 있으면 무작위로 만들지 않고 V-17 ERROR로 멈춥니다.
- 모든 비밀값에 따옴표, 역슬래시, 공백, `#`이 없어야 합니다(V-18). PEM, `keyfile_b64` 같은 여러 줄·인코딩 값은 V-18 대상에서 뺍니다.
- 비밀값을 읽는 task는 모두 `no_log: true`입니다. MySQL·Mongo는 모듈의 `login_password`로 넘기고 명령줄에 넣지 않습니다.

## 5-1. 실행 변수 (`-e`)

| 변수 | 타입 | 쓰는 곳 |
| --- | --- | --- |
| `bp_add_nodes` | list[str] (호스트 이름) | `add-node.yml`. `bp-cluster-join --add-node`가 `-e '{"bp_add_nodes": [...]}'`로 넘김 (OI-45) |

## 6. 바꾸는 절차

이 계약을 바꾸려면 담당 팀원이 리드에게 "무엇을, 왜"를 보내고, 리드가 이 문서와 `docs/decisions.md`를 먼저 고친 뒤 양쪽(input, firstboot/cluster)에 알립니다.
