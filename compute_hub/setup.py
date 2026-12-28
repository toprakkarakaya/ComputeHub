"""Settings, password and certificate of an endpoint. Runs once before the endpoint starts: ./endpoint.sh"""
import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path

from . import rules

DATA = Path("/data")
SCRYPT = {"n": 1 << 15, "r": 8, "p": 1, "maxmem": 64 << 20}
SHORTEST = 12


def make_hash(password):
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": hashlib.scrypt(password.encode(), salt=salt, **SCRYPT).hex()}


def check(password, stored):
    found = hashlib.scrypt(password.encode(), salt=bytes.fromhex(stored["salt"]), **SCRYPT)
    return secrets.compare_digest(found, bytes.fromhex(stored["hash"]))


def ask():
    if not sys.stdin.isatty():
        password = sys.stdin.readline().rstrip("\n")
        if len(password) < SHORTEST:
            sys.exit(f"The password needs at least {SHORTEST} characters.")
        return password
    while True:
        password = getpass.getpass(f"New password for this endpoint (at least {SHORTEST} characters): ")
        if len(password) < SHORTEST:
            print("Too short.")
        elif getpass.getpass("Again: ") != password:
            print("These were not the same.")
        else:
            return password


def fingerprint():
    out = subprocess.run(["openssl", "x509", "-in", DATA / "cert.pem", "-noout", "-fingerprint", "-sha256"], capture_output=True, text=True, check=True)
    digits = out.stdout.split("=")[1].strip().replace(":", "").lower()
    return " ".join(digits[i:i + 4] for i in range(0, 64, 4))


def main(argv):
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="endpoint.sh", description="Settings stay until you change them.")
    p.add_argument("--name", help="how the hub calls this computer (default: its own name)")
    p.add_argument("--listen", help="address to listen on (default: 0.0.0.0, the whole network)")
    p.add_argument("--port", type=int, help="default: 8471")
    p.add_argument("--cpus", type=int, help="threads for all jobs together (default: all but 2)")
    p.add_argument("--memory", type=rules.parse_size, help="memory for all jobs together, like 4g (default: all, minus what stays free)")
    p.add_argument("--keep-free", type=rules.parse_size, help="memory that stays free (default: 2g)")
    p.add_argument("--rpc", metavar="UNIT", help='llama.cpp RPC service of your user, like llama-rpc.service ("" = none)')
    p.add_argument("--uid", type=int, help=argparse.SUPPRESS)
    p.add_argument("--own-name", help=argparse.SUPPRESS)
    p.add_argument("--password", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    path = DATA / "config.json"
    if a.show:
        if not path.exists():
            sys.exit("This endpoint has not been set up yet.")
        c = json.loads(path.read_text())
        return print(c["listen"], c["port"], c["instance"], fingerprint())
    c = json.loads(path.read_text()) if path.exists() else {
        "instance": secrets.token_hex(6), "name": a.own_name, "listen": "0.0.0.0", "port": 8471, "cpus": None, "memory": None,
        "keep_free": 2 * rules.GB, "rpc": None, "uid": a.uid, "password": None}
    for key in ("name", "listen", "port", "cpus", "memory", "keep_free", "rpc"):
        if (value := getattr(a, key)) is not None:
            c[key] = value
    if a.rpc is not None:
        c["uid"] = a.uid
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,40}", c["name"] or ""):
        p.error("a name has letters, digits, dots, dashes and underscores: --name NAME")
    if c["rpc"] and not re.fullmatch(r"[A-Za-z0-9][\w@.:-]*\.service", c["rpc"]):
        p.error("--rpc needs the name of a systemd service, like llama-rpc.service")
    if c["cpus"] is not None and c["cpus"] < 1:
        p.error("--cpus must be at least 1")
    if a.password or not c["password"]:
        c["password"] = make_hash(ask())
    if not (DATA / "cert.pem").exists():
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "36500",
                        "-subj", "/CN=compute-hub", "-keyout", DATA / "key.pem", "-out", DATA / "cert.pem"], check=True, capture_output=True)
    new = path.with_suffix(".new")
    new.write_text(json.dumps(c))
    new.replace(path)
