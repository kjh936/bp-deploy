#!/usr/bin/python3
"""Molecule stand-in for redis-server, redis-sentinel and redis-cli (RESP subset).

  fake-redis.py server PORT CONF [sentinel]   a server that reads CONF and keeps CONFIG in memory
  fake-redis.py cli [--user U] [-p PORT] [-h HOST] [--no-auth-warning] [-x] COMMAND...   (REDISCLI_AUTH = password;
                                                       -x appends all of stdin as the last argument)
"""
import os
import socket
import socketserver
import sys


def enc(args):
    out = b"*%d\r\n" % len(args)
    for a in args:
        a = a.encode()
        out += b"$%d\r\n%s\r\n" % (len(a), a)
    return out


def read_reply(f):
    line = f.readline().rstrip(b"\r\n")
    kind, rest = line[:1], line[1:]
    if kind in (b"+", b"-"):
        return ("ERR " if kind == b"-" else "") + rest.decode()
    if kind == b"$":
        n = int(rest)
        if n < 0:
            return ""
        data = f.read(n + 2)[:-2]
        return data.decode()
    if kind == b"*":
        return [read_reply(f) for _ in range(int(rest))]
    return rest.decode()


def cli(argv):
    user, port, host, rest, last_from_stdin = "default", 6379, "127.0.0.1", [], False
    i = 0
    while i < len(argv):
        if argv[i] == "--user":
            user, i = argv[i + 1], i + 2
        elif argv[i] == "-p":
            port, i = int(argv[i + 1]), i + 2
        elif argv[i] == "-h":
            host, i = argv[i + 1], i + 2
        elif argv[i] == "--no-auth-warning":
            i += 1
        elif argv[i] == "-x":
            last_from_stdin, i = True, i + 1
        else:
            rest, i = argv[i:], len(argv)
    if last_from_stdin:
        rest = rest + [sys.stdin.read()]
    conn = socket.create_connection((host, port), timeout=5)
    f = conn.makefile("rwb")
    password = os.environ.get("REDISCLI_AUTH")
    if password is not None:
        f.write(enc(["AUTH", user, password]))
        f.flush()
        reply = read_reply(f)
        if str(reply).startswith("ERR"):
            sys.stderr.write(f"{reply}\n")
            return 1
    f.write(enc(rest))
    f.flush()
    reply = read_reply(f)
    if isinstance(reply, list):
        print("\n".join(str(x) for x in reply))
    else:
        print(reply)
    return 1 if str(reply).startswith("ERR") else 0


class Handler(socketserver.StreamRequestHandler):
    def read_cmd(self):
        line = self.rfile.readline()
        if not line:
            return None
        n = int(line[1:])
        args = []
        for _ in range(n):
            size = int(self.rfile.readline()[1:])
            args.append(self.rfile.read(size + 2)[:-2].decode())
        return args

    def send(self, data):
        self.wfile.write(data)
        self.wfile.flush()

    def bulk(self, text):
        data = text.encode()
        return b"$%d\r\n%s\r\n" % (len(data), data)

    def handle(self):
        srv = self.server
        authed = not srv.users
        while True:
            cmd = self.read_cmd()
            if cmd is None:
                return
            name = cmd[0].upper()
            if name == "AUTH":
                if srv.users.get(cmd[1]) == cmd[2]:
                    authed = True
                    self.send(b"+OK\r\n")
                else:
                    self.send(b"-WRONGPASS invalid username-password pair\r\n")
                continue
            if not authed:
                self.send(b"-NOAUTH Authentication required.\r\n")
                continue
            sub = cmd[1].upper() if len(cmd) > 1 else ""
            if name == "PING":
                self.send(b"+PONG\r\n")
            elif name == "CONFIG" and sub == "GET":
                value = srv.config.get(cmd[2])
                self.send(enc([cmd[2], value]) if value is not None else b"*0\r\n")
            elif name == "CONFIG" and sub == "SET":
                srv.config[cmd[2]] = cmd[3]
                self.send(b"+OK\r\n")
            elif name == "CONFIG" and sub == "REWRITE":
                self.send(b"+OK\r\n")
            elif name == "SENTINEL" and sub == "CONFIG" and cmd[2].upper() == "GET":
                value = srv.config.get(cmd[3])
                self.send(enc([cmd[3], value]) if value is not None else b"*0\r\n")
            elif name == "SENTINEL" and sub == "CONFIG" and cmd[2].upper() == "SET":
                srv.config[cmd[3]] = cmd[4]
                self.send(b"+OK\r\n")
            elif name == "SENTINEL" and sub == "MASTER":
                self.send(enc(["name", srv.config.get("master-name", ""), "quorum", srv.config.get("quorum", "0")]))
            elif name == "SENTINEL" and sub == "SET":
                srv.config[cmd[3]] = cmd[4]
                if cmd[3] == "quorum":
                    srv.config["quorum"] = cmd[4]
                self.send(b"+OK\r\n")
            elif name == "SENTINEL" and sub == "FLUSHCONFIG":
                self.send(b"+OK\r\n")
            else:
                self.send(b"-ERR unknown command\r\n")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(port, conf, sentinel):
    config, users = {}, {}
    acl = None
    with open(conf) as handle:
        for line in handle:
            parts = line.split()
            if not parts or parts[0].startswith("#"):
                continue
            if parts[0] == "aclfile":
                acl = parts[1]
            elif parts[0] == "sentinel" and len(parts) > 2:
                if parts[1] == "monitor":
                    config["master-name"], config["quorum"] = parts[2], parts[5]
                elif parts[1] in ("auth-user", "auth-pass"):
                    config[parts[1] + "-" + parts[2]] = parts[3]
                else:
                    config[parts[1]] = parts[2]
            elif len(parts) > 1:
                config[parts[0]] = " ".join(parts[1:])
    if acl:
        with open(acl) as handle:
            for line in handle:
                parts = line.split()
                if parts and parts[0] == "user" and "on" in parts:
                    users[parts[1]] = [p[1:] for p in parts if p.startswith(">")][0]
    srv = Server(("0.0.0.0", port), Handler)
    srv.config, srv.users = config, users
    srv.serve_forever()


if __name__ == "__main__":
    if sys.argv[1] == "server":
        serve(int(sys.argv[2]), sys.argv[3], len(sys.argv) > 4)
    else:
        sys.exit(cli(sys.argv[2:]))
