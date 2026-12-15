#!/usr/bin/env bash
# Bundle the Ansible collections into ansible/collections/ for the offline golden image.
#
#   tools/bundle-collections.sh download <dir>       build PC with internet: ansible-galaxy collection download
#   tools/bundle-collections.sh install  <dir>       install the tarballs of <dir> into ansible/collections/ (no network)
#   tools/bundle-collections.sh git [<cache-dir>]    alternative: install the pinned tags straight from GitHub (git)
#   tools/bundle-collections.sh verify               check that the bundle matches ansible/collections/requirements.yml
#
# Typical flows
#   1. Build PC with internet:   download /tmp/bp-collections && install /tmp/bp-collections && verify
#   2. No Galaxy access, GitHub: git && verify
#   3. Tarballs carried on a USB stick or an internal file server: install <dir-with-tarballs> && verify
# Site machines never run this script (CLAUDE.md rule 4: no downloads on site).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${BP_COLLECTIONS_DIR:-$ROOT/ansible/collections}"
REQ="$DEST/requirements.yml"

# name -> upstream git repository. Tags are the version numbers of requirements.yml.
declare -A REPO=(
  [ansible.posix]="https://github.com/ansible-collections/ansible.posix.git"
  [community.general]="https://github.com/ansible-collections/community.general.git"
  [community.mysql]="https://github.com/ansible-collections/community.mysql.git"
  [community.mongodb]="https://github.com/ansible-collections/community.mongodb.git"
)

die() { echo "bundle-collections: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "'$1' 명령이 필요합니다."; }

# Prints "name version" lines from requirements.yml (python3 + PyYAML are present wherever ansible is).
pins() {
  python3 - "$REQ" <<'PY'
import sys
import yaml
with open(sys.argv[1], encoding="utf-8") as fh:
    for item in yaml.safe_load(fh)["collections"]:
        print(item["name"], item["version"])
PY
}

cmd_download() {
  local dir="${1:-}"
  [ -n "$dir" ] || die "사용법: $0 download <받을 디렉터리>"
  need ansible-galaxy
  mkdir -p "$dir"
  ansible-galaxy collection download -r "$REQ" -p "$dir"
  echo "tarball 다운로드 완료: $dir"
}

cmd_install() {
  local dir="${1:-}"
  [ -n "$dir" ] && [ -d "$dir" ] || die "사용법: $0 install <tarball이 있는 디렉터리>"
  need ansible-galaxy
  local found=0 f
  for f in "$dir"/*.tar.gz; do
    [ -e "$f" ] || continue
    found=1
    # --no-deps: every dependency is one of the pinned tarballs in the same directory (nothing is looked up online).
    ansible-galaxy collection install --no-deps --force -p "$DEST" "$f"
  done
  [ "$found" = 1 ] || die "$dir 에 *.tar.gz 파일이 없습니다."
}

cmd_git() {
  local cache="${1:-$(mktemp -d)}" name version
  need git
  need ansible-galaxy
  mkdir -p "$cache"
  while read -r name version; do
    [ -n "${REPO[$name]:-}" ] || die "$name 의 git 저장소를 모릅니다. REPO 표에 추가하세요."
    ansible-galaxy collection install --no-deps --force -p "$DEST" "git+${REPO[$name]},${version}"
  done < <(pins)
}

cmd_verify() {
  [ -f "$REQ" ] || die "$REQ 가 없습니다."
  python3 - "$REQ" "$DEST" <<'PY'
import json
import os
import sys

import yaml

req, dest = sys.argv[1], sys.argv[2]
with open(req, encoding="utf-8") as fh:
    pins = yaml.safe_load(fh)["collections"]
bad = []
for item in pins:
    namespace, name = item["name"].split(".")
    manifest = os.path.join(dest, "ansible_collections", namespace, name, "MANIFEST.json")
    try:
        with open(manifest, encoding="utf-8") as fh:
            have = json.load(fh)["collection_info"]["version"]
    except (OSError, ValueError, KeyError):
        bad.append("%s: 번들에 없습니다" % item["name"])
        continue
    if have != item["version"]:
        bad.append("%s: 번들 %s, requirements.yml %s" % (item["name"], have, item["version"]))
    else:
        print("ok  %s %s" % (item["name"], have))
if bad:
    print("\n".join(bad), file=sys.stderr)
    sys.exit(1)
PY
}

case "${1:-}" in
  download) shift; cmd_download "$@" ;;
  install) shift; cmd_install "$@" ;;
  git) shift; cmd_git "$@" ;;
  verify) cmd_verify ;;
  *) sed -n '2,13p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
