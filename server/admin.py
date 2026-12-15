"""Manage the hosted server's users from this Mac (talks to the server's /admin API).

The admin token (the server's ADMIN_TOKEN secret) is read from the Mac's Keychain, item
"write-in-my-voice-admin" (macOS), or from ADMIN_TOKEN in the environment.
Set the server with --server or VOICE_SERVER:
    python admin.py list

Commands:
    invite email [--cap 5]                let this Gmail address sign up from the extension
    invites / uninvite email              list or withdraw invites not yet used
    list                                  users, this month's spend, emails and edits stored, and how much
                                          they edit before sending (the first-week check: 1.0 = sent as written)
    add-user "Name" email [--cap 5]       prints the user's access token once
    rename email new-email                file an account under another address (token and data unchanged)
    set-cap email USD
    rotate-token email                    prints a new token (the old one stops working)
    disable email / enable email
    set-profile email FILE / set-style email FILE
    delete email                          removes the user and everything stored for them
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

KEYCHAIN_ITEM = "write-in-my-voice-admin"


def admin_token():
    token = os.environ.get("ADMIN_TOKEN")
    if token:
        return token
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_ITEM, "-w"],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    sys.exit(f'No admin token: not in the Keychain item "{KEYCHAIN_ITEM}" and ADMIN_TOKEN isn\'t set.')


def call(server, method, path, body=None):
    token = admin_token()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(server.rstrip("/") + path, data=data, method=method,
                                 headers={"X-Admin-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"{e.code}: {e.read().decode()[:300]}")


def strip_notes(text):
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"<!--.*?-->", "", text, flags=re.S)).strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default=os.environ.get("VOICE_SERVER", "https://YOUR-APP.fly.dev"))
    ap.add_argument("command")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--cap", type=float, default=None)
    a = ap.parse_args()
    s, cmd, args = a.server, a.command, a.args

    if cmd == "invite" and len(args) == 1:
        print(call(s, "POST", "/admin/invites", {"email": args[0], "cap_usd": a.cap}))
    elif cmd == "invites":
        for i in call(s, "GET", "/admin/invites")["invites"]:
            print(f"{i['email']:32} cap ${i['cap_usd']:.2f}  invited {i['created'][:10]}")
    elif cmd == "uninvite" and len(args) == 1:
        print(call(s, "POST", f"/admin/invites/{args[0]}/delete", {}))
    elif cmd == "list":
        for u in call(s, "GET", "/admin/users")["users"]:
            sent = (f"{u['sent']} sent, {u['edited']} edited, avg similarity {u['avg_similarity']}"
                    if u.get("sent") else "none sent yet")
            print(f"{u['email']:32} {u['name']:20} ${u['month_usd']:.2f} of ${u['cap_usd']:.2f} this month, "
                  f"{u['month_calls']} calls | {u['emails']} emails, {u['edits']} edits, "
                  f"profile {u['profile_chars']} chars, style {u['style_chars']} chars | {sent}"
                  f"{' | DISABLED' if u['disabled'] else ''}")
    elif cmd == "add-user" and len(args) == 2:
        r = call(s, "POST", "/admin/users", {"name": args[0], "email": args[1], "cap_usd": a.cap})
        print(f"Created {r['email']}. Their access token (shown once):\n{r['token']}")
    elif cmd == "rename" and len(args) == 2:
        print(call(s, "POST", f"/admin/users/{args[0]}/rename", {"email": args[1]}))
    elif cmd == "set-cap" and len(args) == 2:
        print(call(s, "POST", f"/admin/users/{args[0]}/update", {"cap_usd": float(args[1])}))
    elif cmd == "rotate-token" and len(args) == 1:
        print("New token (shown once):\n" + call(s, "POST", f"/admin/users/{args[0]}/token", {})["token"])
    elif cmd in ("disable", "enable") and len(args) == 1:
        print(call(s, "POST", f"/admin/users/{args[0]}/update", {"disabled": 1 if cmd == "disable" else 0}))
    elif cmd in ("set-profile", "set-style") and len(args) == 2:
        key = "profile" if cmd == "set-profile" else "style_guide"
        print(call(s, "POST", f"/admin/users/{args[0]}/update", {key: strip_notes(Path(args[1]).read_text())}))
    elif cmd == "delete" and len(args) == 1:
        if input(f"Delete {args[0]} and everything stored for them? Type their email to confirm: ").strip() != args[0]:
            sys.exit("Not deleted.")
        print(call(s, "POST", f"/admin/users/{args[0]}/delete", {"confirm": args[0]}))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
