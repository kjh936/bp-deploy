#!/usr/bin/env bash
# 작업을 완료로 표시하기 전에 검사를 통과해야 한다. 실패하면 exit 2로 완료를 막고 이유를 돌려준다.
if ! out=$(make check 2>&1); then
  echo "make check 실패: 작업을 완료로 표시하기 전에 아래 오류를 고치세요." >&2
  echo "$out" | tail -n 40 >&2
  exit 2
fi
exit 0
