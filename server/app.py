"""Write in my voice: the hosted server (phase 1 of the friends plan, Dec 10, 2026).

Same API as Patrick's local button server (scripts/voice_server.py in AB_MODE "single"), so the
Chrome extension works with either:
  POST /jobs                      {mode: write | rewrite | refine | edit, ...}  -> {id}
  GET  /jobs/<id>                 the job, as the panel polls it
  POST /jobs/<id>/more            one more version (Try again)
  POST /jobs/<id>/inserted        {index}: the version that went into the email
  POST /jobs/<id>/sent            {text}: the email as sent, to learn from the user's edits
  GET  /me                        name, this month's spend and cap, whether setup is done
  POST /me/delete                 {confirm: "delete"}: removes everything stored for the user
  GET  /health                    no auth; {ok}

Sign-up (phase 2, from the extension's welcome page):
  POST /signup                    {id_token}: a Google ID token (identity only, no Gmail access).
                                  Invited addresses get an account; returns the access token
  POST /me/emails                 {emails: [...]}: the sent emails the user approved in the browser
  POST /me/setup                  Claude drafts a style guide and profile from them (runs in the background)
  GET  /me/setup                  {status, style_guide, profile}
  GET  /me/profile, POST /me/profile   read or save the reviewed style guide and profile

Every user call carries "Authorization: Bearer <token>" (made by admin.py). Admin calls carry
"X-Admin-Token" (the ADMIN_TOKEN secret); see admin.py.

What's different from the local server: one account per person, each with their own profile,
style guide, sent emails, edits and monthly spending cap; Claude writes every email directly
(no fine-tuned model); and job records keep timings and costs, never email text (an inserted
email's text is kept only until it's sent, at most store.INSERTED_TTL_DAYS).

Run locally:  ANTHROPIC_API_KEY=... ADMIN_TOKEN=... DB_PATH=./voice.db PORT=8080 python app.py
"""
import base64
import concurrent.futures
import datetime
import difflib
import json
import os
import re
import secrets
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic

import prompts as P
import stats
from lookup import Lookup, describe
from private_words import PRIVATE
from store import Store

PORT = int(os.environ.get("PORT", "8080"))
DB_PATH = os.environ.get("DB_PATH", "/data/voice.db")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
OWNER = os.environ.get("OWNER_NAME", "Patrick")   # who runs the service, for error messages
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")   # the extension's OAuth client; sign-up checks it

MODEL = "claude-opus-5-5"
WRITER_EFFORT = "medium"
CHECK_EFFORT = "low"
REFINE_EFFORT = "low"
# Opus 5.5, USD per million tokens. Used to count each user's spend against their cap.
PRICE = {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write": 5.0}
DEFAULT_CAP_USD = 5.0          # per user per month; change with admin.py set-cap
MAX_DIRECT = 4                 # versions per job (Try again)
JOBS_PER_HOUR = 60             # per user
RUNNING_PER_USER = 3
JOB_TTL_S = 2 * 3600           # jobs stay in memory this long for polling, Try again and refines
MAX_BODY = 300_000             # bytes per user request
MAX_ADMIN_BODY = 16_000_000    # imports of sent emails
MAX_UPLOAD = 4_000_000        # approved sent emails at sign-up
MAX_RESUME_BODY = 8_000_000   # a résumé PDF (base64) up to about 5 MB
MAX_RESUME_PDF = 5_000_000
MAX_WRITING_BODY = 12_000_000  # "more of your writing": pasted text plus up to 3 PDFs
MAX_WRITING_PDFS = 3
MAX_WRITING_TEXT = 40_000
MAX_EMAILS = 600               # approved sent emails kept per user (the welcome page reads up to 500)
LABEL_MAX = 400                # newest emails Claude labels (audience, tone, purpose, AI-written) at setup
LABEL_BATCH = 40
SAMPLE_EMAILS = 60             # labeled emails shown to Claude with the measurements, spread across audiences
SETUP_EFFORT = "medium"
EDITS_SHOWN = 8                # newest edited emails shown to Claude
EDIT_MIN_SIM, EDIT_MAX_SIM = 0.35, 0.995

STORE = None                   # set in main()
CALLS = concurrent.futures.ThreadPoolExecutor(max_workers=16)    # Claude calls
RUNNERS = concurrent.futures.ThreadPoolExecutor(max_workers=8)   # one per job, waits on its calls
JOBS = {}
JOBS_LOCK = threading.Lock()
_client = None


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


class WriterError(Exception):
    pass


def first_name(user):
    return (user.get("name") or "the user").split()[0]


# ---------- per-user email search ----------

_lookups = {}
_lookups_lock = threading.Lock()


def lookup_for(user_id):
    version = STORE.emails_version(user_id)
    with _lookups_lock:
        hit = _lookups.get(user_id)
        if hit and hit[0] == version:
            return hit[1]
    lk = Lookup(STORE.emails(user_id))
    with _lookups_lock:
        _lookups[user_id] = (version, lk)
    return lk


def search_query(job):
    """Words and addresses to search the user's past emails with (their own address left out)."""
    mine = (job.user.get("email") or "").lower()
    job.recipients = [r for r in job.recipients if r.get("email") != mine]
    query = [job.description if not job.rewrite else "", job.text[:500]]
    addrs = [r["email"] for r in job.recipients if r.get("email")]
    query += [r.get("name", "") for r in job.recipients]
    if job.thread:
        query.append(job.thread.get("subject", ""))
        for m in job.thread.get("messages", []):
            query.append(re.sub(r"<.*?>", "", m.get("from", "")))
            addrs += [a for a in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", m.get("from", "")) if a.lower() != mine]
    return " ".join(q for q in query if q), addrs


# ---------- jobs ----------

class Job:
    def __init__(self, user, mode, description="", text="", thread=None, recipients=(), use_context=True,
                 more_context=False, base=None, instruction=None, change=""):
        self.id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.user = user
        self.name = first_name(user)
        self.mode = mode                      # "write" or "refine"
        self.description = description.strip()
        self.text = text.strip()
        self.thread = thread
        self.recipients = list(recipients)
        self.use_context = use_context
        self.more_context = bool(more_context) and use_context
        self.instruction = instruction
        self.change = change
        self.base_id = base.id if base else None
        self.base_text = None                 # refine / edit: the email being changed
        self.revisions = list(base.revisions) if base else []
        self.rewrite = bool(base.rewrite) if base else False
        self.edit_of_text = False
        self.profile = ""
        self.past = []
        self.examples = []
        self.direct = []
        self.futures = []
        self.errors = {}
        self.status = "writing"
        self.error = None
        self.cost = 0.0
        self.created = time.time()
        self.timings = {}
        self.events = {}
        self.lock = threading.Lock()

    def view(self):
        busy = any(not f.done() for f in list(self.futures))
        return {
            "id": self.id, "mode": self.mode, "status": self.status, "error": self.error,
            "draft": None, "candidates": [], "can_refine": True,
            "context": {"profile": bool(self.profile), "emails": describe(self.past)},
            "busy": sum(1 for f in list(self.futures) if not f.done()),
            "ab": {"A": "claude"},
            "direct": [{**c, "index": i} for i, c in enumerate(list(self.direct))],
            "direct_busy": busy, "direct_busy_by": {"claude": busy},
            "direct_error": self.errors.get("claude"), "direct_errors": dict(self.errors),
            "voice": None,
        }

    def record(self):
        """What's kept about the job: no email text."""
        return {
            "mode": self.mode, "instruction": self.instruction, "more_context": self.more_context or None,
            "rewrite": self.rewrite or None, "edit_of_text": self.edit_of_text or None, "base_job": self.base_id,
            "used_thread": bool(self.thread), "context": {"profile": bool(self.profile), "past_emails": len(self.past),
                                                          "examples": len(self.examples)},
            "versions": len(self.direct), "flagged": sum(1 for c in self.direct if c.get("flags")),
            "fixed_by_check": sum(1 for c in self.direct if c.get("repair")),
            "errors": dict(self.errors) or None, "cost_usd": round(self.cost, 5),
            "seconds": {k: round(v - self.created, 1) for k, v in self.timings.items()},
        }


def cost_of(usage):
    u = lambda k: getattr(usage, k, 0) or 0
    return (u("input_tokens") * PRICE["input"] + u("output_tokens") * PRICE["output"]
            + u("cache_read_input_tokens") * PRICE["cache_read"]
            + u("cache_creation_input_tokens") * PRICE["cache_write"]) / 1e6


def call_claude(job, params, output_config):
    try:
        resp = client().beta.messages.create(
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config=output_config,
            **params,
        )
    except anthropic.AuthenticationError:
        raise WriterError(f"The service's Claude key was rejected. Let {OWNER} know.")
    except anthropic.RateLimitError:
        raise WriterError("Too many requests right now. Try again in a minute.")
    except anthropic.BadRequestError as e:
        if "credit balance" in str(e.message).lower() or "spend limit" in str(e.message).lower():
            raise WriterError(f"The service has reached its Claude spending limit. Let {OWNER} know.")
        raise WriterError(f"Claude rejected the request: {str(e.message)[:200]}")
    except anthropic.APIStatusError as e:
        raise WriterError(f"Claude error {e.status_code}. Try again.")
    except anthropic.APIConnectionError:
        raise WriterError("Couldn't reach Claude. Try again.")
    cost = cost_of(resp.usage)
    with job.lock:
        job.cost += cost
    STORE.add_usage(job.user["id"], cost)
    if resp.stop_reason == "refusal":
        raise WriterError("Claude declined to write this one.")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not text:
        raise WriterError("Claude returned an empty email. Try again.")
    return text


# ---------- prompts ----------

def past_block(job):
    if not job.past:
        return []
    parts = ["", f"{job.name}'s past emails that may be relevant (background facts only; may be out of date):"]
    for e in job.past:
        to = ", ".join(re.sub(r"\s*<.*?>", "", t) or t for t in e.get("to", [])[:3])   # names only
        parts += ["---", f"{e['date']} | to {to} | Subject: {e['subject']}", e["text"]]
    return parts


def refine_ask(job):
    if job.instruction == "custom":
        return P.CUSTOM_CHANGE.format(name=job.name, change=job.change)
    return P.REFINE[job.instruction].format(name=job.name)


def writer_request(job):
    n = job.name
    parts = []
    if job.mode == "refine":
        parts += [f"{n}'s request:", job.description or "(none)"]
        earlier = job.revisions[:-1]   # the last one is this revision
        if earlier:
            parts += ["", "Then they asked for these changes, in order (all of them stand):"] + [f"- {r}" for r in earlier]
        parts += ["", "Now they asked for this revision:", refine_ask(job)]
        if job.base_text:
            parts += ["", f"The email before this revision, already approved by {n} (what it says is their choice; "
                          "judge only what this revision added, removed or changed):", job.base_text]
        parts += past_block(job)
    else:
        parts += [f"{n}'s request:", job.description]
        if job.more_context:
            parts += ["", P.MORE_CONTEXT.format(name=n)]
        names = [r["name"] or r["email"] for r in job.recipients if r.get("name") or r.get("email")]
        if names:
            parts += ["", "Recipients: " + ", ".join(names)]
        if job.text:
            label = ("Email text to rewrite in their voice (it may have been drafted by an AI tool):" if job.rewrite
                     else f"Text {n} already wrote in the email:")
            parts += ["", label, job.text]
        parts += past_block(job)
    if job.thread and job.thread.get("messages"):
        parts += ["", "Email thread, oldest to newest (context only):"]
        if job.thread.get("subject"):
            parts.append(f"Subject: {job.thread['subject']}")
        for m in job.thread["messages"]:
            parts += ["---", f"From: {m.get('from') or 'unknown'}", m.get("text", "")]
    return "\n".join(parts)


def edits_block(job):
    lines = []
    for changes in STORE.recent_edits(job.user["id"], EDITS_SHOWN):
        for c in changes:
            lines.append(f'- "{c.get("written", "")}" → "{c.get("sent", "")}"')
    return (P.EDITS_INTRO.format(name=job.name) + "\n\n" + "\n".join(lines)) if lines else ""


def writer_system(job):
    n = job.name
    text = P.DIRECT_INTRO.format(name=n) + "\n\n" + P.WHAT_TO_SAY.format(name=n)
    if job.user.get("style_guide"):
        text += f"\n\n{n}'s style guide:\n\n" + job.user["style_guide"]
    blocks = [{"type": "text", "text": text}]
    edits = edits_block(job)
    if edits:
        blocks.append({"type": "text", "text": edits})
    if job.profile:
        blocks.append({"type": "text", "text": f"{n}'s profile, written by {n}:\n\n" + job.profile})
    blocks[-1]["cache_control"] = {"type": "ephemeral"}
    return blocks


def check_email(job, text):
    """Claude's check of a finished email: (problems, corrected email or "")."""
    n = job.name
    system = [{"type": "text", "text": P.EMAIL_CHECK.format(name=n)}]
    if job.user.get("style_guide"):
        system.append({"type": "text", "text": f"{n}'s style guide:\n\n" + job.user["style_guide"]})
    if job.profile:
        system.append({"type": "text", "text": f"{n}'s profile, written by {n}:\n\n" + job.profile})
    system[-1]["cache_control"] = {"type": "ephemeral"}
    raw = call_claude(job, {"model": MODEL, "system": system,
                            "messages": [{"role": "user", "content": writer_request(job) + "\n\nEmail to check:\n" + text}]},
                      {"effort": CHECK_EFFORT, "format": {"type": "json_schema", "schema": P.CHECK_SCHEMA}})
    data = json.loads(raw)
    problems = [str(x).strip()[:200] for x in data.get("problems", []) if str(x).strip()][:5]
    return problems, str(data.get("corrected_draft") or "").strip()


def apply_check(job, cand, text):
    try:
        problems, corrected = check_email(job, text)
        with job.lock:
            cand["check"] = {"problems": problems}
            if problems and corrected and corrected != text.strip():
                cand["text"] = corrected
                cand["repair"] = {"fixed": problems}
            elif problems:
                cand["flags"] = problems
    except Exception as e:
        cand["check"] = {"error": str(e)[:200]}
    with job.lock:
        cand["checked"] = True


def direct_write(job, previous=None):
    parts = [writer_request(job)]
    if job.examples:
        parts += ["", f"Examples of {job.name}'s real emails, for their voice only (don't reuse their facts)."
                      " Ones marked as sent to this same person show how they write to them: match their"
                      " greeting, sign-off, length and warmth most closely:"]
        for t in job.examples:
            parts += ["---", t]
    if previous:
        parts += ["", "Write a fresh version, worded differently from this earlier one:", previous]
    try:
        text = call_claude(job, {"model": MODEL, "system": writer_system(job),
                                 "messages": [{"role": "user", "content": "\n".join(parts)}]}, {"effort": WRITER_EFFORT})
    except Exception as e:
        job.errors["claude"] = str(e)[:200]
        return
    cand = {"text": text, "flags": [], "checked": False, "source": "claude", "variant": "claude"}
    with job.lock:
        job.direct.append(cand)
    apply_check(job, cand, text)
    job.timings.setdefault("first_ready", time.time())


def direct_refine(job):
    if not job.base_text:
        return
    ask = f"Here is an email {job.name} is about to send:\n\n{job.base_text}\n\n{refine_ask(job)} {P.REFINE_TAIL}"
    if job.description:
        ask += "\n\nTheir original request, for context:\n" + job.description
    ask += "\n".join(past_block(job))
    adding = job.instruction == "context"   # new facts: gets the check
    try:
        text = call_claude(job, {"model": MODEL, "system": writer_system(job),
                                 "messages": [{"role": "user", "content": ask}]},
                           {"effort": WRITER_EFFORT if adding else REFINE_EFFORT})
    except Exception as e:
        job.errors["claude"] = str(e)[:200]
        return
    cand = {"text": text, "flags": [], "checked": not adding, "source": "claude", "variant": "claude"}
    with job.lock:
        job.direct.append(cand)
    if adding:
        apply_check(job, cand, text)
    job.timings.setdefault("first_ready", time.time())


def start_call(job, fn, *args):
    f = CALLS.submit(fn, job, *args)
    job.futures.append(f)
    return f


FAMILY_WORDS = re.compile(r"\b(mom|mother|dad|father|brother|sister|family|grandma|grandpa|aunt|uncle|cousin|"
                          r"wife|husband|son|daughter|kids?)\b", re.I)
FRIEND_WORDS = re.compile(r"\b(friends?|buddy|guys|gents|group|everyone|all of you)\b", re.I)


def curated_examples(job, lk):
    """Typical emails picked at setup (stats.pick_examples), for requests to family or friends,
    like Patrick's examples.md: the search alone finds few short personal notes."""
    want = ("Family",) if FAMILY_WORDS.search(job.description) else \
        ("Friend / personal contact", "Group") if FRIEND_WORDS.search(job.description) else ()
    if not want:
        return []
    picks = [x["id"] for x in json.loads(job.user.get("examples_json") or "[]") if x.get("audience") in want]
    by_id = {e["id"]: e for e in lk.emails}
    return [by_id[i]["text"][:1200] for i in picks if i in by_id][:3]


def run(job):
    try:
        if job.mode == "write" or job.instruction == "context":
            if job.use_context:
                job.profile = job.user.get("profile") or ""
                query, addrs = search_query(job)
                lk = lookup_for(job.user["id"])
                job.past = lk.search(query, addrs)
                if job.mode == "write":
                    job.examples = curated_examples(job, lk) + lk.similar(query, addrs)
                    job.examples = job.examples[:7]
        start_call(job, direct_write if job.mode == "write" else direct_refine)
        concurrent.futures.wait(list(job.futures))
    except Exception as e:
        traceback.print_exc()
        job.errors["claude"] = str(e)[:200]
    job.status = "done"
    STORE.save_job(job.id, job.user["id"], job.record())
    print(f"job {job.id} user {job.user['id']} {job.mode}{'/' + job.instruction if job.instruction else ''}: "
          f"{len(job.direct)} version(s), ${job.cost:.4f}", flush=True)


def more(job):
    """Try again: one more version, then save the record again."""
    if job.mode == "write":
        prev = job.direct[-1]["text"] if job.direct else None
        start_call(job, direct_write, prev).result()
    else:
        start_call(job, direct_refine).result()
    STORE.save_job(job.id, job.user["id"], job.record())


# ---------- sign-up ----------

class GoogleError(Exception):
    pass


def verify_google(id_token):
    """Check a Google ID token with Google; return (email, name). Identity only: no Gmail access."""
    if not GOOGLE_CLIENT_ID:
        raise GoogleError("Google sign-in isn't set up on the server yet.")
    url = "https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"id_token": id_token})
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            info = json.loads(r.read())
    except Exception:
        raise GoogleError("Google couldn't confirm the sign-in. Try again.")
    if (info.get("aud") != GOOGLE_CLIENT_ID or info.get("iss") not in ("accounts.google.com", "https://accounts.google.com")
            or str(info.get("email_verified")).lower() != "true" or int(info.get("exp", 0)) < time.time()):
        raise GoogleError("That sign-in isn't valid for this app.")
    return info["email"].lower(), info.get("name") or info["email"].split("@")[0]


class Setup:
    """A new user's setup: label emails, measure habits, write the style guide and profile (~$0.50-1, 1-2 min)."""

    def __init__(self, user):
        self.user = user
        self.status = "running"
        self.step = "Starting…"
        self.result = {}
        self.error = None
        self.cost = 0.0
        self.lock = threading.Lock()


SETUPS = {}


def label_batch(setup, name, batch):
    parts = []
    for e in batch:
        to = ", ".join(re.sub(r"\s*<.*?>", "", t) or t for t in (e.get("to") or [])[:3])
        parts += ["---", f"id: {e['id']} | to {to} | Subject: {e['subject']}", e["text"][:700]]
    raw = call_claude(setup, {"model": MODEL, "system": P.LABEL_SYSTEM.format(name=name),
                              "messages": [{"role": "user", "content": "\n".join(parts)}]},
                      {"effort": "low", "format": {"type": "json_schema", "schema": P.LABEL_SCHEMA}})
    ids = {e["id"] for e in batch}
    return [l for l in json.loads(raw).get("labels", []) if l.get("id") in ids]


def sample_for_setup(emails):
    """Up to SAMPLE_EMAILS labeled, non-AI emails, spread across audiences, newest first within each."""
    by = {}
    for e in sorted(emails, key=lambda e: e["date"], reverse=True):
        if e.get("audience") and not e.get("ai_written"):
            by.setdefault(e["audience"], []).append(e)
    out, i = [], 0
    while len(out) < SAMPLE_EMAILS and any(i < len(v) for v in by.values()):
        for v in by.values():
            if i < len(v) and len(out) < SAMPLE_EMAILS:
                out.append(v[i])
        i += 1
    return out


def run_setup(setup):
    user = setup.user
    uid = user["id"]
    name = first_name(user)
    try:
        # 1. Label the newest emails, like Patrick's tracker (audience, tone, purpose, AI help).
        emails = sorted(STORE.emails(uid), key=lambda e: e["date"], reverse=True)
        todo = emails[:LABEL_MAX]
        setup.step = f"Sorting your emails by who they went to ({len(todo)})…"
        batches = [todo[i:i + LABEL_BATCH] for i in range(0, len(todo), LABEL_BATCH)]
        labels = []
        for f in [CALLS.submit(label_batch, setup, name, b) for b in batches]:
            try:
                labels += f.result()
            except Exception as e:   # a failed batch leaves those emails unlabeled
                print(f"setup user {uid}: a label batch failed: {str(e)[:120]}", flush=True)
        STORE.set_labels(uid, labels)
        emails = STORE.emails(uid)
        labeled = [e for e in emails if e.get("audience")]
        # 2. Measure habits in code, over the labeled emails that aren't AI-written.
        setup.step = "Measuring how you write…"
        measured = stats.measure(labeled or emails, name)
        examples = stats.pick_examples(labeled)
        STORE.update_user(user["email"], examples_json=json.dumps(examples))
        # 3. Write the style guide and profile from the numbers, samples and questionnaire.
        setup.step = "Writing your style guide and profile…"
        answers = json.loads(STORE.user_by_email(user["email"]).get("answers") or "{}")
        parts = [f"Measurements of {name}'s writing (JSON):", json.dumps(measured, indent=1), "",
                 f"{name}'s questionnaire answers:"]
        parts += [f"- {P.QUESTIONS.get(k, k)} {v}" for k, v in answers.items() if str(v).strip()] or ["(none)"]
        sample = sample_for_setup(labeled) or emails[:SAMPLE_EMAILS]
        parts += ["", f"Sample of {len(sample)} emails {name} wrote, labeled by audience:"]
        for e in sample:
            to = ", ".join(re.sub(r"\s*<.*?>", "", t) or t for t in e.get("to", [])[:3])
            parts += ["---", f"{e['date']} | {e.get('audience') or 'unlabeled'} | {e.get('tone') or ''} | to {to} | "
                             f"Subject: {e['subject']}", e["text"][:1000]]
        fresh = STORE.user_by_email(user["email"])
        content = resume_blocks(fresh) + writing_blocks(fresh) + [{"type": "text", "text": "\n".join(parts)}]
        raw = call_claude(setup, {"model": MODEL, "system": P.SETUP_SYSTEM.format(name=name),
                                  "messages": [{"role": "user", "content": content}]},
                          {"effort": SETUP_EFFORT, "format": {"type": "json_schema", "schema": P.SETUP_SCHEMA}})
        data = json.loads(raw)
        setup.result = {"style_guide": str(data.get("style_guide") or "").strip(),
                        "profile": str(data.get("profile") or "").strip()}
        setup.status = "done"
        print(f"setup user {uid}: done; {len(labels)} labeled, {measured['left_out_as_ai_written']} AI-written left out, "
              f"{len(examples)} examples, ${setup.cost:.4f}", flush=True)
    except Exception as e:
        setup.error = str(e)[:300]
        setup.status = "error"
        print(f"setup user {uid}: error {setup.error}, ${setup.cost:.4f}", flush=True)


def resume_blocks(user):
    """The user's résumé as content blocks for Claude: a PDF document or text. [] when there's none."""
    if user.get("resume_kind") == "pdf" and user.get("resume_data"):
        return [{"type": "document", "title": "Résumé",
                 "source": {"type": "base64", "media_type": "application/pdf", "data": user["resume_data"]}}]
    if user.get("resume_kind") == "text" and user.get("resume_data"):
        return [{"type": "text", "text": "Résumé (pasted by the user):\n\n" + user["resume_data"]}]
    return []


def writing_blocks(user):
    """More writing the user says is their own (bio, cover letters, work emails), as content blocks."""
    blocks = []
    for item in json.loads(user.get("writing_json") or "[]"):
        if item.get("kind") == "pdf":
            blocks.append({"type": "document", "title": f"Writing sample: {item.get('name') or 'PDF'}",
                           "source": {"type": "base64", "media_type": "application/pdf", "data": item["data"]}})
        elif item.get("kind") == "text" and item.get("data"):
            blocks.append({"type": "text", "text": "More writing the user says they wrote themselves "
                                                   "(bio, cover letters or work emails):\n\n" + item["data"]})
    return blocks


RESUME_UPDATES = {}


def run_resume_update(upd):
    """Claude updates the career parts of the profile from a new résumé; the user reviews and saves."""
    user = STORE.user_by_email(upd.user["email"])
    name = first_name(user)
    try:
        content = resume_blocks(user) + [{"type": "text", "text": f"{name}'s current profile:\n\n" + user["profile"]}]
        upd.result = {"profile": call_claude(upd, {"model": MODEL, "system": P.RESUME_UPDATE_SYSTEM.format(name=name),
                                                   "messages": [{"role": "user", "content": content}]},
                                             {"effort": SETUP_EFFORT})}
        upd.status = "done"
    except Exception as e:
        upd.error = str(e)[:300]
        upd.status = "error"
    print(f"resume update user {user['id']}: {upd.status}, ${upd.cost:.4f}", flush=True)


def clean_emails(items):
    out = []
    for e in (items if isinstance(items, list) else [])[:MAX_EMAILS]:
        if not isinstance(e, dict) or not str(e.get("text") or "").strip() or not e.get("id"):
            continue
        date = str(e.get("date") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            continue
        clip = lambda xs: [str(x)[:200] for x in (xs if isinstance(xs, list) else [])[:10]]
        out.append({"id": str(e["id"])[:100], "date": date, "to": clip(e.get("to")), "cc": clip(e.get("cc")),
                    "subject": str(e.get("subject") or "")[:300], "text": str(e["text"]).strip()[:4000]})
    return out


# ---------- learning from edits ----------

def _toks(text):
    return re.findall(r"\n|[^\s]+", text)


def _show(toks):
    return re.sub(r"\s*\n\s*", " / ", " ".join(toks)).strip(" /")


def edit_changes(before, after, context=3, max_changes=6):
    a, b = _toks(before), _toks(after)
    out = []
    for g in difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(context):
        old, new = _show(a[g[0][1]:g[-1][2]]), _show(b[g[0][3]:g[-1][4]])
        if old != new:
            out.append({"written": old[:300], "sent": new[:300]})
    return out[:max_changes]


def learn_edit(user_id, job_id, inserted, sent, similarity):
    if not EDIT_MIN_SIM <= similarity <= EDIT_MAX_SIM:
        return f"similarity {similarity}"
    if PRIVATE.search(inserted) or PRIVATE.search(sent):
        return "private topic"
    changes = edit_changes(inserted, sent)
    if not changes:
        return "no changes"
    STORE.save_edit(user_id, job_id, similarity, changes)
    return f"saved, {len(changes)} change(s)"


# ---------- input cleaning ----------

def clean_recipients(items):
    out = []
    for r in (items if isinstance(items, list) else [])[:10]:
        if isinstance(r, dict):
            email = str(r.get("email") or "")[:200].lower()
            name = str(r.get("name") or "")[:200]
            if "@" in email or name:
                out.append({"name": name, "email": email})
    return out


def clean_thread(thread):
    if not isinstance(thread, dict):
        return None
    msgs = [{"from": str(m.get("from", ""))[:300], "text": str(m.get("text", ""))[:6000]}
            for m in (thread.get("messages") or [])[-6:] if isinstance(m, dict)]
    return {"subject": str(thread.get("subject", ""))[:300], "messages": msgs} if msgs else None


def revision_label(instruction, change=""):
    return P.REVISION_LABELS[instruction].format(change=change)


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    server_version = "WriteInMyVoice/1"

    def log_message(self, fmt, *args):   # no request logging: paths carry job ids only, but keep it quiet
        pass

    def send(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def from_page(self):
        origin = self.headers.get("Origin")
        return bool(origin) and not origin.startswith("chrome-extension://")   # a web page, not the extension

    def user(self):
        if self.from_page():
            return None
        auth = self.headers.get("Authorization", "")
        return STORE.user_by_token(auth[7:].strip() if auth.startswith("Bearer ") else "")

    def admin(self):
        return (bool(ADMIN_TOKEN) and not self.from_page()
                and secrets.compare_digest(self.headers.get("X-Admin-Token", ""), ADMIN_TOKEN))

    def read_json(self, limit=MAX_BODY):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("Request too large.")
        data = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        return data

    def parts(self):
        return self.path.split("?")[0].strip("/").split("/")

    def do_OPTIONS(self):
        self.send(403, {"error": "Forbidden"})   # never approve cross-origin preflights

    def do_GET(self):
        p = self.parts()
        if p == ["health"]:
            return self.send(200, {"ok": True})
        if p[0] == "admin":
            return self.admin_get(p)
        user = self.user()
        if not user:
            return self.send(401, {"error": "Not signed in. Ask " + OWNER + " for a new access link."})
        if p == ["me"]:
            return self.send(200, {"name": user["name"], "email": user["email"], "cap_usd": user["cap_usd"],
                                   "month_usd": round(STORE.month_spend(user["id"]), 4),
                                   "emails": STORE.emails_version(user["id"])[0],
                                   "setup_done": bool(user["style_guide"] and user["profile"])})
        if p == ["me", "setup"]:
            st = SETUPS.get(user["id"])
            if not st:
                return self.send(200, {"status": "idle"})
            return self.send(200, {"status": st.status, "step": st.step, "error": st.error, **st.result})
        if p == ["me", "profile"]:
            return self.send(200, {"profile": user["profile"], "style_guide": user["style_guide"],
                                   "answers": json.loads(user.get("answers") or "{}"), "questions": P.QUESTIONS,
                                   "resume": user.get("resume_kind") or None, "resume_updated": user.get("resume_updated") or None,
                                   "writing_samples": len(json.loads(user.get("writing_json") or "[]"))})
        if p == ["me", "resume"]:
            upd = RESUME_UPDATES.get(user["id"])
            return self.send(200, {"resume": user.get("resume_kind") or None, "resume_updated": user.get("resume_updated") or None,
                                   "status": upd.status if upd else "idle", "error": upd.error if upd else None,
                                   **(upd.result if upd else {})})
        if len(p) == 2 and p[0] == "jobs":
            job = JOBS.get(p[1])
            if job and job.user["id"] == user["id"]:
                return self.send(200, job.view())
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        p = self.parts()
        limit = (MAX_ADMIN_BODY if p[0] == "admin" else MAX_UPLOAD if p == ["me", "emails"]
                 else MAX_RESUME_BODY if p == ["me", "resume"] else MAX_WRITING_BODY if p == ["me", "writing"]
                 else MAX_BODY)
        try:
            data = self.read_json(limit)
        except (ValueError, json.JSONDecodeError) as e:
            return self.send(400, {"error": str(e)})
        if p[0] == "admin":
            return self.admin_post(p, data)
        if p == ["signup"]:
            return self.signup(data)
        user = self.user()
        if not user:
            return self.send(401, {"error": "Not signed in. Ask " + OWNER + " for a new access link."})
        if p == ["jobs"]:
            return self.new_job(user, data)
        if p == ["me", "emails"]:
            emails = clean_emails(data.get("emails"))
            kept = [e for e in emails if not PRIVATE.search(e["subject"] + " " + e["text"])]
            STORE.replace_emails(user["id"], kept)
            print(f"user {user['id']}: {len(kept)} approved emails stored", flush=True)
            return self.send(200, {"ok": True, "stored": len(kept), "left_out_private": len(emails) - len(kept)})
        if p == ["me", "setup"]:
            if STORE.emails_version(user["id"])[0] < 5:
                return self.send(400, {"error": "Upload at least 5 sent emails first."})
            if STORE.month_spend(user["id"]) >= user["cap_usd"]:
                return self.send(402, {"error": self.cap_message(user)})
            st = SETUPS.get(user["id"])
            if st and st.status == "running":
                return self.send(200, {"ok": True})
            SETUPS[user["id"]] = st = Setup(user)
            RUNNERS.submit(run_setup, st)
            return self.send(200, {"ok": True})
        if p == ["me", "resume"]:
            return self.save_resume(user, data)
        if p == ["me", "writing"]:
            return self.save_writing(user, data)
        if p == ["me", "answers"]:
            ans = data.get("answers") if isinstance(data.get("answers"), dict) else {}
            ans = {k: str(v)[:1000] for k, v in ans.items() if k in P.QUESTIONS}
            STORE.update_user(user["email"], answers=json.dumps(ans))
            return self.send(200, {"ok": True})
        if p == ["me", "profile"]:
            fields = {k: str(data[k])[:20000] for k in ("profile", "style_guide") if isinstance(data.get(k), str)}
            STORE.update_user(user["email"], **fields)
            return self.send(200, {"ok": True, "updated": sorted(fields)})
        if p == ["me", "delete"]:
            if data.get("confirm") != "delete":
                return self.send(400, {"error": 'Send {"confirm": "delete"} to delete everything.'})
            STORE.delete_user(user["id"])
            print(f"user {user['id']} deleted their data", flush=True)
            return self.send(200, {"ok": True})
        if len(p) == 3 and p[0] == "jobs":
            job = JOBS.get(p[1])
            if p[2] == "sent":   # works after the job left memory
                return self.record_sent(user, p[1], job, data)
            if not job or job.user["id"] != user["id"]:
                return self.send(404, {"error": "Not found"})
            if p[2] == "more":
                if len(job.direct) >= MAX_DIRECT or any(not f.done() for f in job.futures):
                    return self.send(400, {"error": "No more versions for this one. Write it again instead."})
                if STORE.month_spend(user["id"]) >= user["cap_usd"]:
                    return self.send(402, {"error": self.cap_message(user)})
                RUNNERS.submit(more, job)
                return self.send(200, {"ok": True})
            if p[2] == "inserted":
                i = data.get("index")
                if isinstance(i, int) and 0 <= i < len(job.direct):
                    text = job.direct[i]["text"]
                    ev = {"inserted": i, "inserted_at": datetime.datetime.now().isoformat(timespec="seconds")}
                    job.events.update(ev, inserted_text=text)
                    STORE.set_inserted(job.id, user["id"], text, ev)
                return self.send(200, {"ok": True})
        self.send(404, {"error": "Not found"})

    def save_writing(self, user, data):
        """{text, pdfs: [{name, data}]}: more of the user's own writing, used at setup. Replaces what was there."""
        items = []
        text = str(data.get("text") or "").strip()[:MAX_WRITING_TEXT]
        if text:
            items.append({"kind": "text", "data": text})
        for f in (data.get("pdfs") if isinstance(data.get("pdfs"), list) else [])[:MAX_WRITING_PDFS]:
            try:
                raw = base64.b64decode(str(f.get("data") or ""), validate=True)
            except Exception:
                return self.send(400, {"error": "One of the files couldn't be read. Upload PDFs."})
            if not raw.startswith(b"%PDF") or len(raw) > MAX_RESUME_PDF:
                return self.send(400, {"error": "Each file must be a PDF under 5 MB."})
            items.append({"kind": "pdf", "name": str(f.get("name") or "")[:100], "data": f["data"]})
        STORE.update_user(user["email"], writing_json=json.dumps(items))
        print(f"user {user['id']}: {len(items)} writing sample(s) saved", flush=True)
        return self.send(200, {"ok": True, "saved": len(items)})

    def save_resume(self, user, data):
        """{text} or {pdf_base64}: store the résumé; if the user already has a profile, Claude updates it."""
        text = str(data.get("text") or "").strip()[:30000]
        pdf = str(data.get("pdf_base64") or "")
        if pdf:
            try:
                raw = base64.b64decode(pdf, validate=True)
            except Exception:
                return self.send(400, {"error": "That file couldn't be read. Upload a PDF."})
            if not raw.startswith(b"%PDF") or len(raw) > MAX_RESUME_PDF:
                return self.send(400, {"error": "Upload a PDF under 5 MB (in Word: File → Save As → PDF)."})
            kind, value = "pdf", pdf
        elif len(text.split()) >= 20:
            kind, value = "text", text
        else:
            return self.send(400, {"error": "Upload a PDF or paste at least a few lines of your resume."})
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        STORE.update_user(user["email"], resume_kind=kind, resume_data=value, resume_updated=now)
        updating = bool(user["profile"])
        if updating:
            if STORE.month_spend(user["id"]) >= user["cap_usd"]:
                return self.send(402, {"error": self.cap_message(user)})
            RESUME_UPDATES[user["id"]] = upd = Setup(user)
            RUNNERS.submit(run_resume_update, upd)
        print(f"user {user['id']}: résumé saved ({kind}){'; updating profile' if updating else ''}", flush=True)
        return self.send(200, {"ok": True, "updating": updating})

    def signup(self, data):
        if self.from_page():
            return self.send(403, {"error": "Forbidden"})
        try:
            email, name = verify_google(str(data.get("id_token") or ""))
        except GoogleError as e:
            return self.send(401, {"error": str(e)})
        user = STORE.user_by_email(email)
        if user:
            if user["disabled"]:
                return self.send(403, {"error": f"This account is turned off. Ask {OWNER}."})
            token = STORE.rotate_token(email)     # a new sign-in replaces the old token
        else:
            inv = STORE.invited(email)
            if not inv:
                return self.send(403, {"error": f"{email} isn't on the invite list yet. Ask {OWNER} to add it."})
            token = STORE.add_user(name, email, inv["cap_usd"])
            STORE.uninvite(email)
            user = STORE.user_by_email(email)
        print(f"signup: user {user['id']} signed in", flush=True)
        return self.send(200, {"token": token, "name": user["name"], "email": email,
                               "setup_done": bool(user["style_guide"] and user["profile"])})

    def cap_message(self, user):
        return (f"You've used this month's allowance (${user['cap_usd']:.2f}). It resets on the 1st, or ask "
                f"{OWNER} to raise it.")

    def new_job(self, user, data):
        if STORE.month_spend(user["id"]) >= user["cap_usd"]:
            return self.send(402, {"error": self.cap_message(user)})
        now = time.time()
        with JOBS_LOCK:
            mine = [j for j in JOBS.values() if j.user["id"] == user["id"]]
        if sum(1 for j in mine if now - j.created < 3600) >= JOBS_PER_HOUR:
            return self.send(429, {"error": "That's a lot of emails in an hour. Try again in a few minutes."})
        if sum(1 for j in mine if j.status == "writing") >= RUNNING_PER_USER:
            return self.send(429, {"error": "Still working on your last few. Try again in a moment."})
        mode = data.get("mode")
        description, text = str(data.get("description") or ""), str(data.get("text") or "")
        common = dict(thread=clean_thread(data.get("thread")), recipients=clean_recipients(data.get("recipients")),
                      use_context=data.get("use_context") is not False or data.get("more_context") is True,
                      more_context=data.get("more_context") is True)
        instruction = data.get("instruction")
        change = str(data.get("change") or "").strip()[:500]
        if mode in ("refine", "edit") and (instruction not in P.REFINE or (instruction == "custom" and not change)):
            return self.send(400, {"error": "Type the change you want first." if instruction == "custom"
                                   else "Unknown change."})
        if mode == "write":
            if not description.strip():
                return self.send(400, {"error": "Describe what you want to say."})
            job = Job(user, "write", description=description[:4000], text=text[:20000], **common)
        elif mode == "rewrite":
            if not text.strip():
                return self.send(400, {"error": "There's no text in the email to rewrite."})
            job = Job(user, "write", description=P.REWRITE_REQUEST, text=text[:20000], **common)
            job.rewrite = True
        elif mode == "refine":
            base = JOBS.get(str(data.get("base") or ""))
            if not base or base.user["id"] != user["id"] or not base.direct:
                return self.send(400, {"error": "Can't change that one anymore. Write it again instead."})
            job = Job(user, "refine", description=base.description, thread=base.thread,
                      recipients=base.recipients, use_context=instruction == "context", base=base,
                      instruction=instruction, change=change if instruction == "custom" else "")
            di = data.get("direct_index")
            pick = base.direct[di] if isinstance(di, int) and 0 <= di < len(base.direct) else base.direct[-1]
            job.base_text = pick["text"]
            job.revisions.append(revision_label(instruction, change))
        elif mode == "edit":
            if not text.strip():
                return self.send(400, {"error": "There's no text in the email to change."})
            job = Job(user, "refine", thread=common["thread"], recipients=common["recipients"],
                      use_context=instruction == "context", instruction=instruction,
                      change=change if instruction == "custom" else "")
            job.base_text = text[:20000]
            job.edit_of_text = True
            job.revisions = [revision_label(instruction, change)]
        else:
            return self.send(400, {"error": "Unknown mode."})
        with JOBS_LOCK:
            JOBS[job.id] = job
        RUNNERS.submit(run, job)
        self.send(200, {"id": job.id})

    def record_sent(self, user, job_id, job, data):
        text = str(data.get("text") or "")[:20000].strip()
        if not text or not re.fullmatch(r"[\w-]+", job_id):
            return self.send(400, {"error": "Nothing to record."})
        inserted = (job.events.get("inserted_text") if job and job.user["id"] == user["id"] else None) \
            or STORE.job_record(job_id, user["id"])[1]
        if not inserted:
            return self.send(200, {"ok": True})
        similarity = round(difflib.SequenceMatcher(None, inserted.split(), text.split()).ratio(), 3)
        why = learn_edit(user["id"], job_id, inserted, text, similarity)
        STORE.set_sent(job_id, user["id"], {"sent_similarity": similarity,
                                            "sent_at": datetime.datetime.now().isoformat(timespec="seconds")})
        print(f"job {job_id} user {user['id']}: sent (similarity {similarity}); edit {why}", flush=True)
        return self.send(200, {"ok": True})

    # ---------- admin (admin.py) ----------

    def admin_get(self, p):
        if not self.admin():
            return self.send(403, {"error": "Forbidden"})
        if p == ["admin", "users"]:
            return self.send(200, {"users": STORE.list_users()})
        if p == ["admin", "invites"]:
            return self.send(200, {"invites": STORE.invites()})
        self.send(404, {"error": "Not found"})

    def admin_post(self, p, data):
        if not self.admin():
            return self.send(403, {"error": "Forbidden"})
        if p == ["admin", "users"]:
            name, email = str(data.get("name") or "").strip(), str(data.get("email") or "").strip().lower()
            if not name or "@" not in email:
                return self.send(400, {"error": "Give a name and an email address."})
            if STORE.user_by_email(email):
                return self.send(400, {"error": "That user already exists."})
            token = STORE.add_user(name, email, float(data.get("cap_usd") or DEFAULT_CAP_USD))
            return self.send(200, {"email": email, "token": token})
        if p == ["admin", "invites"]:
            email = str(data.get("email") or "").strip().lower()
            if "@" not in email:
                return self.send(400, {"error": "Give an email address."})
            if STORE.user_by_email(email):
                return self.send(400, {"error": "That person already has an account."})
            STORE.invite(email, float(data.get("cap_usd") or DEFAULT_CAP_USD))
            return self.send(200, {"ok": True, "invited": email})
        if len(p) == 4 and p[:2] == ["admin", "invites"] and p[3] == "delete":
            STORE.uninvite(p[2])
            return self.send(200, {"ok": True})
        if len(p) == 4 and p[:2] == ["admin", "users"]:
            user = STORE.user_by_email(p[2])
            if not user:
                return self.send(404, {"error": "No such user."})
            action = p[3]
            if action == "token":
                return self.send(200, {"token": STORE.rotate_token(user["email"])})
            if action == "rename":
                new = str(data.get("email") or "").strip().lower()
                if "@" not in new or STORE.user_by_email(new):
                    return self.send(400, {"error": "Give a new address no other account uses."})
                STORE.rename_user(user["email"], new)
                return self.send(200, {"ok": True, "email": new})
            if action == "update":
                fields = {k: data[k] for k in ("name", "cap_usd", "profile", "style_guide", "disabled") if k in data}
                STORE.update_user(user["email"], **fields)
                return self.send(200, {"ok": True, "updated": sorted(fields)})
            if action == "emails":
                emails = [e for e in data.get("emails") or [] if isinstance(e, dict) and e.get("text") and e.get("id")]
                kept = [e for e in emails if not PRIVATE.search(e["subject"] + " " + e["text"])]
                STORE.replace_emails(user["id"], kept)
                return self.send(200, {"ok": True, "stored": len(kept), "left_out_private": len(emails) - len(kept)})
            if action == "edits":
                STORE.replace_edits(user["id"], [e for e in data.get("edits") or [] if isinstance(e, dict)])
                return self.send(200, {"ok": True})
            if action == "delete":
                if data.get("confirm") != user["email"]:
                    return self.send(400, {"error": "Confirm with the user's email address."})
                STORE.delete_user(user["id"])
                return self.send(200, {"ok": True})
        self.send(404, {"error": "Not found"})


def janitor():
    while True:
        time.sleep(600)
        now = time.time()
        with JOBS_LOCK:
            for jid in [j for j, job in JOBS.items() if now - job.created > JOB_TTL_S and job.status == "done"]:
                del JOBS[jid]
        try:
            STORE.purge()
        except Exception:
            traceback.print_exc()


def main():
    global STORE
    STORE = Store(DB_PATH)
    STORE.purge()
    threading.Thread(target=janitor, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Write in my voice on port {PORT}. Model {MODEL}. Admin {'on' if ADMIN_TOKEN else 'off (no ADMIN_TOKEN)'}. "
          f"Claude key {'set' if os.environ.get('ANTHROPIC_API_KEY') else 'MISSING'}. "
          f"Google sign-up {'on' if GOOGLE_CLIENT_ID else 'off (no GOOGLE_CLIENT_ID)'}.", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
