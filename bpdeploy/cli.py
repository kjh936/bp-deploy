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
import contextlib
import dataclasses
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

import yaml

from . import addnode as addnode_mod
from . import derive
from . import inputs as inputs_mod
from . import release as release_mod
from . import runner as runner_mod
from . import status as status_mod
from .errors import (
    EXIT_LOCKED,
    EXIT_NO_INPUT,
    EXIT_OK,
    EXIT_OPERATOR,
    EXIT_PEER,
    EXIT_STEP_FAILED,
    EXIT_VALIDATION,
    BpError,
)
from .inventory import build_files, secrets_document, write_inventory
from .model import find_node_cluster, is_v2, load_answer, load_catalog, load_secrets_input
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
    validate_placement,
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
    if args.placement:
        findings = findings + validate_placement(answer, load_answer(args.placement), load_catalog(args.catalog_dir))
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
        "--placement", metavar="FILE", help="호스트명 -> 물리 호스트(ESXi/KVM) YAML. 이중화 짝 배치 경고(V-31)"
    )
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
            # schema v2: every cluster gets its own values (HKDF info "bp-deploy/v2/<cluster>/<item>")
            secret_cluster = find_node_cluster(answer, collected.node_name) if is_v2(answer) else None
            secrets = derive.merge_secrets(
                derive.derive_secrets(master, site_name, cluster=secret_cluster), collected.secrets_input
            )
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
    commands = {
        "validate": validate_main,
        "prepare": prepare_main,
        "compare-fingerprints": fingerprints_main,
        "firstboot": firstboot_main,
        "cluster-join": cluster_join_main,
        "status": status_main,
        "deploy": deploy_main,
    }
    if not args or args[0] not in commands:
        sys.stderr.write("사용법: python3 -m bpdeploy <validate|prepare|compare-fingerprints|deploy|...> [옵션]\n")
        return EXIT_NO_INPUT
    return commands[args[0]](args[1:])


# ---------------------------------------------------------------- bp-firstboot, bp-cluster-join, bp-status

_HEADER_RE = re.compile(r"^\[(F\d\d)(?: [^\]]*)?\] 실패")
_WHAT_RE = re.compile(r"^무엇이: (.*)$")
_HINT_RE = re.compile(r"^다음 할 일: (.*)$")
_WARN_RE = re.compile(r"^WARN (\S+) (.*?): (.*)$")


class _Tee:
    """stderr that also keeps a copy, so the Python step's BpError text can go into state/report files."""

    def __init__(self, target: Any) -> None:
        self.target = target
        self.chunks: list[str] = []

    def write(self, text: str) -> int:
        self.chunks.append(text)
        return self.target.write(text)

    def flush(self) -> None:
        self.target.flush()

    @property
    def text(self) -> str:
        return "".join(self.chunks)


def _split_steps(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        out += [p.strip().upper() for p in value.split(",") if p.strip()]
    return out


def _bad_steps(steps: list[str], known: list[str]) -> list[str]:
    return [s for s in steps if s not in known]


def _usage_error(message: str, hint: str) -> int:
    sys.stderr.write(BpError(EXIT_NO_INPUT, message, hint).format() + "\n")
    return EXIT_NO_INPUT


def _finish(
    paths: runner_mod.Paths,
    phase: str,
    rc: int,
    started_iso: str,
    started_ts: float,
    *,
    check: bool,
    default_hint: str,
) -> int:
    """Translate ansible's exit code (callback files first), keep report.json consistent, tell the operator."""
    if rc == 127:
        outcome = runner_mod.Outcome(
            EXIT_STEP_FAILED,
            message="ansible-playbook을 찾지 못했습니다.",
            hint="ansible-core가 설치된 골든 이미지인지 확인하세요(B50).",
        )
    else:
        outcome = runner_mod.translate_exit(rc, paths, phase, started_ts)
    if not check:
        runner_mod.sync_report(paths, phase, outcome, started_iso, started_ts)
    if outcome.code == EXIT_OPERATOR:
        sys.stderr.write("운영자 확인이 필요합니다(오류 아님). 'bp-status'와 체크리스트를 확인하세요.\n")
    elif outcome.code != EXIT_OK:
        sys.stderr.write(runner_mod.render_failure(outcome, paths.log_file(phase), default_hint) + "\n")
    return outcome.code


def _run_python_steps(
    paths: runner_mod.Paths, prepare_argv: list[str], prepare: Any, *, record: bool, may_reuse: bool
) -> int:
    """F00 + F05 through prepare_main. Writes state/F00.json, F05.json and, on failure, report.json."""
    started_iso, started_ts = runner_mod.now_iso(), time.time()
    if record:
        runner_mod.write_step_state(paths, "F00", status="running", started=started_iso, finished=None, duration_s=None)
    tee = _Tee(sys.stderr)
    with contextlib.redirect_stderr(tee):  # type: ignore[type-var]
        code = prepare(prepare_argv)
    finished = runner_mod.now_iso()
    duration = round(time.time() - started_ts, 1)
    lines = tee.text.splitlines()
    if (
        code == EXIT_NO_INPUT
        and may_reuse
        and paths.inventory.is_file()
        and (paths.etc / "ansible-secrets.yml").is_file()
    ):
        sys.stderr.write("입력(seed ISO, OVF)을 읽지 못해 이전에 만든 /etc/bp-deploy 파일로 계속합니다.\n")
        return EXIT_OK
    if code == EXIT_OK:
        warnings = [
            {"code": m.group(1), "message": m.group(3)} for m in (_WARN_RE.match(ln) for ln in lines) if m is not None
        ]
        if record:
            for step in runner_mod.PYTHON_STEPS:
                runner_mod.write_step_state(
                    paths,
                    step,
                    status="done",
                    started=started_iso,
                    finished=finished,
                    duration_s=duration,
                    warnings=warnings if step == "F05" else None,
                )
        return EXIT_OK
    header = next((m.group(1) for m in (_HEADER_RE.match(ln) for ln in lines) if m is not None), None)
    step = header or ("F00" if code == EXIT_NO_INPUT else "F05")
    what = next((m.group(1) for m in (_WHAT_RE.match(ln) for ln in lines) if m is not None), None)
    hint = next((m.group(1) for m in (_HINT_RE.match(ln) for ln in lines) if m is not None), None)
    error = {
        "exit_code": code,
        "message": what or "입력 수집 또는 검증에 실패했습니다.",
        "hint": hint or "위 출력을 확인한 뒤 'bp-firstboot'를 다시 실행하세요.",
    }
    if record:
        if step == "F05":
            runner_mod.write_step_state(
                paths, "F00", status="done", started=started_iso, finished=finished, duration_s=duration
            )
        runner_mod.write_step_state(
            paths, step, status="failed", started=started_iso, finished=finished, duration_s=duration, error=error
        )
        runner_mod.write_report(
            paths,
            phase="firstboot",
            exit_code=code,
            started=started_iso,
            finished=finished,
            duration_s=duration,
            error=error,
            failed_step=step,
            next_action=error["hint"],
            node_name=runner_mod.read_node_name(paths),
        )
    return code


def firstboot_main(argv: list[str] | None = None, *, prepare: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="bp-firstboot", description="이 VM의 first-boot(F00~F90)를 실행합니다.")
    parser.add_argument(
        "--rerun", action="append", default=[], metavar="STEP", help="이 단계만 다시 실행(쉼표 구분 가능)"
    )
    parser.add_argument(
        "--force", action="append", default=[], metavar="STEP", help="되돌리기 어려운 단계 허용(예: F80)"
    )
    parser.add_argument("--check", action="store_true", help="실제 변경 없이 바뀔 내용만 보기(--check --diff)")
    parser.add_argument("--debug", action="store_true", help="ansible-playbook을 -vv로 실행")
    parser.add_argument("--etc-dir", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--seed-dir", help="이미 마운트된 seed 디렉터리")
    parser.add_argument("--ovf-xml-file", help="guestinfo.ovfEnv 내용을 담은 파일")
    parser.add_argument("--catalog-dir", default=None, help="catalog/가 들어 있는 디렉터리")
    parser.add_argument("--retries", type=int, default=inputs_mod.RETRIES, help="입력 읽기 재시도 횟수")
    parser.add_argument("--interval", type=float, default=inputs_mod.INTERVAL_SECONDS, help="재시도 간격(초)")
    args = _parse(parser, argv)

    rerun, force = _split_steps(args.rerun), _split_steps(args.force)
    bad = _bad_steps(rerun, runner_mod.FIRSTBOOT_STEPS)
    if bad:
        return _usage_error(
            f"알 수 없는 단계입니다: {', '.join(bad)}", "F00, F05, F10 ~ F90 중에서 지정하세요(예: --rerun F45)."
        )
    if _bad_steps(force, runner_mod.FIRSTBOOT_STEPS):
        return _usage_error(
            "--force에 알 수 없는 단계가 있습니다.", "되돌리기 어려운 단계 ID를 지정하세요(예: --force F80)."
        )

    paths = runner_mod.Paths()
    if args.etc_dir:
        paths.etc = Path(args.etc_dir)
    lock = runner_mod.Lock(paths.lock)
    if not lock.acquire():
        sys.stderr.write(
            BpError(
                EXIT_LOCKED,
                f"다른 bp-deploy 작업이 실행 중입니다({paths.lock} 잠금).",
                "먼저 실행한 작업이 끝난 뒤 다시 실행하세요. 'bp-status'로 진행 상황을 볼 수 있습니다.",
            ).format()
            + "\n"
        )
        return EXIT_LOCKED
    try:
        started_iso, started_ts = runner_mod.now_iso(), time.time()
        tags = [s for s in rerun if s not in runner_mod.PYTHON_STEPS]
        python_only = bool(rerun) and not tags
        prepare_argv = ["--etc-dir", str(paths.etc), "--retries", str(args.retries), "--interval", str(args.interval)]
        for opt, value in (
            ("--seed-dir", args.seed_dir),
            ("--ovf-xml-file", args.ovf_xml_file),
            ("--catalog-dir", args.catalog_dir),
        ):
            if value:
                prepare_argv += [opt, value]
        for step in force:
            prepare_argv += ["--force", step]
        code = _run_python_steps(
            paths,
            prepare_argv,
            prepare or prepare_main,
            record=not args.check,
            may_reuse=bool(rerun) or args.check,
        )
        if code != EXIT_OK or python_only:
            return code
        cmd = runner_mod.playbook_command(
            paths,
            "firstboot.yml",
            tags=tags or None,
            force=force,
            check=args.check,
            debug=args.debug,
            local=True,
        )
        env = runner_mod.playbook_env(paths, "firstboot", started=started_iso, check=args.check)
        rc = runner_mod.run_playbook(cmd, env, paths.ansible_dir)
        return _finish(
            paths,
            "firstboot",
            rc,
            started_iso,
            started_ts,
            check=args.check,
            default_hint="로그를 확인해 원인을 고친 뒤 'bp-firstboot --rerun <단계>'를 실행하세요.",
        )
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        return _unexpected("bp-firstboot", exc)
    finally:
        lock.release()


def _inventory_clusters(inventory: Path) -> list[str]:
    """Cluster names (cluster_<name> groups) of an inventory.yml written by F05."""
    try:
        doc = yaml.safe_load(inventory.read_text(encoding="utf-8"))
        children = doc["all"]["children"]
    except (OSError, yaml.YAMLError, KeyError, TypeError):
        return []
    return sorted(g[len("cluster_") :] for g in children if isinstance(g, str) and g.startswith("cluster_"))


def _add_node_main(args: argparse.Namespace, force: list[str]) -> int:
    """bp-cluster-join --add-node: V-27/V-32 checks, inventory refresh, then add-node.yml (design 증설)."""
    targets = list(dict.fromkeys(args.add_node))
    bad = [t for t in targets if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", t) or len(t) > 63]
    if bad:
        return _usage_error(f"--add-node 이름이 올바르지 않습니다: {', '.join(bad)}", "hosts[].name을 쓰세요.")
    paths = runner_mod.Paths()
    if args.etc_dir:
        paths.etc = Path(args.etc_dir)
    if not paths.inventory.is_file():
        sys.stderr.write(
            BpError(
                EXIT_NO_INPUT,
                f"inventory({paths.inventory})가 없습니다. 이 컨트롤러의 cluster-join이 끝나지 않았습니다.",
                "증설은 cluster-join이 끝난 클러스터의 컨트롤러에서만 실행합니다.",
            ).format()
            + "\n"
        )
        return EXIT_NO_INPUT
    try:
        answer = load_answer(args.answer or (paths.etc / "answer.yaml"))
        current = load_answer(paths.etc / "answer.yaml")
        placement = load_answer(args.placement) if args.placement else None
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    node_name = runner_mod.read_node_name(paths)
    if node_name is None:
        sys.stderr.write(
            BpError(
                EXIT_NO_INPUT,
                f"{paths.etc / 'node.env'}에서 이 컨트롤러의 노드 이름을 읽지 못했습니다.",
                "first-boot(F00)가 끝난 VM인지 확인하세요.",
            ).format()
            + "\n"
        )
        return EXIT_NO_INPUT

    lock = runner_mod.Lock(paths.lock)
    if not lock.acquire():
        sys.stderr.write(
            BpError(
                EXIT_LOCKED,
                f"다른 bp-deploy 작업이 실행 중입니다({paths.lock} 잠금).",
                "먼저 실행한 작업이 끝난 뒤 다시 실행하세요. 'bp-status'로 진행 상황을 볼 수 있습니다.",
            ).format()
            + "\n"
        )
        return EXIT_LOCKED
    tmp_dir: Path | None = None
    try:
        done = addnode_mod.reconcile_targets(paths, targets, current, persist=not args.check)
        if all(t in done for t in targets):
            print(f"이미 끝남: {', '.join(targets)}은(는) 증설이 끝난 서버입니다. 아무것도 실행하지 않았습니다.")
            return EXIT_OK
        cat = load_catalog()
        findings = addnode_mod.check_add_node(
            paths,
            targets,
            answer,
            current=current,
            controller=node_name,
            image_release_file=args.image_release,
            placement=placement,
            catalog=cat,
        )
        for line in format_findings(findings):
            sys.stderr.write(line + "\n")
        started_iso, started_ts = runner_mod.now_iso(), time.time()
        if addnode_mod.has_error(findings):
            count = sum(1 for f in findings if f.level == "ERROR")
            err = BpError(
                EXIT_VALIDATION,
                f"증설 검사에서 오류가 {count}건 나왔습니다. 서버 설정은 바꾸지 않았습니다.",
                "위 오류(V-xx)를 고친 뒤 'bp-cluster-join --add-node'를 다시 실행하세요.",
                step="J00",
            )
            sys.stderr.write(err.format() + "\n")
            if not args.check:
                runner_mod.write_report(
                    paths,
                    phase="add-node",
                    exit_code=EXIT_VALIDATION,
                    started=started_iso,
                    finished=runner_mod.now_iso(),
                    duration_s=round(time.time() - started_ts, 1),
                    error={"exit_code": err.code, "message": err.message, "hint": err.hint},
                    failed_step="J00",
                    next_action=err.hint,
                    node_name=node_name,
                )
            return EXIT_VALIDATION
        extra: dict = {"bp_add_nodes": targets}
        cmd_paths = paths
        if args.check:
            # --check: the regenerated inventory goes to a temp dir, the controller's files stay as they are
            tmp_dir = Path(tempfile.mkdtemp(prefix="bp-add-node-check-"))
            addnode_mod.refresh_inventory(paths, answer, node_name, cat, dest=tmp_dir)
            cmd_paths = dataclasses.replace(paths, etc=tmp_dir)
            secrets = paths.etc / "ansible-secrets.yml"
            if secrets.is_file():
                extra["bp_join_secrets_file"] = str(secrets)
        else:
            # pending first: a crash between the writes must not leave the new answer without a retry marker
            addnode_mod.add_pending(paths, targets)
            addnode_mod.refresh_inventory(paths, answer, node_name, cat)
        cmd = runner_mod.playbook_command(
            cmd_paths, "add-node.yml", force=force, check=args.check, debug=args.debug, extra_vars=extra
        )
        env = runner_mod.playbook_env(paths, "add-node", started=started_iso, check=args.check)
        rc = runner_mod.run_playbook(cmd, env, paths.ansible_dir)
        code = _finish(
            paths,
            "add-node",
            rc,
            started_iso,
            started_ts,
            check=args.check,
            default_hint="로그를 확인해 원인을 고친 뒤 같은 'bp-cluster-join --add-node'를 다시 실행하세요.",
        )
        if code in (EXIT_OK, EXIT_OPERATOR) and not args.check:
            addnode_mod.mark_done(paths, targets)  # 7 (operator check) is also finished for the joined servers
        return code
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        return _unexpected("bp-cluster-join", exc)
    finally:
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        lock.release()


def _abandon_main(args: argparse.Namespace) -> int:
    """bp-cluster-join --abandon-add-node NAME: drop an unfinished add-node target from the controller files (D-80)."""
    name = args.abandon_add_node
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", name) or len(name) > 63:
        return _usage_error(f"--abandon-add-node 이름이 올바르지 않습니다: {name}", "hosts[].name을 쓰세요.")
    paths = runner_mod.Paths()
    if args.etc_dir:
        paths.etc = Path(args.etc_dir)
    node_name = runner_mod.read_node_name(paths)
    if node_name is None or not (paths.etc / "answer.yaml").is_file():
        err = BpError(
            EXIT_NO_INPUT,
            f"{paths.etc}에서 컨트롤러의 answer.yaml 또는 노드 이름을 읽지 못했습니다.",
            "증설을 시작한 컨트롤러에서 실행하세요.",
        )
        sys.stderr.write(err.format() + "\n")
        return EXIT_NO_INPUT
    lock = runner_mod.Lock(paths.lock)
    if not lock.acquire():
        sys.stderr.write(
            BpError(
                EXIT_LOCKED,
                f"다른 bp-deploy 작업이 실행 중입니다({paths.lock} 잠금).",
                "먼저 실행한 작업이 끝난 뒤 다시 실행하세요.",
            ).format()
            + "\n"
        )
        return EXIT_LOCKED
    try:
        finding = addnode_mod.abandon(paths, name, node_name, load_catalog())
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        return _unexpected("bp-cluster-join", exc)
    finally:
        lock.release()
    if finding is not None:
        for line in format_findings([finding]):
            sys.stderr.write(line + "\n")
        return EXIT_VALIDATION
    print(f"{name}의 증설을 포기했습니다. 컨트롤러 파일에서 뺐습니다. VM은 직접 지우세요.")
    return EXIT_OK


def cluster_join_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bp-cluster-join", description="컨트롤러에서 클러스터를 연결합니다(J00~J90). single은 --local."
    )
    parser.add_argument("--from", dest="from_step", metavar="STEP", help="이 단계부터 실행(예: --from J20)")
    parser.add_argument("--confirm", metavar="hc", help="H&C 등록을 마친 뒤 J80, J90 실행(--confirm hc)")
    parser.add_argument("--local", action="store_true", help="single 모드: 이 VM에서 J20, J40, J50, J60, J70만 실행")
    parser.add_argument("--cluster", metavar="NAME", help="클러스터 하나만 처리(--limit cluster_<NAME>)")
    parser.add_argument(
        "--add-node",
        action="append",
        default=[],
        metavar="NAME",
        help="운영 중인 클러스터에 새 서버 증설(여러 번 지정 가능). RTP처럼 짝이 없는 역할만",
    )
    parser.add_argument(
        "--abandon-add-node",
        metavar="NAME",
        help="끝나지 않은 증설 대상을 컨트롤러 파일에서 뺌(표식이 없는 pending 서버만)",
    )
    parser.add_argument("--answer", metavar="FILE", help="--add-node: 새 서버를 넣은 응답 파일(기본: answer.yaml)")
    parser.add_argument("--image-release", metavar="FILE", help="--add-node: 새 이미지의 릴리스 파일(V-32)")
    parser.add_argument("--placement", metavar="FILE", help="--add-node: 호스트명 -> 물리 호스트 YAML(V-31 경고)")
    parser.add_argument(
        "--force", action="append", default=[], metavar="STEP", help="되돌리기 어려운 단계 허용(예: J10)"
    )
    parser.add_argument("--check", action="store_true", help="실제 변경 없이 바뀔 내용만 보기(--check --diff)")
    parser.add_argument("--debug", action="store_true", help="ansible-playbook을 -vv로 실행")
    parser.add_argument("--etc-dir", default=None, help=argparse.SUPPRESS)
    args = _parse(parser, argv)

    force = _split_steps(args.force)
    if _bad_steps(force, runner_mod.JOIN_STEPS):
        return _usage_error(
            "--force에 알 수 없는 단계가 있습니다.", "되돌리기 어려운 단계 ID를 지정하세요(예: --force J10)."
        )
    if args.confirm is not None and args.confirm != "hc":
        return _usage_error(f"--confirm 값이 올바르지 않습니다: {args.confirm}", "'--confirm hc'만 쓸 수 있습니다.")
    from_step = args.from_step.upper() if args.from_step else None
    if from_step is not None and from_step not in runner_mod.JOIN_STEPS:
        return _usage_error(f"알 수 없는 단계입니다: {from_step}", "J00 ~ J90 중에서 지정하세요(예: --from J20).")
    if args.confirm and from_step:
        return _usage_error("--from과 --confirm은 함께 쓸 수 없습니다.", "하나만 지정하세요.")
    if args.cluster is not None and not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", args.cluster):
        return _usage_error(
            "--cluster 이름이 올바르지 않습니다.", "응답 파일 clusters[].name과 같은 소문자 이름을 쓰세요."
        )

    if args.abandon_add_node:
        if args.add_node or args.confirm or from_step or args.local or args.cluster or args.check:
            return _usage_error("--abandon-add-node는 다른 옵션과 함께 쓸 수 없습니다.", "포기만 따로 실행하세요.")
        return _abandon_main(args)
    if args.add_node:
        if args.confirm or from_step or args.local or args.cluster:
            return _usage_error(
                "--add-node는 --from, --confirm, --local, --cluster와 함께 쓸 수 없습니다.", "증설만 따로 실행하세요."
            )
        return _add_node_main(args, force)
    if args.answer or args.image_release or args.placement:
        return _usage_error("--answer, --image-release, --placement는 --add-node 전용입니다.", "옵션을 확인하세요.")

    if args.confirm:
        tags = list(runner_mod.JOIN_CONFIRM)
    elif args.local:
        # single mode: cut JOIN_LOCAL at --from (a step outside the list starts at the next local step)
        order = runner_mod.JOIN_STEPS
        start = order.index(from_step) if from_step else -1
        tags = [t for t in runner_mod.JOIN_LOCAL if order.index(t) >= start]
        if not tags:
            return _usage_error(
                f"--local에서는 {from_step} 뒤에 실행할 단계가 없습니다.",
                "J80, J90은 H&C 등록 후 'bp-cluster-join --local --confirm hc'로 실행하세요.",
            )
    elif from_step:
        order = runner_mod.JOIN_STEPS
        end = order.index("J70") + 1 if order.index(from_step) <= order.index("J70") else len(order)
        tags = order[order.index(from_step) : end]
    else:
        tags = list(runner_mod.JOIN_BEFORE_CONFIRM)

    paths = runner_mod.Paths()
    if args.etc_dir:
        paths.etc = Path(args.etc_dir)
    if not paths.inventory.is_file():
        sys.stderr.write(
            BpError(
                EXIT_NO_INPUT,
                f"inventory({paths.inventory})가 없습니다. 이 VM에서 first-boot가 끝나지 않았습니다.",
                "'bp-status'로 first-boot 상태를 확인하고, 끝난 뒤 다시 실행하세요.",
            ).format()
            + "\n"
        )
        return EXIT_NO_INPUT
    if args.cluster is not None:
        own = _inventory_clusters(paths.inventory)
        if own and args.cluster not in own:
            return _usage_error(
                f"inventory에 클러스터 '{args.cluster}'가 없습니다(있는 클러스터: {', '.join(own) or '-'}).",
                "클러스터마다 그 클러스터의 컨트롤러에서 따로 실행합니다. 이름을 확인하세요.",
            )
    lock = runner_mod.Lock(paths.lock)
    if not lock.acquire():
        sys.stderr.write(
            BpError(
                EXIT_LOCKED,
                f"다른 bp-deploy 작업이 실행 중입니다({paths.lock} 잠금).",
                "먼저 실행한 작업이 끝난 뒤 다시 실행하세요. 'bp-status'로 진행 상황을 볼 수 있습니다.",
            ).format()
            + "\n"
        )
        return EXIT_LOCKED
    try:
        if args.local and not args.confirm and not from_step:
            # D-50: do not restart BP on every reboot once J70 is waiting or J90 is done
            # (an explicit --from is a deliberate retry and skips this guard)
            states = runner_mod.read_states(paths.state_dir)
            by_step = {s.get("step"): s.get("status") for s in states}
            if by_step.get("J90") == "done":
                sys.stderr.write("J90까지 이미 끝나서 다시 실행하지 않습니다.\n")
                return 0
            if by_step.get("J70") == "waiting_operator":
                sys.stderr.write(
                    "J70에서 H&C 등록을 기다리는 중이라 다시 실행하지 않습니다. "
                    "등록 후 'bp-cluster-join --local --confirm hc'를 실행하세요.\n"
                )
                return EXIT_OPERATOR
        if args.confirm or (from_step in runner_mod.JOIN_CONFIRM):
            j70 = runner_mod.read_states(paths.state_dir)
            status = next((s.get("status") for s in j70 if s.get("step") == "J70"), None)
            if status not in ("waiting_operator", "done"):
                sys.stderr.write(
                    BpError(
                        EXIT_STEP_FAILED,
                        "J70(H&C 체크리스트)이 아직 끝나지 않았습니다.",
                        "먼저 'bp-cluster-join'을 실행해 J70에서 멈춘 뒤, H&C 등록을 마치고 --confirm hc를 쓰세요.",
                        step="J80",
                    ).format()
                    + "\n"
                )
                return EXIT_STEP_FAILED
        started_iso, started_ts = runner_mod.now_iso(), time.time()
        cmd = runner_mod.playbook_command(
            paths,
            "cluster-join.yml",
            tags=tags,
            force=force,
            check=args.check,
            debug=args.debug,
            local=args.local,
            limit=f"cluster_{args.cluster}" if args.cluster else None,
        )
        env = runner_mod.playbook_env(paths, "cluster-join", started=started_iso, check=args.check)
        rc = runner_mod.run_playbook(cmd, env, paths.ansible_dir)
        return _finish(
            paths,
            "cluster-join",
            rc,
            started_iso,
            started_ts,
            check=args.check,
            default_hint="로그를 확인해 원인을 고친 뒤 'bp-cluster-join --from <단계>'를 실행하세요.",
        )
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        return _unexpected("bp-cluster-join", exc)
    finally:
        lock.release()


# ---------------------------------------------------------------- bp-deploy (admin commands)


def _record_release(args: argparse.Namespace, run: Any) -> int:
    etc = Path(args.etc_dir or os.environ.get("BP_ETC_DIR", DEFAULT_ETC_DIR))
    release_file = Path(args.cluster_release_file) if args.cluster_release_file else etc / "cluster-release.json"
    previous = release_mod.read_cluster_release(release_file) or {}
    try:
        gv = yaml.safe_load((etc / "group_vars" / "all.yml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        gv = {}
    site_name = gv.get("bp_site_name") or previous.get("site_name")
    cluster_name = gv.get("bp_cluster_name") or previous.get("cluster_name")
    if not site_name or not cluster_name:
        raise BpError(
            EXIT_NO_INPUT,
            f"클러스터 이름과 사이트 이름을 알 수 없습니다({etc / 'group_vars' / 'all.yml'}이 없습니다).",
            "first-boot가 끝난 컨트롤러에서 실행하세요.",
        )
    image = release_mod.read_image_release(args.image_release_file or release_mod.IMAGE_RELEASE_FILE)
    version = args.bp_version
    if not version:
        rc, out = run(["rpm", "-q", "--qf", "%{VERSION}", inputs_mod.BP_RPM])
        version = out.strip() if rc == 0 and out.strip() else (image or {}).get("bp_version")
    if not version:
        raise BpError(
            EXIT_NO_INPUT,
            "BP 버전을 알 수 없습니다(servicepattern-core RPM과 이미지 릴리스 파일이 없습니다).",
            "--bp-version으로 업그레이드한 버전을 직접 지정하세요.",
        )
    if image is not None and image.get("bp_version") != version:
        image = {"image_name": args.image_name or "", "build": "", "os_release": (image or {}).get("os_release", "")}
    elif args.image_name and image is not None:
        image = dict(image, image_name=args.image_name)
    doc, changed = release_mod.record_release(
        release_file,
        cluster_name=str(cluster_name),
        site_name=str(site_name),
        bp_version=str(version),
        image=image,
        recorded_by="record-release",
    )
    verb = "기록했습니다" if changed else "이미 같은 값이라 바꾸지 않았습니다"
    print(f"cluster-release.json {verb}: 클러스터 {doc['cluster_name']}, BP 버전 {doc['bp_version']} ({release_file})")
    return EXIT_OK


def _release_check(args: argparse.Namespace) -> int:
    etc = Path(args.etc_dir or os.environ.get("BP_ETC_DIR", DEFAULT_ETC_DIR))
    release_file = Path(args.cluster_release_file) if args.cluster_release_file else etc / "cluster-release.json"
    findings = release_mod.check_image_release(
        release_mod.read_cluster_release(release_file), release_mod.read_image_release(args.image_release_file)
    )
    for line in format_findings(findings):
        print(line)
    if has_errors(findings):
        return EXIT_VALIDATION
    print("V-32 통과: 증설 이미지의 BP 버전이 클러스터와 같습니다.")
    return EXIT_OK


def deploy_main(argv: list[str] | None = None, *, runner: Any = None) -> int:
    """bin/bp-deploy: record-release, release-check (purge-secrets and install-cert are not implemented yet)."""
    parser = argparse.ArgumentParser(prog="bp-deploy", description="bp-deploy 관리 명령")
    sub = parser.add_subparsers(dest="command", metavar="<명령>")
    rec = sub.add_parser("record-release", help="업그레이드 뒤 cluster-release.json을 새 버전으로 갱신")
    rec.add_argument("--bp-version", help="기록할 BP 버전(기본: 설치된 servicepattern-core RPM)")
    rec.add_argument("--image-name", help="기록할 이미지 이름(기본: /etc/bp-image-release)")
    rec.add_argument("--image-release-file", help="이미지 릴리스 파일(기본: /etc/bp-image-release)")
    rec.add_argument("--cluster-release-file", help="cluster-release.json 위치(기본: /etc/bp-deploy/)")
    rec.add_argument("--etc-dir", default=None, help=argparse.SUPPRESS)
    chk = sub.add_parser("release-check", help="이미지 릴리스 파일을 cluster-release.json과 비교(V-32)")
    chk.add_argument("--image-release-file", required=True, help="증설할 이미지의 bp-image-release 파일")
    chk.add_argument("--cluster-release-file", help="cluster-release.json 위치(기본: /etc/bp-deploy/)")
    chk.add_argument("--etc-dir", default=None, help=argparse.SUPPRESS)
    for name in ("purge-secrets", "install-cert"):
        sub.add_parser(name, help="아직 구현되지 않았습니다")
    args = _parse(parser, argv)
    try:
        if args.command == "record-release":
            return _record_release(args, runner or inputs_mod.default_runner)
        if args.command == "release-check":
            return _release_check(args)
        if args.command in ("purge-secrets", "install-cert"):
            sys.stderr.write(
                BpError(
                    EXIT_NO_INPUT,
                    f"'{args.command}'은(는) 이 버전에서 아직 지원하지 않습니다.",
                    "다음 버전을 기다리세요.",
                ).format()
                + "\n"
            )
            return EXIT_NO_INPUT
        parser.print_usage(sys.stderr)
        return EXIT_NO_INPUT
    except BpError as exc:
        sys.stderr.write(exc.format() + "\n")
        return exc.code
    except Exception as exc:  # noqa: BLE001 - entry point maps everything to exit code 4
        return _unexpected("bp-deploy", exc)


def status_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bp-status", description="단계별 상태와 로그 위치를 보여 줍니다.")
    parser.add_argument("--json", action="store_true", help="배포 관리자용 JSON(state.md 3절)")
    parser.add_argument("--etc-dir", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--var-dir", default=None, help=argparse.SUPPRESS)
    args = _parse(parser, argv)
    paths = runner_mod.Paths()
    if args.etc_dir:
        paths.etc = Path(args.etc_dir)
    if args.var_dir:
        paths.var = Path(args.var_dir)
    try:
        doc = status_mod.collect(paths)
    except Exception as exc:  # noqa: BLE001
        return _unexpected("bp-status", exc)
    if args.json:
        sys.stdout.write(json.dumps(status_mod.public(doc), ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(status_mod.render(doc) + "\n")
    return EXIT_OK
