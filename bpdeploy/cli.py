"""bpdeploy.cli: argparse entry points used by bin/ scripts.

    validate_main(argv)      bin/bp-validate: check answer files (V-xx), optional --json output
    prepare_main(argv)       F00 + F05 for bp-firstboot: collect inputs, validate, derive secrets, write inventory
    fingerprints_main(argv)  V-23 helper: compare the site fingerprints of all nodes (exit 6 on mismatch)
    main(argv)               `python3 -m bpdeploy <validate|prepare|compare-fingerprints> ...`

Exit codes follow docs/contracts/exit-codes.md. Secrets and the passphrase are never printed.
Command-line usage errors (unknown option, bad value; argparse) exit with 3 (EXIT_NO_INPUT): the required
input (the correct arguments) is missing. Code 4 means "step failed" and 2 means "V-xx validation failed",
neither of which fits a malformed command line. argparse exits with 2 by default, so _parse() remaps it
(same value as the usage error of main()).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from typing import Any

from . import derive
from . import inputs as inputs_mod
from .errors import EXIT_NO_INPUT, EXIT_OK, EXIT_PEER, EXIT_STEP_FAILED, EXIT_VALIDATION, BpError
from .inventory import build_files, secrets_document, write_inventory
from .model import load_answer, load_catalog, load_secrets_input
from .validate import (
    Finding,
    check_avx,
    findings_to_json,
    format_findings,
    has_errors,
    validate_answer,
    validate_fingerprints,
    validate_node_identity,
    validate_node_network,
    validate_passphrase,
)


def _parse(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    """parse_args with usage errors mapped to EXIT_NO_INPUT (argparse would exit 2 = validation failure)."""
    try:
        return parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code in (0, None):
            raise
        raise SystemExit(EXIT_NO_INPUT) from None


def _read_passphrase(spec: str) -> str:
    """Passphrase from a file (or '-' for stdin). Never from the command line."""
    try:
        text = sys.stdin.read() if spec == "-" else open(spec, encoding="utf-8").read()
    except OSError:
        raise BpError(
            EXIT_NO_INPUT, "암호문구 파일을 읽지 못했습니다.", "--passphrase-file 경로를 확인하세요."
        ) from None
    return text.rstrip("\r\n")


def _fingerprint_for(answer: dict, passphrase: str | None) -> str | None:
    site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
    try:
        if passphrase:
            name = str(site.get("name", ""))
            return derive.site_fingerprint(answer, derive.derive_master_key(passphrase, name))
        return derive.site_fingerprint(answer, None)
    except (TypeError, ValueError):
        return None


def _validate_one(path: str, args: argparse.Namespace, passphrase: str | None) -> tuple[list[Finding], str | None]:
    try:
        answer = load_answer(path)
    except BpError as exc:
        if exc.code == EXIT_NO_INPUT:
            raise
        return [Finding("V-01", "ERROR", "$", exc.message, exc.hint)], None
    secrets_input = load_secrets_input(args.secrets) if args.secrets else None
    findings = validate_answer(
        answer,
        secrets_input,
        load_catalog(args.catalog_dir),
        node_name=args.node,
        passphrase_mode=passphrase is not None,
    )
    if passphrase is not None:
        findings = findings + validate_passphrase(passphrase, passphrase)
    return findings, _fingerprint_for(answer, passphrase)


def validate_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bp-validate", description="응답 파일을 검증합니다(V-xx). 서버 설정은 바꾸지 않습니다."
    )
    parser.add_argument("files", nargs="+", metavar="answer.yaml", help="검증할 응답 파일")
    parser.add_argument("--secrets", metavar="secrets.input.yaml", help="비밀 파일(V-17~V-20 검사)")
    parser.add_argument(
        "--passphrase-file",
        metavar="FILE",
        help="사이트 암호문구 파일('-'는 표준 입력). 비밀값 계산 경로 검증과 사이트 지문 계산",
    )
    parser.add_argument("--node", metavar="NAME", help="이 VM의 node_name(V-05)")
    parser.add_argument(
        "--catalog-dir", metavar="DIR", default=None, help="catalog/가 들어 있는 디렉터리(기본: 도구 위치)"
    )
    parser.add_argument("--json", action="store_true", help="검증 결과를 JSON으로 표준 출력에 씁니다")
    args = _parse(parser, argv)

    try:
        passphrase = _read_passphrase(args.passphrase_file) if args.passphrase_file else None
        results = [(path,) + _validate_one(path, args, passphrase) for path in args.files]
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        sys.stderr.write(f"[bp-validate] 예상하지 못한 오류({exc.__class__.__name__})가 발생했습니다.\n")
        if os.environ.get("BP_DEBUG"):
            traceback.print_exc()
        return EXIT_STEP_FAILED

    code = EXIT_OK
    if args.json:
        docs: list[Any] = []
        for path, findings, fp in results:
            doc = findings_to_json(findings, fp)
            if len(results) > 1:
                doc = dict(doc, file=path)
            docs.append(doc)
        sys.stdout.write(json.dumps(docs[0] if len(docs) == 1 else docs, ensure_ascii=False, indent=2) + "\n")
        code = EXIT_VALIDATION if any(has_errors(r[1]) for r in results) else EXIT_OK
        return code
    for path, findings, fp in results:
        print(f"== {path}")
        for line in format_findings(findings):
            print(line)
        errors = sum(1 for f in findings if f.level == "ERROR")
        warns = len(findings) - errors
        if errors:
            code = EXIT_VALIDATION
            print(f"검증 실패: 오류 {errors}건, 경고 {warns}건")
        else:
            print(f"검증 통과: 오류 0건, 경고 {warns}건")
        if fp:
            print(f"사이트 지문: {fp}")
    return code


DEFAULT_ETC_DIR = "/etc/bp-deploy"


def _unexpected(prog: str, exc: Exception) -> int:
    sys.stderr.write(f"[{prog}] 예상하지 못한 오류({exc.__class__.__name__})가 발생했습니다.\n")
    if os.environ.get("BP_DEBUG"):
        traceback.print_exc()  # opt-in only: frames can contain secret values
    return EXIT_STEP_FAILED


def _read_cpuinfo() -> str:
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def prepare_main(argv: list[str] | None = None, *, runner: Any = None, sleep: Any = None) -> int:
    """F00 (collect inputs) and F05 (validate, derive secrets, write inventory) for one VM."""
    parser = argparse.ArgumentParser(prog="bp-firstboot(F00,F05)", description="입력 수집과 검증, inventory 생성")
    parser.add_argument("--etc-dir", default=DEFAULT_ETC_DIR, help="산출물 디렉터리(기본 /etc/bp-deploy)")
    parser.add_argument("--seed-dir", help="이미 마운트된 seed 디렉터리(기본: 레이블 cidata/BPSEED ISO를 찾아 마운트)")
    parser.add_argument("--ovf-xml-file", help="guestinfo.ovfEnv 내용을 담은 파일(기본: vmtoolsd로 읽음)")
    parser.add_argument("--catalog-dir", default=None, help="catalog/가 들어 있는 디렉터리")
    parser.add_argument("--retries", type=int, default=inputs_mod.RETRIES, help="입력 읽기 재시도 횟수")
    parser.add_argument("--interval", type=float, default=inputs_mod.INTERVAL_SECONDS, help="재시도 간격(초)")
    parser.add_argument(
        "--force", action="append", default=[], metavar="STEP", help="되돌리기 어려운 단계 허용(bp_force)"
    )
    parser.add_argument("--json", action="store_true", help="검증 결과를 JSON으로 표준 출력에 씁니다")
    args = _parse(parser, argv)
    run = runner or inputs_mod.default_runner
    kwargs: dict[str, Any] = {"sleep": sleep} if sleep is not None else {}
    try:
        cat = load_catalog(args.catalog_dir)
        ovf_xml = None
        if args.ovf_xml_file:
            with open(args.ovf_xml_file, encoding="utf-8") as fh:
                ovf_xml = fh.read()
        collected = inputs_mod.collect_inputs(
            seed_dir=args.seed_dir,
            ovf_xml=ovf_xml,
            runner=run,
            catalog=cat,
            retries=args.retries,
            interval=args.interval,
            **kwargs,
        )
        inputs_mod.write_normalized(args.etc_dir, collected)

        answer = collected.answer
        findings = validate_answer(
            answer,
            collected.secrets_input,
            cat,
            node_name=collected.node_name,
            installed_bp_version=inputs_mod.installed_bp_version(run),
            passphrase_mode=bool(collected.passphrase),
        )
        if collected.passphrase:
            # a missing confirmation is never replaced by the passphrase: V-24 ERROR on every path
            findings += validate_passphrase(collected.passphrase, collected.passphrase_confirm)
        findings += [Finding(r, lvl, path, msg, hint) for lvl, r, path, msg, hint in collected.input_findings]
        if collected.wizard:
            findings += validate_node_identity(collected.ovf_node, answer)
        else:
            findings += validate_node_network(collected.node, answer)
        cpuinfo = _read_cpuinfo()
        if cpuinfo:
            findings += check_avx(cpuinfo)

        site = answer.get("site") if isinstance(answer.get("site"), dict) else {}
        site_name = str(site.get("name", ""))
        master = (
            derive.derive_master_key(collected.passphrase, site_name)
            if collected.passphrase and not has_errors(findings)
            else None
        )
        fingerprint = derive.site_fingerprint(answer, master) if not has_errors(findings) else None
        if args.json:
            sys.stdout.write(json.dumps(findings_to_json(findings, fingerprint), ensure_ascii=False, indent=2) + "\n")
        else:
            for line in format_findings(findings):
                sys.stderr.write(line + "\n")
        if has_errors(findings):
            count = sum(1 for f in findings if f.level == "ERROR")
            raise BpError(
                EXIT_VALIDATION,
                f"입력 검증 오류가 {count}건 있습니다. 서버 설정은 바꾸지 않았습니다.",
                "위 오류를 고친 뒤 'bp-firstboot'를 다시 실행하세요.",
                step="F05",
            )

        if master is not None:
            secrets = derive.merge_secrets(derive.derive_secrets(master, site_name), collected.secrets_input)
        else:
            secrets = derive.secrets_from_input(collected.secrets_input)
        opts_auth = isinstance(answer.get("options"), dict) and answer["options"].get("mongo_auth") is True
        if opts_auth:
            secrets["mongo"]["auth_enabled"] = True
        files = build_files(
            answer,
            collected.node_name,
            cat,
            fingerprint=fingerprint,
            force=args.force,
            secrets_input=collected.secrets_input,
        )
        write_inventory(args.etc_dir, files, secrets_document(secrets))
        if not args.json:
            print(f"입력 검증 통과(경고 {len(findings)}건). 노드: {collected.node_name}")
            print(f"사이트 지문: {fingerprint}")
        return EXIT_OK
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        return _unexpected("prepare", exc)


def fingerprints_main(argv: list[str] | None = None) -> int:
    """Compare per-node site fingerprints (V-23). Input: JSON {"node": "fingerprint", ...}."""
    parser = argparse.ArgumentParser(prog="bp-compare-fingerprints")
    parser.add_argument("file", help="JSON 파일('-'는 표준 입력)")
    args = _parse(parser, argv)
    try:
        text = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
        data = json.loads(text)
        if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
            raise ValueError("shape")
    except (OSError, ValueError):
        sys.stderr.write('지문 파일을 읽을 수 없습니다. {"노드": "지문"} 형식의 JSON이어야 합니다.\n')
        return EXIT_NO_INPUT
    findings = validate_fingerprints(data)
    for line in format_findings(findings):
        sys.stderr.write(line + "\n")
    return EXIT_PEER if findings else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    commands = {"validate": validate_main, "prepare": prepare_main, "compare-fingerprints": fingerprints_main}
    if not args or args[0] not in commands:
        sys.stderr.write("사용법: python3 -m bpdeploy <validate|prepare|compare-fingerprints> [옵션]\n")
        return EXIT_NO_INPUT
    return commands[args[0]](args[1:])
