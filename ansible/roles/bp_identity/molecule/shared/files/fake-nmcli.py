#!/usr/bin/python3
"""Molecule stand-in for nmcli: keeps connection profiles in a JSON file."""
import json
import os
import sys

STATE = "/var/lib/fake-nmcli.json"
args = sys.argv[1:]
db = json.load(open(STATE)) if os.path.exists(STATE) else {}


def save():
    json.dump(db, open(STATE, "w"))


def pairs(items):
    return {items[i]: items[i + 1] for i in range(0, len(items) - 1, 2)}


if args[:2] == ["-t", "-f"] and "device" in args:
    print("lo:loopback\neth0:ethernet")
elif args[:2] == ["-t", "-f"] and "show" in args:
    name = args[args.index("show") + 1]
    if name not in db:
        sys.stderr.write(f"Error: {name} - no such connection profile.\n")
        sys.exit(10)
    for f in args[2].split(","):
        print("{}:{}".format(f, db[name].get(f, "")))
elif args[:2] == ["connection", "add"]:
    kv = pairs(args[2:])
    db[kv["con-name"]] = {k: v for k, v in kv.items() if "." in k}
    save()
elif args[:2] == ["connection", "modify"]:
    db[args[2]].update(pairs(args[3:]))
    save()
elif args[:2] == ["connection", "up"]:
    pass
else:
    sys.stderr.write(f"fake nmcli: unsupported {args!r}\n")
    sys.exit(2)
