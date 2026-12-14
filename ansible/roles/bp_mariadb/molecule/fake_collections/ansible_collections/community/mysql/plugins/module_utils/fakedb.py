"""Molecule stand-in for MariaDB: a JSON file holds users, databases and the time zone table count."""
from __future__ import annotations

import json
import os
import re

STATE = "/var/lib/fake-mysql.json"
CNF = "/etc/my.cnf.d/server.cnf"
COMMON_ARGS = dict(
    login_user=dict(type="str"),
    login_password=dict(type="str", no_log=True),
    login_host=dict(type="str"),
    login_port=dict(type="int"),
    login_unix_socket=dict(type="str"),
    column_case_sensitive=dict(type="bool"),
)


def load():
    if os.path.exists(STATE):
        with open(STATE) as handle:
            return json.load(handle)
    # root starts without a password (implicit admin), like a fresh mariadb-install-db
    return {"users": {"root": {"password": None, "priv": "*.*:ALL,GRANT"}, "": {"password": None, "priv": ""}},
            "dbs": ["mysql", "test"], "tz": 0}


def save(state):
    with open(STATE, "w") as handle:
        json.dump(state, handle)


def server_id():
    with open(CNF) as handle:
        match = re.search(r"^server-id\s*=\s*(\d+)", handle.read(), re.M)
    return int(match.group(1)) if match else 0


def login_ok(module, state, implicit=False):
    """Mimic the server: a user must exist and the password must match."""
    user = module.params.get("login_user") or "root"
    password = module.params.get("login_password")
    entry = state["users"].get(user)
    if entry is None:
        module.fail_json(msg=f"Access denied for user '{user}' (unknown user)")
    if entry["password"] is None and implicit:
        return
    if entry["password"] != password:
        used = "YES" if password else "NO"
        module.fail_json(msg=f"Access denied for user '{user}' (using password: {used})")
