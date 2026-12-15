"""Storage for the hosted server: one SQLite file (on a Fly volume in production).

Per user: account (name, email, hashed access token, monthly cap), profile, style guide,
sent emails (the ones they approved at sign-up), edits learned at Send, and usage by month.
Job records keep timings and costs only; an inserted email's text is kept until it's sent
(to learn from the user's edits) and dropped after INSERTED_TTL_DAYS either way.
"""
import datetime
import hashlib
import json
import secrets
import sqlite3
import threading

INSERTED_TTL_DAYS = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    cap_usd REAL NOT NULL,
    profile TEXT NOT NULL DEFAULT '',
    style_guide TEXT NOT NULL DEFAULT '',
    disabled INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    email TEXT PRIMARY KEY,
    cap_usd REAL NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS emails (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    date TEXT NOT NULL,
    to_json TEXT NOT NULL,
    cc_json TEXT NOT NULL,
    subject TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (user_id, id)
);
CREATE TABLE IF NOT EXISTS edits (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_id TEXT NOT NULL,
    date TEXT NOT NULL,
    similarity REAL NOT NULL,
    changes_json TEXT NOT NULL,
    PRIMARY KEY (user_id, job_id)
);
CREATE TABLE IF NOT EXISTS usage (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    month TEXT NOT NULL,
    cost_usd REAL NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, month)
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created TEXT NOT NULL,
    record_json TEXT NOT NULL,
    inserted_text TEXT,
    sent_at TEXT
);
"""


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def month_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m")


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)
        self.migrate()
        self.lock = threading.Lock()

    def migrate(self):
        """Columns added after the first deploy (Dec 10, 2026: full setup with labels and questionnaire)."""
        have = lambda t: {r[1] for r in self.db.execute(f"PRAGMA table_info({t})")}
        for col, kind in (("audience", "TEXT"), ("tone", "TEXT"), ("purpose", "TEXT"), ("ai_written", "INTEGER")):
            if col not in have("emails"):
                self.db.execute(f"ALTER TABLE emails ADD COLUMN {col} {kind}")
        for col, kind in (("answers", "TEXT NOT NULL DEFAULT ''"), ("examples_json", "TEXT NOT NULL DEFAULT '[]'"),
                          ("resume_kind", "TEXT NOT NULL DEFAULT ''"), ("resume_data", "TEXT NOT NULL DEFAULT ''"),
                          ("resume_updated", "TEXT NOT NULL DEFAULT ''"),
                          ("writing_json", "TEXT NOT NULL DEFAULT '[]'")):
            if col not in have("users"):
                self.db.execute(f"ALTER TABLE users ADD COLUMN {col} {kind}")
        self.db.commit()

    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchall()
            self.db.commit()
        return (rows[0] if rows else None) if one else rows

    # ---------- users ----------

    def add_user(self, name, email, cap_usd):
        token = secrets.token_urlsafe(32)
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        self.q("INSERT INTO users (email, name, token_hash, cap_usd, created) VALUES (?, ?, ?, ?, ?)",
               (email.lower(), name, token_hash(token), cap_usd, now))
        return token

    # ---------- invites (sign-up with Google is allowed only for these addresses) ----------

    def invite(self, email, cap_usd):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        self.q("INSERT OR REPLACE INTO invites (email, cap_usd, created) VALUES (?, ?, ?)", (email.lower(), cap_usd, now))

    def invited(self, email):
        row = self.q("SELECT * FROM invites WHERE email = ?", (email.lower(),), one=True)
        return dict(row) if row else None

    def uninvite(self, email):
        self.q("DELETE FROM invites WHERE email = ?", (email.lower(),))

    def invites(self):
        return [dict(r) for r in self.q("SELECT * FROM invites ORDER BY created")]

    def rotate_token(self, email):
        token = secrets.token_urlsafe(32)
        self.q("UPDATE users SET token_hash = ? WHERE email = ?", (token_hash(token), email.lower()))
        return token if self.user_by_email(email) else None

    def user_by_token(self, token):
        if not token:
            return None
        row = self.q("SELECT * FROM users WHERE token_hash = ? AND disabled = 0", (token_hash(token),), one=True)
        return dict(row) if row else None

    def user_by_email(self, email):
        row = self.q("SELECT * FROM users WHERE email = ?", (email.lower(),), one=True)
        return dict(row) if row else None

    def update_user(self, email, **fields):
        allowed = {"name", "cap_usd", "profile", "style_guide", "disabled", "answers", "examples_json",
                   "resume_kind", "resume_data", "resume_updated", "writing_json"}
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if sets:
            self.q(f"UPDATE users SET {', '.join(k + ' = ?' for k, _ in sets)} WHERE email = ?",
                   [v for _, v in sets] + [email.lower()])

    def rename_user(self, email, new_email):
        """Change the address an account is filed under (its token, data and usage stay the same)."""
        self.q("UPDATE users SET email = ? WHERE email = ?", (new_email.lower(), email.lower()))

    def delete_user(self, user_id):
        self.q("DELETE FROM users WHERE id = ?", (user_id,))

    def list_users(self):
        month = month_now()
        rows = self.q("""SELECT u.id, u.email, u.name, u.cap_usd, u.disabled, u.created,
                                COALESCE(g.cost_usd, 0) AS month_usd, COALESCE(g.calls, 0) AS month_calls,
                                (SELECT COUNT(*) FROM emails e WHERE e.user_id = u.id) AS emails,
                                (SELECT COUNT(*) FROM edits d WHERE d.user_id = u.id) AS edits,
                                length(u.profile) AS profile_chars, length(u.style_guide) AS style_chars,
                                u.resume_kind AS resume
                         FROM users u LEFT JOIN usage g ON g.user_id = u.id AND g.month = ?
                         ORDER BY u.id""", (month,))
        return [{**dict(r), **self.sent_report(r["id"])} for r in rows]

    # ---------- sent emails ----------

    def replace_emails(self, user_id, emails):
        with self.lock:
            self.db.execute("DELETE FROM emails WHERE user_id = ?", (user_id,))
            self.db.executemany(
                "INSERT OR REPLACE INTO emails (user_id, id, date, to_json, cc_json, subject, text) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(user_id, str(e["id"]), str(e["date"])[:10], json.dumps(list(e.get("to") or [])),
                  json.dumps(list(e.get("cc") or [])), str(e.get("subject") or ""), str(e["text"])) for e in emails])
            self.db.commit()

    def emails(self, user_id):
        rows = self.q("SELECT id, date, to_json, cc_json, subject, text, audience, tone, purpose, ai_written "
                      "FROM emails WHERE user_id = ? ORDER BY date", (user_id,))
        return [{"id": r["id"], "date": r["date"], "to": json.loads(r["to_json"]), "cc": json.loads(r["cc_json"]),
                 "subject": r["subject"], "text": r["text"], "audience": r["audience"], "tone": r["tone"],
                 "purpose": r["purpose"], "ai_written": bool(r["ai_written"])} for r in rows]

    def set_labels(self, user_id, labels):
        """labels: [{id, audience, tone, purpose, ai_written}] from Claude at setup."""
        with self.lock:
            self.db.executemany(
                "UPDATE emails SET audience = ?, tone = ?, purpose = ?, ai_written = ? WHERE user_id = ? AND id = ?",
                [(l["audience"], l["tone"], l["purpose"][:80], 1 if l["ai_written"] else 0, user_id, l["id"])
                 for l in labels])
            self.db.commit()

    def sent_report(self, user_id):
        """How the user's sent emails compare with what was put in: count and average similarity."""
        rows = self.q("SELECT record_json FROM jobs WHERE user_id = ? AND sent_at IS NOT NULL", (user_id,))
        sims = [json.loads(r["record_json"]).get("sent_similarity") for r in rows]
        sims = [x for x in sims if isinstance(x, (int, float))]
        return {"sent": len(sims), "avg_similarity": round(sum(sims) / len(sims), 3) if sims else None,
                "edited": sum(1 for x in sims if x < 0.995)}

    def emails_version(self, user_id):
        r = self.q("SELECT COUNT(*) AS n, MAX(date) AS d, SUM(length(text)) AS c FROM emails WHERE user_id = ?",
                   (user_id,), one=True)
        return (r["n"], r["d"], r["c"])

    # ---------- edits ----------

    def save_edit(self, user_id, job_id, similarity, changes):
        self.q("INSERT OR REPLACE INTO edits (user_id, job_id, date, similarity, changes_json) VALUES (?, ?, ?, ?, ?)",
               (user_id, job_id, datetime.date.today().isoformat(), similarity, json.dumps(changes)))

    def recent_edits(self, user_id, n):
        rows = self.q("SELECT changes_json FROM edits WHERE user_id = ? ORDER BY date DESC, rowid DESC LIMIT ?",
                      (user_id, n))
        return [json.loads(r["changes_json"]) for r in rows]

    def replace_edits(self, user_id, edits):
        with self.lock:
            self.db.execute("DELETE FROM edits WHERE user_id = ?", (user_id,))
            self.db.executemany(
                "INSERT OR REPLACE INTO edits (user_id, job_id, date, similarity, changes_json) VALUES (?, ?, ?, ?, ?)",
                [(user_id, str(e["id"]), str(e.get("date") or datetime.date.today().isoformat()),
                  float(e.get("similarity") or 0), json.dumps(e.get("changes") or [])) for e in edits])
            self.db.commit()

    # ---------- usage ----------

    def add_usage(self, user_id, cost_usd):
        self.q("""INSERT INTO usage (user_id, month, cost_usd, calls) VALUES (?, ?, ?, 1)
                  ON CONFLICT(user_id, month) DO UPDATE SET cost_usd = cost_usd + excluded.cost_usd, calls = calls + 1""",
               (user_id, month_now(), cost_usd))

    def month_spend(self, user_id):
        r = self.q("SELECT cost_usd FROM usage WHERE user_id = ? AND month = ?", (user_id, month_now()), one=True)
        return r["cost_usd"] if r else 0.0

    # ---------- jobs ----------

    def save_job(self, job_id, user_id, record):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        self.q("""INSERT INTO jobs (id, user_id, created, record_json) VALUES (?, ?, ?, ?)
                  ON CONFLICT(id) DO UPDATE SET record_json = excluded.record_json""",
               (job_id, user_id, now, json.dumps(record)))

    def job_record(self, job_id, user_id):
        r = self.q("SELECT record_json, inserted_text FROM jobs WHERE id = ? AND user_id = ?", (job_id, user_id), one=True)
        return (json.loads(r["record_json"]), r["inserted_text"]) if r else (None, None)

    def set_inserted(self, job_id, user_id, text, record_fields):
        rec, _ = self.job_record(job_id, user_id)
        rec = {**(rec or {}), **record_fields}
        self.save_job(job_id, user_id, rec)
        self.q("UPDATE jobs SET inserted_text = ?, sent_at = NULL WHERE id = ? AND user_id = ?", (text, job_id, user_id))

    def set_sent(self, job_id, user_id, record_fields):
        rec, _ = self.job_record(job_id, user_id)
        if rec is None:
            return
        self.save_job(job_id, user_id, {**rec, **record_fields})
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        self.q("UPDATE jobs SET inserted_text = NULL, sent_at = ? WHERE id = ? AND user_id = ?", (now, job_id, user_id))

    def purge(self):
        """Drop inserted texts older than INSERTED_TTL_DAYS (the email was never sent, or long ago)."""
        cutoff = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(days=INSERTED_TTL_DAYS)).isoformat(timespec="seconds")
        self.q("UPDATE jobs SET inserted_text = NULL WHERE created < ? AND inserted_text IS NOT NULL", (cutoff,))
