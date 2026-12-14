#!/usr/bin/python
from __future__ import annotations

import re

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.community.mysql.plugins.module_utils import fakedb

DOCUMENTATION = "module: mysql_query\nshort_description: molecule fake\n"


def main():
    spec = dict(fakedb.COMMON_ARGS)
    spec.update(query=dict(type="raw", required=True), positional_args=dict(type="list"), named_args=dict(type="dict"),
                single_transaction=dict(type="bool", default=False))
    module = AnsibleModule(argument_spec=spec, supports_check_mode=False)
    state = fakedb.load()
    fakedb.login_ok(module, state)
    query = module.params["query"]
    query = query if isinstance(query, str) else " ".join(query)
    if re.match(r"SELECT @@server_id AS (\w+)", query):
        alias = re.match(r"SELECT @@server_id AS (\w+)", query).group(1)
        rows = [{alias: fakedb.server_id()}]
    elif "information_schema.tables" in query:
        rows = [{"n": state.get("sp_tables", 0)}]
    elif "time_zone_name" in query:
        rows = [{"n": state["tz"]}]
    else:
        module.fail_json(msg=f"fake mysql_query: unsupported query {query!r}")
    module.exit_json(changed=False, query_result=[rows], rowcount=[1])


if __name__ == "__main__":
    main()
