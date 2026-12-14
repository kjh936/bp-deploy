#!/usr/bin/python
from __future__ import annotations

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.community.mysql.plugins.module_utils import fakedb

DOCUMENTATION = "module: mysql_user\nshort_description: molecule fake\n"


def main():
    spec = dict(fakedb.COMMON_ARGS)
    spec.update(name=dict(type="str", required=True), host=dict(type="str", default="localhost"),
                host_all=dict(type="bool", default=False), password=dict(type="str", no_log=True),
                priv=dict(type="raw"), state=dict(type="str", default="present", choices=["present", "absent"]),
                check_implicit_admin=dict(type="bool", default=False))
    module = AnsibleModule(argument_spec=spec, supports_check_mode=False)
    state = fakedb.load()
    # first run: root has no password yet and the implicit admin login is allowed
    implicit = module.params["check_implicit_admin"] or state["users"]["root"]["password"] is None
    fakedb.login_ok(module, state, implicit=implicit)
    name, changed = module.params["name"], False
    if module.params["state"] == "absent":
        if name in state["users"]:
            del state["users"][name]
            changed = True
    else:
        old_priv = state["users"].get(name, {}).get("priv", "")
        want = {"password": module.params["password"], "priv": module.params["priv"] or old_priv}
        if state["users"].get(name) != want:
            state["users"][name] = want
            changed = True
    if changed:
        fakedb.save(state)
    module.exit_json(changed=changed)


if __name__ == "__main__":
    main()
