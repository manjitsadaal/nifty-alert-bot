"""Admin command line.

    python manage.py create-user <username> --role admin|maker|checker|viewer [--name "Full Name"]
    python manage.py list-users
    python manage.py unlock <username>

Use create-user to make the first admin; after that, admins manage users in the portal.
"""
import argparse
import getpass
import sys

from app import auth, db


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("username")
    c.add_argument("--role", required=True, choices=auth.ROLES)
    c.add_argument("--name", default="")
    sub.add_parser("list-users")
    u = sub.add_parser("unlock")
    u.add_argument("username")
    args = ap.parse_args()
    db.init_db()

    if args.cmd == "create-user":
        pw = getpass.getpass("Password: ")
        if pw != getpass.getpass("Repeat password: "):
            sys.exit("Passwords do not match.")
        try:
            auth.create_user(args.username, pw, args.role, args.name)
        except Exception as e:
            sys.exit(f"Error: {e}")
        print(f"User {args.username} created ({args.role}). They must change the password at first login.")
    elif args.cmd == "list-users":
        with db.connect() as con:
            for r in con.execute("SELECT username, role, active, locked_until FROM users ORDER BY username"):
                print(f"{r['username']:20} {r['role']:8} {'active' if r['active'] else 'disabled'}"
                      f"{'  locked until ' + r['locked_until'] if r['locked_until'] else ''}")
    elif args.cmd == "unlock":
        with db.connect() as con:
            n = con.execute("UPDATE users SET failed_attempts=0, locked_until=NULL WHERE username=?",
                            (args.username.lower(),)).rowcount
            db.audit(con, "user_unlocked_cli", {"user": args.username})
        print("Unlocked." if n else "No such user.")


if __name__ == "__main__":
    main()
