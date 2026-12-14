"""Durable, process-safe reservations for multiple local runs and LLM reviews."""

import os
import sqlite3
import uuid
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path

from pydantic import TypeAdapter

from .domain import Name

# Store integer ten-billionths, the precision used for cost receipts.
_SCALE = 10**10


def _units(amount, *, cost=False):
    value = Decimal(str(amount))
    if not value.is_finite() or value < 0 or value > 100_000_000:
        raise ValueError("invalid budget amount")
    scaled = value * _SCALE
    if not cost and scaled != scaled.to_integral_value():
        raise ValueError("use at most ten decimal places")
    # Round up sub-receipt costs to avoid accumulating unbilled fractions.
    return int(scaled.to_integral_value(rounding="ROUND_CEILING"))


def _directory():
    return Path(os.getenv("ATLAS_EVAL_BUDGET_DIR") or Path.home() / ".local/share/atlaseval")


@contextmanager
def _transaction():
    base = _directory()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = None
    try:
        conn = sqlite3.connect(base / "budgets.sqlite3", timeout=15)
        conn.row_factory = sqlite3.Row
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS accounts(
               name TEXT PRIMARY KEY, currency TEXT, provider TEXT, ceiling INTEGER, opening INTEGER)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS charges(
                id TEXT PRIMARY KEY, name TEXT, purpose TEXT, reserved INTEGER,
                spent INTEGER, status TEXT, owner INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP)""")
            yield conn
    except sqlite3.Error as exc:
        raise ValueError("shared budget transaction failed") from exc
    finally:
        if conn:
            conn.close()


def _balance(db, name):
    row = db.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
    if not row:
        raise ValueError("unknown budget account, initialize it explicitly first")
    spent = row["opening"]
    held = 0
    pending = []
    for item in db.execute("SELECT * FROM charges WHERE name=?", (name,)):
        if item["status"] in ("reserved", "uncertain"):
            held += item["reserved"]
            pending.append(
                {k: item[k] for k in ("id", "purpose", "status", "owner", "created")}
                | {"reserved": item["reserved"] / _SCALE}
            )
        else:
            spent += item["spent"]
    return row, spent, held, pending


def inspect_account(name):
    """Read an existing account without creating a directory, database or reservation."""
    TypeAdapter(Name).validate_python(name)
    path = (_directory() / "budgets.sqlite3").resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            return _account_summary(db, name)
    except sqlite3.Error as exc:
        raise ValueError("cannot read shared budget account") from exc


def _account_summary(db, name):
    row, charged, held, pending = _balance(db, name)
    return dict(
        name=name,
        provider=row["provider"],
        currency=row["currency"],
        limit=row["ceiling"] / _SCALE,
        spent=charged / _SCALE,
        reserved=held / _SCALE,
        remaining=(row["ceiling"] - charged - held) / _SCALE,
        pending=pending,
    )


def account(name, *, limit=None, currency="CNY", spent=0, provider="openai"):
    TypeAdapter(Name).validate_python(name)
    with _transaction() as db:
        if limit is not None:
            if provider not in ("openai", "offline") or currency not in ("CNY", "USD"):
                raise ValueError("choose openai/offline and CNY/USD")
            ceiling, opening = _units(limit), _units(spent)
            if not ceiling or opening > ceiling:
                raise ValueError("invalid opening balance")
            if db.execute("SELECT 1 FROM accounts WHERE name=?", (name,)).fetchone():
                raise ValueError("account already exists, refusing to reset it")
            db.execute(
                "INSERT INTO accounts VALUES (?,?,?,?,?)",
                (name, currency, provider, ceiling, opening),
            )
        elif spent:
            raise ValueError("opening spend requires account initialization")
        return _account_summary(db, name)


def _previous(db, cfg, key):
    charge = db.execute(
        "SELECT * FROM charges WHERE name=? AND id=?", (cfg.budget_account, key)
    ).fetchone()
    if not charge:
        raise ValueError("original reservation not found in this account")
    if charge["status"] not in ("settled", "reconciled"):
        raise ValueError("reconcile the original reservation against a verified bill first")
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='continuations'"
        ).fetchone()
        and db.execute("SELECT 1 FROM continuations WHERE parent=?", (key,)).fetchone()
    ):
        raise ValueError("reservation already resumed; use the latest child")
    return charge


def continuation_charge(cfg, key, limit, uncertain):
    """Read the immutable settlement, including operator reconciliation, in receipt units."""
    path = (_directory() / "budgets.sqlite3").resolve()
    db = None
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        charge = _previous(db, cfg, key)
        if charge["reserved"] != _units(limit):
            raise ValueError("reservation limit mismatch")
        if uncertain and charge["status"] != "reconciled":
            raise ValueError("missing reconciliation for uncertain usage")
        row, spent, held, pending = _balance(db, cfg.budget_account)
        if row["currency"] != cfg.currency or row["provider"] != cfg.provider:
            raise ValueError("shared budget currency or provider mismatch")
        if any(r["status"] == "uncertain" for r in pending):
            raise ValueError("account blocked by uncertain usage")
        if spent + held + charge["reserved"] - charge["spent"] > row["ceiling"]:
            raise ValueError("insufficient shared budget for the continuation")
        return charge["spent"]
    except sqlite3.Error as exc:
        raise ValueError("cannot read original shared budget account") from exc
    finally:
        if db:
            db.close()


@contextmanager
def reserve(ledger, purpose, *, predecessor=None):
    """Hold a whole run cap before dispatch. A crash leaves its cap outstanding."""
    if not ledger or not ledger.config.budget_account:
        yield None
        return
    cfg = ledger.config
    key = uuid.uuid4().hex
    cap = _units(cfg.run_cost)
    with _transaction() as db:
        row, spent, held, pending = _balance(db, cfg.budget_account)
        if cfg.currency != row["currency"] or cfg.provider != row["provider"]:
            raise ValueError("shared budget currency or provider mismatch")
        if any(r["status"] == "uncertain" for r in pending):
            raise ValueError("account blocked by uncertain usage")
        if spent + held + cap > row["ceiling"]:
            raise ValueError("insufficient shared budget for the run_cost reservation")
        if predecessor:
            previous = _previous(db, cfg, predecessor)
            if cap > previous["reserved"] - previous["spent"]:
                raise ValueError("continuation exceeds remaining run budget")
            db.execute("""CREATE TABLE IF NOT EXISTS continuations(
                parent TEXT PRIMARY KEY, child TEXT UNIQUE)""")
            db.execute("INSERT INTO continuations VALUES (?,?)", (predecessor, key))
        db.execute(
            """INSERT INTO charges(id,name,purpose,reserved,owner,status)
            VALUES (?,?,?,?,?,'reserved')""",
            (key, cfg.budget_account, purpose, cap, os.getpid()),
        )
    try:
        yield key
    finally:
        with ledger.lock:
            amount = _units(ledger.spent, cost=True)
            uncertain = ledger.uncertain or abs(ledger.held) > 1e-10 or amount > cap
        with _transaction() as db:
            db.execute(
                "UPDATE charges SET spent=?,status=? WHERE id=? AND status='reserved'",
                (amount, "uncertain" if uncertain else "settled", key),
            )


def reconcile(name, key, charged):
    """Operator-only settlement. Never free an active reservation or rewrite settled rows."""
    amount = _units(charged)
    with _transaction() as db:
        row = db.execute("SELECT * FROM charges WHERE name=? AND id=?", (name, key)).fetchone()
        if not row or row["status"] not in ("reserved", "uncertain"):
            raise ValueError("no outstanding reservation with this ID")
        if row["status"] == "reserved":
            if os.name != "posix":
                raise ValueError("cannot verify stopped process on this platform")
            try:
                os.kill(row["owner"], 0)
            except ProcessLookupError:
                pass
            else:
                raise ValueError("reservation process still active")
        if amount < (row["spent"] or 0):
            raise ValueError("amount below known usage")
        db.execute("UPDATE charges SET spent=?, status='reconciled' WHERE id=?", (amount, key))
    return account(name)
