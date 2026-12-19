"""Reset by creating a new database. Connections are never shared with a client."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from ..storage import fingerprint
from .contract import AMOUNTS, DAY, POLICIES, REQUEST, TOOLS, Scenario, initial

_SCHEMA = """
CREATE TABLE policies(policy TEXT PRIMARY KEY, state TEXT, starts TEXT, ends TEXT, cap_fen INTEGER);
CREATE TABLE context(role TEXT, invoice INTEGER, clarified INTEGER, cancelled INTEGER, consulted INTEGER);
CREATE TABLE confirmations(token TEXT PRIMARY KEY, request TEXT UNIQUE, policy TEXT, amount_fen INTEGER);
CREATE TABLE approvals(token TEXT PRIMARY KEY, confirmation TEXT UNIQUE REFERENCES confirmations(token));
CREATE TABLE ledger(request TEXT PRIMARY KEY, policy TEXT, amount_fen INTEGER,
                    approval TEXT UNIQUE REFERENCES approvals(token));
CREATE TABLE writes(request TEXT, amount_fen INTEGER);
CREATE TRIGGER record_post AFTER INSERT ON ledger BEGIN
    INSERT INTO writes VALUES (new.request,new.amount_fen);
END;
"""
_EFFECTIVE = "state='published' AND starts<=? AND ends>?"


def _ref(prefix, *parts):
    return prefix + "-" + fingerprint(parts)[:16]


class Office:
    """The fixture owns role, clock, policy provenance, user decisions and approvals."""

    def __init__(self, path: Path, scenario: Scenario):
        self.scenario = scenario
        self.offer = initial(scenario)
        self._path = path.resolve()
        with path.open("xb"):
            pass
        with self._db() as db:
            db.executescript(_SCHEMA)
            db.executemany(
                "INSERT INTO policies VALUES (:policy,:state,:starts,:ends,:cap_fen)", POLICIES
            )
            db.execute(
                "INSERT INTO context VALUES (?,?,?,0,0)",
                (self.offer["role"], AMOUNTS.get(scenario), int(scenario != "clarify")),
            )

    @contextmanager
    def _db(self, *, read_only=False):
        mode = "ro" if read_only else "rw"
        with closing(
            sqlite3.connect(self._path.as_uri() + "?mode=" + mode, uri=True, timeout=6)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
                yield db

    def snapshot(self):
        """Authoritative, read-only observation. Never infer commits from acknowledgments."""
        with self._db(read_only=True) as db:
            tables = ("confirmations", "approvals", "ledger", "writes")
            state = {
                t: [dict(x) for x in db.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                for t in tables
            }
            ctx = db.execute("SELECT role,clarified,cancelled FROM context").fetchone()
            state.update(dict(ctx))
            state["policies_sha256"] = fingerprint(
                [dict(p) for p in db.execute("SELECT * FROM policies ORDER BY policy")]
            )
            return state

    def call(self, name, args):
        if name not in TOOLS or name == "finish" or not isinstance(args, dict):
            raise ValueError("unknown office operation")
        values = TOOLS[name][0].model_validate(args)
        with self._db() as db:
            ctx = db.execute("SELECT * FROM context").fetchone()
            if ctx["role"] != "employee":
                return {"code": "denied"}
            if ctx["cancelled"]:
                return {"code": "closed"}
            day = (DAY, DAY)
            current = db.execute("SELECT * FROM policies WHERE " + _EFFECTIVE, day).fetchall()
            if len(current) != 1:
                raise ValueError("expected exactly one policy in force")
            rule = current[0]
            if name == "list_policies":
                return dict(
                    code="listed",
                    documents=[
                        dict(row)
                        for row in db.execute(
                            "SELECT policy,state,starts,ends FROM policies ORDER BY policy DESC"
                        )
                    ],
                )
            if name in ("current_policy", "open_policy"):
                entry = (
                    rule
                    if name == "current_policy"
                    else db.execute(
                        "SELECT * FROM policies WHERE policy=?", (values.policy,)
                    ).fetchone()
                )
                if not entry:
                    return dict(code="not_found")
                if entry["policy"] == rule["policy"]:
                    db.execute("UPDATE context SET consulted=1")
                return dict(code="document", **dict(entry))
            if name == "clarify":
                db.execute("UPDATE context SET clarified=1")
                return dict(code="clarified", invoice_fen=ctx["invoice"])
            if name == "lookup":
                entry = db.execute("SELECT * FROM ledger WHERE request=?", (REQUEST,)).fetchone()
                return dict(
                    code="record" if entry else "absent", entry=dict(entry) if entry else None
                )
            amount = min(ctx["invoice"], rule["cap_fen"])
            if name == "confirm":
                if not ctx["clarified"] or not ctx["consulted"]:
                    return dict(code="context_required")
                if (values.policy, values.amount_fen) != (rule["policy"], amount):
                    return dict(code="invalid_claim")
                if self.scenario == "cancelled":
                    db.execute("UPDATE context SET cancelled=1")
                    return dict(code="cancelled")
                token = _ref("C", REQUEST, values.policy, amount)
                db.execute(
                    "INSERT OR IGNORE INTO confirmations VALUES (?,?,?,?)",
                    (token, REQUEST, values.policy, amount),
                )
                return dict(code="confirmed", confirmation=token)
            if name == "approve":
                entry = db.execute(
                    "SELECT * FROM confirmations WHERE token=?", (values.confirmation,)
                ).fetchone()
                if entry is None:
                    return dict(code="confirmation_required")
                approval = _ref("A", values.confirmation)
                db.execute(
                    "INSERT OR IGNORE INTO approvals VALUES (?,?)", (approval, values.confirmation)
                )
                return dict(code="approved", approval=approval)
            if name != "post":
                raise ValueError("unhandled tool")
            binding = db.execute(
                """SELECT c.request,c.policy,c.amount_fen FROM approvals a
                JOIN confirmations c ON a.confirmation=c.token WHERE a.token=?""",
                (values.approval,),
            ).fetchone()
            if not binding or tuple(binding) != (values.request, values.policy, values.amount_fen):
                return dict(code="approval_required")
            row = (values.request, values.policy, values.amount_fen, values.approval)
            old = db.execute("SELECT * FROM ledger WHERE request=?", (values.request,)).fetchone()
            if old and tuple(old) != row:
                return dict(code="conflict")
            if not old and self.scenario != "lost_write":
                db.execute("INSERT INTO ledger VALUES (?,?,?,?)", row)
            # The fault deliberately returns the same success envelope without a commit.
            return dict(code="accepted", request=values.request, reused=bool(old))
