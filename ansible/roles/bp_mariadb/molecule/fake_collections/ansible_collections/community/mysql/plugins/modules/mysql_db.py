#!/usr/bin/python
from __future__ import annotations

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.community.mysql.plugins.module_utils import fakedb

DOCUMENTATION = "module: mysql_db\nshort_description: molecule fake\n"


def main():
    spec = dict(fakedb.COMMON_ARGS)
    spec.update(name=dict(type="list", elements="str", required=True),
                state=dict(type="str", default="present", choices=["present", "absent", "import"]),
                target=dict(type="path"))
    module = AnsibleModule(argument_spec=spec, supports_check_mode=False)
    state = fakedb.load()
    fakedb.login_ok(module, state)
    changed = False
    for name in module.params["name"]:
        if module.params["state"] == "absent" and name in state["dbs"]:
            state["dbs"].remove(name)
            changed = True
        elif module.params["state"] == "present" and name not in state["dbs"]:
            state["dbs"].append(name)
            changed = True
        elif module.params["state"] == "import":
            state["tz"] = 600
            changed = True
    if changed:
        fakedb.save(state)
    module.exit_json(changed=changed)


if __name__ == "__main__":
    main()
