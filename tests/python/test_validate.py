"""T-01: one passing and one failing fixture per validation rule (tests/python/fixtures/<rule>.yaml).

V-27..V-32 (stage 3) use the calls add_node, placement and release besides the plain answer call.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from bpdeploy import validate as v
from bpdeploy.model import load_catalog
from tests.python.helpers import (
    FIXTURES,
    apply_patch,
    base_secrets,
    load_example,
    resolve_placeholders,
)

CATALOG = load_catalog()
FIXTURE_FILES = sorted(FIXTURES.glob("*.yaml"))


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _cases(spec: dict, kind: str) -> list[dict]:
    return [c if c is not None else {} for c in spec[kind]]


def _run(spec: dict, case: dict) -> list[v.Finding]:
    call = spec.get("call", "answer")
    args = case.get("args", {})
    if call == "answer":
        answer = apply_patch(load_example(spec["base"]), case.get("patch"))
        secrets = None
        if case.get("secrets"):
            patch = dict(case.get("secrets_patch") or {})
            for key, val in list(patch.items()):
                if val == "__LONG__":
                    patch[key] = "a" * 82
            secrets = resolve_placeholders(apply_patch(base_secrets(), patch))
        return v.validate_answer(
            answer,
            secrets,
            CATALOG,
            node_name=case.get("node_name"),
            installed_bp_version=case.get("installed_bp_version"),
            passphrase_mode=bool(case.get("passphrase_mode")),
        )
    if call == "add_node":
        answer = apply_patch(load_example(spec["base"]), case.get("patch"))
        extra: dict = {}
        if "current_remove" in args or "current_patch" in args:
            current = apply_patch(answer, args.get("current_patch"))
            drop = set(args.get("current_remove") or [])
            for holder in [current] + list(current.get("clusters") or []):
                if isinstance(holder.get("hosts"), list):
                    holder["hosts"] = [h for h in holder["hosts"] if h["name"] not in drop]
            extra = {"current": current, "controller": args.get("controller"), "pending": args.get("pending") or ()}
        return v.validate_add_node(answer, args["targets"], CATALOG, **extra)
    if call == "placement":
        return v.validate_placement(load_example(spec["base"]), args["placement"], CATALOG)
    if call == "release":
        from bpdeploy import release

        return release.check_image_release(args.get("cluster_release"), args.get("image_release"))
    if call == "passphrase":
        return v.validate_passphrase(args["passphrase"], args["confirm"])
    if call == "fingerprints":
        return v.validate_fingerprints(args["fingerprints"])
    if call == "node_identity":
        return v.validate_node_identity(args["node"], load_example(spec["base"]))
    if call == "resources":
        return v.validate_resources(args["actual"], args["size"], CATALOG)
    if call == "avx":
        return v.check_avx(args["cpuinfo"])
    raise AssertionError(f"unknown call {call}")


def test_every_implemented_rule_has_a_fixture() -> None:
    ids = {p.stem for p in FIXTURE_FILES}
    assert set(v.IMPLEMENTED_RULES) <= ids
    assert "ENV-AVX" in ids
    assert not (ids & set(v.SKIPPED_RULES))


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_rule_passes(path: Path) -> None:
    spec = _load(path)
    for case in _cases(spec, "pass"):
        findings = _run(spec, case)
        assert spec["rule"] not in [f.rule_id for f in findings], [f.to_dict() for f in findings]
        assert not [f for f in findings if f.level == "ERROR"], [f.to_dict() for f in findings]


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.stem)
def test_rule_fails_with_expected_id(path: Path) -> None:
    spec = _load(path)
    for case in _cases(spec, "fail"):
        findings = _run(spec, case)
        hits = [f for f in findings if f.rule_id == spec["rule"]]
        assert hits, "rule {} not reported: {}".format(spec["rule"], [f.to_dict() for f in findings])
        assert all(f.level == spec["level"] for f in hits)
        for f in hits:
            assert f.path and f.message and f.hint


@pytest.mark.parametrize("name", ["single", "ha6-lab", "ha10-min"])
def test_examples_have_no_findings(name: str) -> None:
    assert v.validate_answer(load_example(name), None, CATALOG) == []


def test_all_errors_reported_at_once() -> None:
    answer = apply_patch(
        load_example("ha6-lab"),
        {"cluster.config_db.slave": "bp-db1", "hosts[1].ip": "10.0.6.21", "cluster.redis.replica": "bp-db1"},
    )
    ids = {f.rule_id for f in v.validate_answer(answer, None, CATALOG)}
    assert {"V-04", "V-07", "V-11"} <= ids


def test_unsupported_schema_stops_further_checks() -> None:
    findings = v.validate_answer({"schema_version": 99}, None, CATALOG)
    assert [f.rule_id for f in findings] == ["V-01"]


def test_non_mapping_answer() -> None:
    assert [f.rule_id for f in v.validate_answer([], None, CATALOG)] == ["V-01"]


def test_findings_to_json_format() -> None:
    answer = apply_patch(load_example("ha6-lab"), {"cluster.redis.replica": "bp-db1", "site.vip": "__delete__"})
    findings = v.validate_answer(answer, None, CATALOG)
    doc = v.findings_to_json(findings, "3fa91c0d")
    assert list(doc) == ["schema_version", "ok", "errors", "warnings", "site_fingerprint", "findings"]
    assert doc["schema_version"] == 1 and doc["ok"] is False
    assert doc["errors"] == 1 and doc["warnings"] == 1
    assert doc["site_fingerprint"] == "3fa91c0d"
    assert {f["id"] for f in doc["findings"]} == {"V-11", "V-16"}
    assert all(list(f) == ["id", "level", "path", "message", "hint"] for f in doc["findings"])
    json.dumps(doc, ensure_ascii=False)


def test_text_format() -> None:
    f = v.Finding("V-07", "ERROR", "cluster.config_db.slave", "m", "h")
    assert v.format_findings([f]) == ["ERROR V-07 cluster.config_db.slave: m", "  → h"]


def test_findings_never_contain_secret_values() -> None:
    secrets = base_secrets()
    secrets["redis"]["password"] = "Secret#Value"
    findings = v.validate_answer(load_example("ha6-lab"), resolve_placeholders(secrets), CATALOG)
    assert any(f.rule_id == "V-18" for f in findings)
    assert "Secret#Value" not in json.dumps([f.to_dict() for f in findings])


def test_v23_names_node_and_fields() -> None:
    a = load_example("ha6-lab")
    b = apply_patch(a, {"hosts[2].ip": "10.0.6.99"})
    findings = v.validate_fingerprints(
        {"bp-db1": "aaaaaaaa", "bp-db2": "aaaaaaaa", "bp-app1": "bbbbbbbb"}, {"bp-db1": a, "bp-db2": a, "bp-app1": b}
    )
    assert [f.node for f in findings] == ["bp-app1"]
    assert "hosts[2].ip" in findings[0].message


def test_v25_hostname_mismatch_and_v04_node_network() -> None:
    answer = load_example("ha6-lab")
    assert v.validate_node_network({"node_name": "bp-db1", "ip": "10.0.6.11"}, answer) == []
    bad = v.validate_node_network({"node_name": "bp-db1", "ip": "10.0.6.77", "prefix": 24}, answer)
    assert [f.rule_id for f in bad] == ["V-04"]


def test_v21_accepts_release_suffix() -> None:
    answer: Any = load_example("single")
    assert v.validate_answer(answer, None, CATALOG, installed_bp_version="5.x.y") == []


@pytest.mark.parametrize("name", ["Lab", "lab_1", "-lab", "lab-", "a" * 64, "lab.example"])
def test_v01_site_name_must_be_lowercase_rfc1123_label(name: str) -> None:
    answer = load_example("single")
    assert not [f for f in v.validate_answer(answer, None, CATALOG) if f.path == "site.name"]
    answer["site"]["name"] = name
    got = [f for f in v.validate_answer(answer, None, CATALOG) if f.path == "site.name"]
    assert [(f.rule_id, f.level) for f in got] == [("V-01", "ERROR")]
