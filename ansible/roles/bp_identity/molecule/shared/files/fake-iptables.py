#!/usr/bin/python3
"""Molecule stand-in for iptables-restore / iptables: validates and stores the ruleset in a file."""
import os
import sys

STATE = "/var/lib/fake-iptables.state"
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]

if name == "iptables-restore":
    test = "--test" in args or "-t" in args
    files = [a for a in args if not a.startswith("-")]
    text = open(files[0]).read() if files else sys.stdin.read()
    lines = [x for x in text.splitlines() if x.strip() and not x.startswith("#")]
    if not lines or lines[0] != "*filter" or lines[-1] != "COMMIT":
        sys.stderr.write("iptables-restore: invalid ruleset\n")
        sys.exit(1)
    if not test:
        open(STATE, "w").write(text)
else:
    text = open(STATE).read() if os.path.exists(STATE) else ""
    for line in text.splitlines():
        if line.startswith("-A INPUT"):
            print(line)
