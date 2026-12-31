"""The account, from the command line, in prototype_1/:

    uv run python -m app.account create      asks for a username and a password
    uv run python -m app.account password    a new password, e.g. when it is forgotten; signs out all browsers
    uv run python -m app.account show        the username

There is no web page for the first: behind nginx the app cannot tell the owner from a stranger.
For scripts: --username NAME and --password-stdin. A password is never an argument, because those
end up in the shell's history and in the list of processes.
"""

import argparse
import os
import sys
from getpass import getpass

from app.config import Settings
from app.db import make_engine, make_sessionmaker, upgrade_to_head
from app.services import login


def _passwords(from_stdin: bool) -> tuple[str, str]:
    if from_stdin:
        p = sys.stdin.readline().rstrip("\r\n")
        return p, p
    return getpass(f"Password (at least {login.MIN_PASSWORD} characters): "), getpass("Password again: ")


def _wrong_user(folder) -> str | None:
    """Linux: files made by another user, such as root, could not be written by the app."""
    if not hasattr(os, "geteuid") or not folder.exists() or folder.stat().st_uid == os.geteuid():
        return None
    return f"{folder} belongs to another user. Run this as the user that runs the app."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.account", description="The account for signing in to the app.")
    sub = ap.add_subparsers(dest="what", required=True)
    create = sub.add_parser("create", help="create the account")
    create.add_argument("--username")
    change = sub.add_parser("password", help="set a new password; signs out all browsers")
    for p in (create, change):
        p.add_argument("--password-stdin", action="store_true", help="read the password from standard input")
    sub.add_parser("show", help="show the username")
    args = ap.parse_args(argv)

    settings = Settings.from_env()
    print(f"Data folder: {settings.data_dir}")
    if why := _wrong_user(settings.data_dir):
        print(why, file=sys.stderr)
        return 1
    settings.prepare()
    upgrade_to_head(settings.db_url)
    engine = make_engine(settings.db_url)
    try:
        with make_sessionmaker(engine)() as db:
            a = login.account(db)
            if args.what == "create":
                if a:
                    raise login.LoginError(f"There is already an account: {a.username}. To change its password, use: password")
                a = login.create(db, args.username or input("Username: "), *_passwords(args.password_stdin))
                print(f"The account {a.username} is ready.")
            elif a is None:
                raise login.LoginError("There is no account yet. To make one, use: create")
            elif args.what == "show":
                print(f"Username: {a.username}")
            else:
                print(f"Username: {a.username}")
                login.set_password(db, a, *_passwords(args.password_stdin))
                print("The password is changed. All phones and browsers have to sign in again.")
    except login.LoginError as e:
        print(e, file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nNothing was changed.", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
