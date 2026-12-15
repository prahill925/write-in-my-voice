"""End-to-end test of the hosted server with Claude stubbed out (no API calls, no cost).

    ../.venv/bin/python test_app.py

Starts the server on a spare port with a temporary database, then checks accounts and admin,
every job mode the panel uses, per-user isolation, spending caps, edit learning, that job
records hold no email text, and deleting a user's data.
"""
import base64
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
TMP = tempfile.mkdtemp()
os.environ.update(DB_PATH=os.path.join(TMP, "voice.db"), ADMIN_TOKEN="admin-secret", PORT="37680")
import app  # noqa: E402

CALLS = []


class FakeMessages:
    def create(self, **kw):
        CALLS.append(kw)
        oc = kw.get("output_config") or {}
        usage = types.SimpleNamespace(input_tokens=3000, output_tokens=200,
                                      cache_read_input_tokens=0, cache_creation_input_tokens=0)
        if oc.get("format"):
            text = json.dumps({"problems": [], "corrected_draft": ""})
        else:
            text = "Hi Jeff,\n\nThanks for the chat. I'd love to talk about the partnerships role.\n\nThanks,\nPat"
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)],
                                     stop_reason="end_turn", usage=usage)


app._client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=FakeMessages()))
app.STORE = app.Store(os.environ["DB_PATH"])
server = app.ThreadingHTTPServer(("127.0.0.1", 37680), app.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:37680"
FAILS = []


def req(method, path, body=None, token=None, admin=False, origin=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if admin:
        headers["X-Admin-Token"] = "admin-secret"
    if origin:
        headers["Origin"] = origin
    r = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                               method=method, headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=30) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def done(jid, token):
    for _ in range(100):
        code, j = req("GET", f"/jobs/{jid}", token=token)
        if code == 200 and j["status"] == "done" and not j["direct_busy"]:
            return j
        time.sleep(0.05)
    raise SystemExit("job didn't finish")


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def last_write():
    return [c for c in CALLS if not (c.get("output_config") or {}).get("format")][-1]


def system_text(call):
    return "\n".join(b["text"] for b in call["system"])


# ---------- accounts and admin ----------
check("health needs no token", req("GET", "/health") == (200, {"ok": True}))
check("jobs need a token", req("POST", "/jobs", {"mode": "write", "description": "x"})[0] == 401)
check("admin needs the admin token", req("GET", "/admin/users")[0] == 403)
code, a = req("POST", "/admin/users", {"name": "Pat Example", "email": "pat@example.com", "cap_usd": 1.0}, admin=True)
check("admin creates a user", code == 200 and a.get("token"))
_, b = req("POST", "/admin/users", {"name": "Sam Other", "email": "sam@example.com"}, admin=True)
A, B = a["token"], b["token"]
check("duplicate user refused", req("POST", "/admin/users", {"name": "X", "email": "pat@example.com"}, admin=True)[0] == 400)
req("POST", "/admin/users/pat@example.com/update",
    {"profile": "PROFILE-MARK: Pat led partnerships at Acme.", "style_guide": "STYLE-MARK: short, warm."}, admin=True)
emails = [
    {"id": "e1", "date": "2026-11-01", "to": ["Jeff Lee <jeff@acme.com>"], "cc": [], "subject": "Partnerships role",
     "text": "Hi Jeff, thanks again for the chat about partnerships at Acme. Talk soon. Pat"},
    {"id": "e2", "date": "2026-10-01", "to": ["Dr Smith <dr@clinic.com>"], "cc": [], "subject": "Appointment",
     "text": "Hi, confirming my therapy appointment on Tuesday at the clinic. Thanks, Pat"},
]
code, r = req("POST", "/admin/users/pat@example.com/emails", {"emails": emails}, admin=True)
check("import leaves out private emails", r.get("stored") == 1 and r.get("left_out_private") == 1, r)
check("page origins refused", req("GET", "/me", token=A, origin="https://mail.google.com")[0] == 401)
check("extension origin allowed", req("GET", "/me", token=A, origin="chrome-extension://abc")[0] == 200)

# ---------- write ----------
code, r = req("POST", "/jobs", {"mode": "write", "description": "email Jeff about the partnerships role",
                                "recipients": [{"name": "Jeff Lee", "email": "jeff@acme.com"}]}, token=A)
j = done(r["id"], A)
w = last_write()
st = system_text(w)
check("write: one checked version", len(j["direct"]) == 1 and j["direct"][0]["checked"])
check("write: style guide, profile and name in the prompt",
      "STYLE-MARK" in st and "PROFILE-MARK" in st and "You write emails as Pat," in st)
check("write: same-person example marked", "[Sent to this same person" in w["messages"][0]["content"])
check("write: Claude is told not to use (Check) guesses", 'marked "(Check)"' in st)
check("write: check ran with the style guide",
      any((c.get("output_config") or {}).get("format") and "STYLE-MARK" in system_text(c) for c in CALLS))
check("write: panel fields present", {"ab", "direct_busy_by", "context", "can_refine"} <= set(j))
jid = r["id"]

# ---------- rewrite, refine, edit ----------
code, r = req("POST", "/jobs", {"mode": "rewrite", "text": "Dear Jeff, I hope this finds you well.", "more_context": True}, token=A)
done(r["id"], A)
m = last_write()["messages"][0]["content"]
check("rewrite: text labeled and profile box applied",
      "Email text to rewrite in their voice" in m and 'ticked "Add more from my profile"' in m)
code, r = req("POST", "/jobs", {"mode": "refine", "base": jid, "instruction": "custom", "change": "mention Tuesday", "direct_index": 0}, token=A)
cj = done(r["id"], A)
check("refine custom: written", code == 200 and len(cj["direct"]) == 1)
code, r = req("POST", "/jobs", {"mode": "refine", "base": cj["id"], "instruction": "context", "direct_index": 0}, token=A)
done(r["id"], A)
chk = [c for c in CALLS if (c.get("output_config") or {}).get("format")][-1]["messages"][0]["content"]
check("refine context: check sees the earlier change and the approved email",
      'Change it: "mention Tuesday"' in chk and "already approved by Pat" in chk)
code, r = req("POST", "/jobs", {"mode": "edit", "text": "my own words here", "instruction": "shorter"}, token=A)
done(r["id"], A)
check("edit: works on the email's own text", "my own words here" in last_write()["messages"][0]["content"])
check("edit: empty change refused",
      req("POST", "/jobs", {"mode": "edit", "text": "x", "instruction": "custom"}, token=A)[0] == 400)
code, _ = req("POST", f"/jobs/{jid}/more", {}, token=A)
time.sleep(0.3)
check("Try again adds a version", code == 200 and len(done(jid, A)["direct"]) == 2)

# ---------- isolation ----------
check("another user can't read the job", req("GET", f"/jobs/{jid}", token=B)[0] == 404)
check("another user can't refine it",
      req("POST", "/jobs", {"mode": "refine", "base": jid, "instruction": "shorter"}, token=B)[0] == 400)
code, r = req("POST", "/jobs", {"mode": "write", "description": "email Jeff"}, token=B)
done(r["id"], B)
check("another user's prompt has none of Pat's data", "PROFILE-MARK" not in system_text(last_write())
      and "STYLE-MARK" not in system_text(last_write()) and "Acme" not in last_write()["messages"][0]["content"])

# ---------- insert, send, edit learning ----------
req("POST", f"/jobs/{jid}/inserted", {"index": 0}, token=A)
sent = "Hi Jeff,\n\nThanks for the chat. I'd love to talk about the role.\n\nThanks,\nPat"
req("POST", f"/jobs/{jid}/sent", {"text": sent}, token=A)
db = sqlite3.connect(os.environ["DB_PATH"])
check("edit learned", db.execute("SELECT COUNT(*) FROM edits").fetchone()[0] == 1)
check("inserted text dropped after send",
      db.execute("SELECT inserted_text FROM jobs WHERE id = ?", (jid,)).fetchone()[0] is None)
records = " ".join(r[0] for r in db.execute("SELECT record_json FROM jobs"))
check("job records hold no email text", "partnerships role" not in records and "Thanks for the chat" not in records)
code, r = req("POST", "/jobs", {"mode": "write", "description": "email Jeff again"}, token=A)
done(r["id"], A)
check("next email sees the edit", "edits to emails written for them" in system_text(last_write()))

# ---------- caps ----------
code, me = req("GET", "/me", token=A)
check("spend is counted", me["month_usd"] > 0, me)
req("POST", "/admin/users/pat@example.com/update", {"cap_usd": 0.01}, admin=True)
check("over the cap: refused with 402",
      req("POST", "/jobs", {"mode": "write", "description": "hi"}, token=A)[0] == 402)
code, lst = req("GET", "/admin/users", admin=True)
check("admin list shows spend", code == 200 and lst["users"][0]["month_usd"] > 0)

# ---------- rename ----------
code, r = req("POST", "/admin/users/pat@example.com/rename", {"email": "pat+main@example.com"}, admin=True)
check("rename keeps the token and data", code == 200 and req("GET", "/me", token=A)[1]["email"] == "pat+main@example.com")
check("rename refuses an address in use", req("POST", "/admin/users/pat+main@example.com/rename", {"email": "sam@example.com"}, admin=True)[0] == 400)
req("POST", "/admin/users/pat+main@example.com/rename", {"email": "pat@example.com"}, admin=True)

# ---------- tokens and deletion ----------
_, t = req("POST", "/admin/users/sam@example.com/token", {}, admin=True)
check("rotated token: old one stops working", req("GET", "/me", token=B)[0] == 401 and req("GET", "/me", token=t["token"])[0] == 200)
check("delete needs confirmation", req("POST", "/me/delete", {}, token=A)[0] == 400)
check("delete my data", req("POST", "/me/delete", {"confirm": "delete"}, token=A)[0] == 200)
left = [db.execute(f"SELECT COUNT(*) FROM {t} WHERE user_id = 1").fetchone()[0] for t in ("emails", "edits", "usage", "jobs")]
check("nothing left for the deleted user", left == [0, 0, 0, 0] and req("GET", "/me", token=A)[0] == 401, left)

# ---------- sign-up (phase 2) ----------
def fake_verify(id_token):
    if id_token == "good-new":
        return "friend@example.com", "Friend Person"
    if id_token == "good-stranger":
        return "stranger@example.com", "Stranger"
    raise app.GoogleError("That sign-in isn't valid for this app.")


app.verify_google = fake_verify
check("signup: bad Google token refused", req("POST", "/signup", {"id_token": "bad"})[0] == 401)
check("signup: not invited refused", req("POST", "/signup", {"id_token": "good-stranger"})[0] == 403)
check("signup: page origin refused", req("POST", "/signup", {"id_token": "good-new"}, origin="https://evil.example")[0] == 403)
req("POST", "/admin/invites", {"email": "friend@example.com", "cap_usd": 3}, admin=True)
code, inv = req("GET", "/admin/invites", admin=True)
check("admin lists the invite", [i["email"] for i in inv["invites"]] == ["friend@example.com"])
code, su = req("POST", "/signup", {"id_token": "good-new"})
check("signup: invited friend gets an account", code == 200 and su.get("token") and su["setup_done"] is False, su)
F = su["token"]
check("signup: invite used up", req("GET", "/admin/invites", admin=True)[1]["invites"] == [])
code, me = req("GET", "/me", token=F)
check("signup: cap from the invite", me["cap_usd"] == 3 and me["name"] == "Friend Person", me)
check("setup needs emails first", req("POST", "/me/setup", {}, token=F)[0] == 400)
mails = [{"id": f"m{i}", "date": f"2026-11-{i + 1:02d}", "to": [f"Pal {i} <pal{i}@ex.com>"], "cc": [],
          "subject": f"Plans {i}", "text": f"Hey Pal {i}!\n\nDinner Friday at the usual place? Let me know.\n\n-Friend"}
         for i in range(6)]
mails += [{"id": "mom1", "date": "2026-11-10", "to": ["Mom <mom@fam.com>"], "cc": [], "subject": "Sunday",
           "text": "Hi Mom,\n\nSee you Sunday for lunch, I'll bring dessert!\n\nLove,\nFriend"},
          {"id": "ai1", "date": "2026-11-11", "to": ["HR <hr@co.com>"], "cc": [], "subject": "Application",
           "text": "Dear Hiring Team,\n\nI hope this message finds you well. I am writing to express my interest.\n\nBest regards,\nFriend"}]
mails.append({"id": "p1", "date": "2026-11-20", "to": ["Doc <d@clinic.com>"], "cc": [], "subject": "Prescription",
              "text": "Can you refill my prescription?"})
mails.append({"id": "bad", "date": "yesterday", "to": [], "subject": "x", "text": "x"})
code, up = req("POST", "/me/emails", {"emails": mails}, token=F)
check("upload: approved emails stored, private and malformed left out",
      up.get("stored") == 8 and up.get("left_out_private") == 1, up)
check("answers saved", req("POST", "/me/answers", {"answers": {"role": "ANSWER-MARK teacher", "bogus": "x"}}, token=F)[0] == 200
      and req("GET", "/me/profile", token=F)[1]["answers"] == {"role": "ANSWER-MARK teacher"})
real_create = FakeMessages.create


def setup_create(self, **kw):
    system = str(kw.get("system"))
    usage = types.SimpleNamespace(input_tokens=20000, output_tokens=1500, cache_read_input_tokens=0,
                                  cache_creation_input_tokens=0)
    reply = lambda text: types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)],
                                               stop_reason="end_turn", usage=usage)
    if "You label emails" in system:
        CALLS.append(kw)
        ids = re.findall(r"id: (\S+) \|", kw["messages"][0]["content"])
        aud = lambda i: "Family" if i.startswith("mom") else "Recruiter / hiring team" if i.startswith("ai") else "Friend / personal contact"
        return reply(json.dumps({"labels": [{"id": i, "audience": aud(i), "tone": "Casual", "purpose": "make plans",
                                             "ai_written": i.startswith("ai")} for i in ids]}))
    if "uploaded a new résumé" in system:
        CALLS.append(kw)
        return reply("- UPDATED-PROFILE Head of Partnerships at Acme (2026).")
    if "Write two things" in system:
        CALLS.append(kw)
        return reply(json.dumps({"style_guide": "- Greets friends with Hey.", "profile": "- I work at Acme (Check)."}))
    return real_create(self, **kw)


FakeMessages.create = setup_create
check("résumé: too short refused", req("POST", "/me/resume", {"text": "short"}, token=F)[0] == 400)
check("résumé: non-PDF refused", req("POST", "/me/resume", {"pdf_base64": base64.b64encode(b"hello").decode()}, token=F)[0] == 400)
code, rs = req("POST", "/me/resume", {"text": "RESUME-MARK Teacher at Lincoln High 2019-2026. " + "Taught math and coached debate. " * 5}, token=F)
check("résumé: pasted text saved, no update before setup", code == 200 and rs["updating"] is False, rs)
check("writing: a non-PDF refused", req("POST", "/me/writing", {"pdfs": [{"name": "x", "data": base64.b64encode(b"nope").decode()}]}, token=F)[0] == 400)
code, ws = req("POST", "/me/writing", {"text": "WRITING-MARK My LinkedIn bio: I lead partnerships.",
                                        "pdfs": [{"name": "cover.pdf", "data": base64.b64encode(b"%PDF-1.4 cover").decode()}]}, token=F)
check("writing: bio text and a cover-letter PDF saved", code == 200 and ws["saved"] == 2, ws)
check("setup starts", req("POST", "/me/setup", {}, token=F)[0] == 200)
for _ in range(100):
    code, st = req("GET", "/me/setup", token=F)
    if st["status"] != "running":
        break
    time.sleep(0.05)
check("setup drafts a style guide and profile", st["status"] == "done" and "Hey" in st["style_guide"] and "(Check)" in st["profile"], st)
sc = CALLS[-1]["messages"][0]["content"]
sc = sc if isinstance(sc, str) else "\n".join(b.get("text", "") for b in sc)
meas = json.loads(sc[sc.index("{"):sc.index("\n\n" + "Friend" + "'s questionnaire")])
check("setup measured habits, leaving out the AI-written email",
      meas["left_out_as_ai_written"] == 1 and meas["emails_measured"] == 7 and "Friend / personal contact" in meas["by_audience"], meas.get("emails_measured"))
setup_call = [c for c in CALLS if "Write two things" in str(c.get("system"))][-1]
check("setup reads the résumé", any("RESUME-MARK" in b.get("text", "") for b in setup_call["messages"][0]["content"]))
check("setup reads the writing samples", any("WRITING-MARK" in b.get("text", "") for b in setup_call["messages"][0]["content"])
      and any(b.get("title") == "Writing sample: cover.pdf" for b in setup_call["messages"][0]["content"]))
check("setup uses the questionnaire and labeled samples, not private or AI ones",
      "ANSWER-MARK teacher" in sc and "| Family |" in sc and "Prescription" not in sc and "I hope this message finds you well" not in sc)
labels = dict(sqlite3.connect(os.environ["DB_PATH"]).execute("SELECT id, audience FROM emails WHERE user_id = 3").fetchall())
check("labels stored", labels.get("mom1") == "Family" and labels.get("m0") == "Friend / personal contact", labels)
req("POST", "/me/profile", {"style_guide": "- Hey for friends; -F sign-off.", "profile": "- I work at Acme."}, token=F)
code, me = req("GET", "/me", token=F)
check("saved profile marks setup done", me["setup_done"] is True and me["month_usd"] > 0, me)
code, r = req("POST", "/jobs", {"mode": "write", "description": "tell mom I'll be late on Sunday"}, token=F)
done(r["id"], F)
check("family request gets the picked family example", "See you Sunday for lunch" in last_write()["messages"][0]["content"])
code, r = req("POST", "/jobs", {"mode": "write", "description": "ask Pal 3 about dinner"}, token=F)
done(r["id"], F)
st_ = system_text(last_write())
check("friend's email uses their own style guide and name",
      "You write emails as Friend," in st_ and "-F sign-off" in st_ and "STYLE-MARK" not in st_)
pdf = base64.b64encode(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF").decode()
code, rs = req("POST", "/me/resume", {"pdf_base64": pdf}, token=F)
check("résumé update after setup starts an update", code == 200 and rs["updating"] is True, rs)
for _ in range(100):
    code, st = req("GET", "/me/resume", token=F)
    if st["status"] != "running":
        break
    time.sleep(0.05)
upd_call = [c for c in CALLS if "uploaded a new résumé" in str(c.get("system"))][-1]
blocks = upd_call["messages"][0]["content"]
check("update sends the PDF and the current profile", blocks[0]["type"] == "document"
      and blocks[0]["source"]["media_type"] == "application/pdf" and "I work at Acme." in blocks[1]["text"])
check("update returns a new profile without saving it", st["status"] == "done" and "UPDATED-PROFILE" in st["profile"]
      and "UPDATED-PROFILE" not in req("GET", "/me/profile", token=F)[1]["profile"], st)
check("profile shows the résumé on file", req("GET", "/me/profile", token=F)[1]["resume"] == "pdf")
code, again = req("POST", "/signup", {"id_token": "good-new"})
check("signing in again gives a new token and keeps the data",
      code == 200 and again["setup_done"] is True and req("GET", "/me", token=F)[0] == 401
      and req("GET", "/me", token=again["token"])[1]["emails"] == 8)

print(f"\n{len(FAILS)} failed" if FAILS else "\nAll passed.")
sys.exit(1 if FAILS else 0)
