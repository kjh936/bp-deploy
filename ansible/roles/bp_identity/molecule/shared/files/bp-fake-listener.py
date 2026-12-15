#!/usr/bin/python3
"""Molecule stand-in for a daemon: accepts TCP connections on one port and closes them."""
import socket
import sys

srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", int(sys.argv[1])))
srv.listen(16)
while True:
    conn, _ = srv.accept()
    conn.close()
