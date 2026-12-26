#!/usr/bin/env python3
"""Utility to generate scrypt-hashed PINs, admin password entries, and strong secrets."""
import argparse
import json
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from security import hash_pin, pw_hash  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="Generate hashed PINs, admin JSON entries, and secrets.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_pin = sub.add_parser("pin", help="Generate a scrypt-hashed staff PIN")
    p_pin.add_argument("pin", help="Raw PIN value (4-32 characters)")

    p_adm = sub.add_parser("admin", help="Generate an ATT_ADMINS_JSON entry")
    p_adm.add_argument("username", help="Admin login username")
    p_adm.add_argument("password", help="Admin password")
    p_adm.add_argument("--name", default="", help="Display name")
    p_adm.add_argument("--role", choices=("admin", "viewer"), default="admin")

    p_sec = sub.add_parser("secret", help="Generate a strong random secret (for ATT_SESSION_SECRET / ATT_QR_SECRET / admin_key)")
    p_sec.add_argument("--bytes", type=int, default=32)

    args = parser.parse_args()
    if args.cmd == "pin":
        print(hash_pin(args.pin))
    elif args.cmd == "admin":
        salt = secrets.token_hex(16)
        entry = {
            args.username.strip().lower(): {
                "name": args.name or args.username,
                "role": args.role,
                "salt": salt,
                "hash": pw_hash(args.password, salt),
            }
        }
        print(json.dumps(entry, ensure_ascii=False, indent=2))
    elif args.cmd == "secret":
        print(secrets.token_urlsafe(args.bytes))


if __name__ == "__main__":
    main()
