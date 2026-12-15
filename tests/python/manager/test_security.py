"""T-22 basis: another PC or a foreign page cannot call the API."""

from fastapi.testclient import TestClient

from .conftest import PORT, TOKEN


def bare(app, host=None, **headers) -> TestClient:
    return TestClient(app, base_url=f"http://{host or f'127.0.0.1:{PORT}'}", headers=headers)


def test_api_without_token_is_401(app):
    r = bare(app).get("/api/app")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "bad_token"


def test_api_with_wrong_token_is_401(app):
    assert bare(app, **{"X-BP-Token": "nope"}).get("/api/app").status_code == 401


def test_token_in_query_is_not_accepted(app):
    assert bare(app).get(f"/api/app?token={TOKEN}").status_code == 401


def test_good_token_ok(client):
    r = client.get("/api/app")
    assert r.status_code == 200
    assert r.json()["project_open"] is False


def test_foreign_host_is_403_even_with_token(app):
    for host in ("192.168.0.9:8765", "evil.example:8765", "127.0.0.1:9999", "127.0.0.1"):
        r = bare(app, host=host, **{"X-BP-Token": TOKEN}).get("/api/app")
        assert r.status_code == 403, host
        assert r.json()["error"]["code"] == "bad_host"


def test_localhost_host_ok(app):
    assert bare(app, host=f"localhost:{PORT}", **{"X-BP-Token": TOKEN}).get("/api/app").status_code == 200


def test_foreign_origin_is_403(app):
    for origin in ("http://evil.example", "null", "http://127.0.0.1:1", "https://127.0.0.1:8765"):
        r = bare(app, Origin=origin, **{"X-BP-Token": TOKEN}).get("/api/app")
        assert r.status_code == 403, origin
        assert r.json()["error"]["code"] == "bad_origin"


def test_same_origin_ok(app):
    assert bare(app, Origin=f"http://127.0.0.1:{PORT}", **{"X-BP-Token": TOKEN}).get("/api/app").status_code == 200


def test_post_without_token_changes_nothing(app, tmp_path):
    r = bare(app).post("/api/projects", json={"name": "x", "folder": str(tmp_path)})
    assert r.status_code == 401
    assert not list(tmp_path.glob("*.bpproj"))


def test_every_api_route_requires_token(app):
    from manager import api

    routers = [getattr(api, n).router for n in dir(api) if hasattr(getattr(api, n), "router")]
    paths = {(m, r.path) for rt in routers for r in rt.routes for m in r.methods}
    assert len(paths) > 40
    c = bare(app)
    for method, path in paths:
        url = path.replace("{", "").replace("}", "")
        assert c.request(method, url).status_code == 401, (method, path)


def test_static_needs_no_token_but_checks_host(app):
    assert bare(app).get("/").status_code == 200
    assert bare(app).get("/static/app.js").status_code == 200
    assert bare(app, host="evil.example:8765").get("/").status_code == 403


def test_no_api_docs(client):
    for p in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(p).status_code == 404


def test_errors_use_contract_format(client):
    r = client.get("/api/nothing")
    assert r.status_code == 404
    assert set(r.json()["error"]) == {"code", "message", "hint"}
    r = client.post("/api/projects", json={"name": 1})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "bad_request"


def test_bad_request_does_not_echo_values(client):
    r = client.post(
        "/api/hypervisors", json={"kind": "kvm", "address": ["x"], "username": "u", "password": "SeCrEt-123"}
    )
    assert r.status_code in (400, 409)
    assert "SeCrEt-123" not in r.text
