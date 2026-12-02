"""All SQL lives here. Functions take a sqlite3 connection opened by app.db."""

import calendar
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date as Date

from app.money import MAX_CENTS


OPENING_PAYEE = "Opening balance"
KINDS = ("all", "payments", "deposits")
DRAFT_DATE, DRAFT_BALANCE = "rec_end_date", "rec_balance_cents"
# The statement Claude read for the in-progress reconcile (see statement_ai.to_statement).
DRAFT_STATEMENT = "rec_statement"


def _like_contains(text: str) -> str:
    """LIKE pattern matching text anywhere, with wildcards escaped (use ESCAPE '\\')."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def clean_text(value: str | None) -> str | None:
    """Strip surrounding whitespace; blank strings become None."""
    if value is None:
        return None
    value = value.strip()
    return value or None


@dataclass
class TxnInput:
    date: str
    payee: str
    amount_cents: int
    verified: bool = False
    number: str | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        self.payee = clean_text(self.payee) or ""
        self.number = clean_text(self.number)
        self.note = clean_text(self.note)
        if not self.payee:
            raise ValueError("Payee is required")
        Date.fromisoformat(self.date)  # raises ValueError if malformed


@dataclass
class BillInput:
    payee: str
    amount_cents: int | None  # positive (every bill is a payment); None when it varies
    day: int | None  # None when the bill asks for its date and has no usual day
    times: int = 1  # payments a month: 1 or 2
    day2: int | None = None  # the second payment's day, when times is 2
    ask: bool = False  # ticking it asks for the date, amount and check number (day, if set, is the usual date)
    elsewhere: bool = False  # paid from another account: ticking it only marks it paid
    sometimes: bool = False  # not due every month: ticking it can mark the month "nothing due"

    def __post_init__(self) -> None:
        self.payee = clean_text(self.payee) or ""
        if not self.payee:
            raise ValueError("Payee is required")
        if self.elsewhere:
            self.ask = False  # nothing goes in the register, so there's nothing to ask
        if self.amount_cents is None:
            if not (self.ask or self.elsewhere):
                raise ValueError("A bill added right away needs an amount")
        elif not 0 < self.amount_cents <= MAX_CENTS:
            raise ValueError("Amount is out of range")
        if self.times not in (1, 2):
            raise ValueError("A bill comes out once or twice a month")
        if self.times == 1:
            self.day2 = None
        days = [self.day] + ([self.day2] if self.times == 2 else [])
        if self.ask and all(d is None for d in days):
            return  # no usual day: the sheet asks for the date every time
        if not all(d is not None and 1 <= d <= 31 for d in days):
            raise ValueError("Day must be 1 to 31")


@dataclass
class PlanLine:
    label: str  # may be blank: Add line saves before anything is typed
    amount_cents: int | None  # positive, money going out; None when not counted
    note: str | None

    def __post_init__(self) -> None:
        self.label = clean_text(self.label) or ""
        self.note = clean_text(self.note)
        if self.amount_cents is not None and not 0 <= self.amount_cents <= MAX_CENTS:
            raise ValueError("Amount is out of range")


JOINT_SCHEDULES = ("semimonthly", "biweekly", "weekly", "monthly")
JOINT_EVERY = (1, 2, 3, 6, 12)


@dataclass
class JointDeposit:
    name: str  # may be blank: Add person saves before anything is typed
    amount_cents: int  # put into the joint account from each paycheck
    schedule: str  # how often they're paid: one of JOINT_SCHEDULES
    payday: str | None  # one known payday (YYYY-MM-DD), for biweekly or weekly pay

    def __post_init__(self) -> None:
        self.name = clean_text(self.name) or ""
        if not 0 <= self.amount_cents <= MAX_CENTS:
            raise ValueError("Amount is out of range")
        if self.schedule not in JOINT_SCHEDULES:
            raise ValueError(f"No such schedule: {self.schedule!r}")
        if self.payday is not None:
            self.payday = Date.fromisoformat(self.payday).isoformat()


@dataclass
class JointBill:
    name: str  # may be blank, like a new deposit
    amount_cents: int  # as billed, every `every` months
    every: int  # one of JOINT_EVERY
    estimate: bool  # the amount is a guess (a utility that varies)
    note: str | None

    def __post_init__(self) -> None:
        self.name = clean_text(self.name) or ""
        self.note = clean_text(self.note)
        if not 0 <= self.amount_cents <= MAX_CENTS:
            raise ValueError("Amount is out of range")
        if self.every not in JOINT_EVERY:
            raise ValueError(f"Not a billing interval: {self.every!r}")


# --- Settings / setup ---


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, clean_text(value) or ""),
    )


def is_setup(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone() is not None


def setup(conn: sqlite3.Connection, account_name: str, opening_cents: int, on_date: str) -> None:
    Date.fromisoformat(on_date)
    with conn:
        conn.execute("BEGIN")
        set_setting(conn, "account_name", account_name or "Checking")
        conn.execute(
            "INSERT INTO transactions (date, payee, amount_cents, status, is_opening) "
            "VALUES (?, ?, ?, 'reconciled', 1)",
            (on_date, OPENING_PAYEE, opening_cents),
        )


# --- Transactions ---


def create_txn(conn: sqlite3.Connection, t: TxnInput) -> int:
    cur = conn.execute(
        "INSERT INTO transactions (date, payee, amount_cents, number, note, status) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (t.date, t.payee, t.amount_cents, t.number, t.note, "verified" if t.verified else "unverified"),
    )
    return cur.lastrowid


def update_txn(conn: sqlite3.Connection, txn_id: int, t: TxnInput) -> None:
    # Status is left alone: only the reconcile tick and finish_statement change it.
    conn.execute(
        """
        UPDATE transactions
           SET date = ?, payee = ?, amount_cents = ?, number = ?, note = ?,
               updated_at = datetime('now')
         WHERE id = ?
        """,
        (t.date, t.payee, t.amount_cents, t.number, t.note, txn_id),
    )


def delete_txn(conn: sqlite3.Connection, txn_id: int) -> None:
    conn.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))


def get_txn(conn: sqlite3.Connection, txn_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()


def set_verified(conn: sqlite3.Connection, txn_id: int, verified: bool) -> str | None:
    """Tick (or untick) an item on the in-progress reconcile. Reconciled items stay as they are.

    Setting a state rather than flipping it means a double tap, or Undo tapped twice, can't
    undo itself."""
    new, old = ("verified", "unverified") if verified else ("unverified", "verified")
    conn.execute(
        "UPDATE transactions SET status = ?, updated_at = datetime('now') WHERE id = ? AND status = ?",
        (new, txn_id, old),
    )
    row = get_txn(conn, txn_id)
    return row["status"] if row else None


def set_verified_many(conn: sqlite3.Connection, txn_ids: list[int]) -> int:
    """Tick several unverified items at once (Tick matched). Returns how many were ticked."""
    if not txn_ids:
        return 0
    marks = ",".join("?" * len(txn_ids))
    with conn:
        conn.execute("BEGIN")
        cur = conn.execute(
            f"UPDATE transactions SET status = 'verified', updated_at = datetime('now') "
            f"WHERE status = 'unverified' AND id IN ({marks})",
            txn_ids,
        )
    return cur.rowcount


def balance(conn: sqlite3.Connection) -> int:
    """Balance in cents, future-dated items included."""
    return conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM transactions").fetchone()[0]


_PARTIAL_AMOUNT_RE = re.compile(r"^(\d*)(?:\.(\d{0,2}))?$")


def _clean_amount(text: str) -> str:
    return text.strip().replace("$", "").replace(",", "").replace(" ", "")


def _partial_amount(text: str) -> tuple[int, int]:
    """The cents range a partly typed amount covers.

    Whole dollars cover that dollar ('45' -> 45.00-45.99), one cents digit covers
    ten cents ('20.0' -> 20.00-20.09), and two cents digits are exact.
    """
    match = _PARTIAL_AMOUNT_RE.match(_clean_amount(text))
    if not match or not (match.group(1) or match.group(2)):
        raise ValueError(f"Not an amount: {text!r}")
    whole, frac = match.group(1), match.group(2) or ""
    base = int(whole or "0") * 100 + int(frac.ljust(2, "0"))
    if base > MAX_CENTS:
        raise ValueError(f"Amount too large: {text!r}")
    return base, base + (99, 9, 0)[len(frac)]


def parse_amount_filter(text: str) -> str | tuple[int | None, int | None]:
    """Search box amount -> a dollar prefix, or (min, max) absolute cents where None is unbounded.

    Bare digits are a prefix of the whole dollars, so '5' finds $5, $51.86 and $500 as you type.
    '20.' / '20.0' / '20.08' are partial amounts (see _partial_amount).
    '10-50' is a range whose ends are partial too (10.00-50.99); '10-' and '-50' are open.
    """
    text = text.strip()
    if "-" in text:
        lo_s, hi_s = text.split("-", 1)
        lo = _partial_amount(lo_s)[0] if lo_s.strip() else None
        hi = _partial_amount(hi_s)[1] if hi_s.strip() else None
        if lo is None and hi is None:
            raise ValueError("Empty amount range")
        return lo, hi
    if re.fullmatch(r"[0-9]+", digits := _clean_amount(text)):
        return digits
    return _partial_amount(text)


def list_txns(
    conn: sqlite3.Connection,
    kind: str = "all",
    q: str | None = None,
    amount: str | None = None,
    show_reconciled: bool = False,
    before: tuple[str, int] | None = None,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """Newest first. running_cents is computed over the whole ledger before filtering.

    For paging, `before` is the (date, id) of the last row already shown: only rows
    after it in this order are returned, at most `limit` of them.
    """
    where, params = [], []
    if before is not None:
        where.append("(date, id) < (?, ?)")
        params.extend(before)
    if kind == "payments":
        where.append("amount_cents < 0")
    elif kind == "deposits":
        where.append("amount_cents > 0")
    if not show_reconciled:
        where.append("status != 'reconciled'")
    if q := clean_text(q):
        where.append("payee LIKE ? ESCAPE '\\'")
        params.append(_like_contains(q))
    if amount := clean_text(amount):
        match parse_amount_filter(amount):
            case str(prefix):
                # Whole dollars as text; integer division truncates the cents.
                where.append("CAST(ABS(amount_cents) / 100 AS TEXT) LIKE ?")
                params.append(prefix + "%")
            case (lo, hi):
                if lo is not None:
                    where.append("ABS(amount_cents) >= ?")
                    params.append(lo)
                if hi is not None:
                    where.append("ABS(amount_cents) <= ?")
                    params.append(hi)
    sql = """
        WITH ledger AS (
            SELECT *, SUM(amount_cents) OVER (ORDER BY date, id) AS running_cents
              FROM transactions
        )
        SELECT * FROM ledger
    """
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY date DESC, id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return conn.execute(sql, params).fetchall()


def suggest_payees(conn: sqlite3.Connection, q: str | None, limit: int = 8) -> list[str]:
    """Distinct past payees (case-insensitive), prefix matches first, then by use count.

    The spelling returned is the most recently used one.
    """
    q = clean_text(q) or ""
    rows = conn.execute(
        """
        SELECT payee, COUNT(*) OVER w AS uses, MAX(date) OVER w AS last_used,
               ROW_NUMBER() OVER (PARTITION BY payee COLLATE NOCASE ORDER BY date DESC, id DESC) AS rn
          FROM transactions
         WHERE is_opening = 0 AND payee LIKE ? ESCAPE '\\'
        WINDOW w AS (PARTITION BY payee COLLATE NOCASE)
        """,
        (_like_contains(q),),
    ).fetchall()
    latest = [r for r in rows if r["rn"] == 1]
    needle = q.lower()
    # Two stable sorts: most recent first, then prefix matches and use count take priority.
    latest.sort(key=lambda r: r["last_used"], reverse=True)
    latest.sort(key=lambda r: (not r["payee"].lower().startswith(needle), -r["uses"]))
    return [r["payee"] for r in latest[:limit]]


def all_payees(conn: sqlite3.Connection) -> list[str]:
    """Every distinct payee in the register, most recent spelling."""
    return suggest_payees(conn, None, limit=100_000)


def spending_by_payee(conn: sqlite3.Connection, start: str, end: str) -> list[sqlite3.Row]:
    """Payments dated start..end (inclusive) totalled per payee, biggest first.

    Payees group case-insensitively under their most recent spelling. total_cents is
    positive; n is the number of payments. Every status counts; the opening balance doesn't.
    """
    Date.fromisoformat(start)
    Date.fromisoformat(end)
    return conn.execute(
        """
        SELECT payee, total_cents, n FROM (
            SELECT payee, -SUM(amount_cents) OVER w AS total_cents, COUNT(*) OVER w AS n,
                   ROW_NUMBER() OVER (PARTITION BY payee COLLATE NOCASE ORDER BY date DESC, id DESC) AS rn
              FROM transactions
             WHERE amount_cents < 0 AND is_opening = 0 AND date BETWEEN ? AND ?
            WINDOW w AS (PARTITION BY payee COLLATE NOCASE)
        )
         WHERE rn = 1
         ORDER BY total_cents DESC, payee COLLATE NOCASE
        """,
        (start, end),
    ).fetchall()



# --- Overview ---


def balance_on(conn: sqlite3.Connection, day: str) -> int:
    """Balance at the end of day, in cents."""
    Date.fromisoformat(day)
    return conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE date <= ?", (day,)).fetchone()[0]


def daily_balances(conn: sqlite3.Connection, start: str, end: str) -> list[tuple[str, int]]:
    """End-of-day balance for every day start..end (inclusive), days without activity included."""
    first, last = Date.fromisoformat(start), Date.fromisoformat(end)
    moves = dict(conn.execute(
        "SELECT date, SUM(amount_cents) FROM transactions WHERE date BETWEEN ? AND ? GROUP BY date",
        (start, end),
    ).fetchall())
    running = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE date < ?", (start,)
    ).fetchone()[0]
    days = []
    for n in range((last - first).days + 1):
        day = Date.fromordinal(first.toordinal() + n).isoformat()
        running += moves.get(day, 0)
        days.append((day, running))
    return days


def monthly_flow(conn: sqlite3.Connection, start: str, end: str) -> list[sqlite3.Row]:
    """Deposits (in_cents) and payments (out_cents, positive) per month (YYYY-MM) dated
    start..end, oldest first. Months with nothing are left out; so is the opening balance."""
    Date.fromisoformat(start)
    Date.fromisoformat(end)
    return conn.execute(
        """
        SELECT substr(date, 1, 7) AS month,
               COALESCE(SUM(CASE WHEN amount_cents > 0 THEN amount_cents END), 0) AS in_cents,
               COALESCE(-SUM(CASE WHEN amount_cents < 0 THEN amount_cents END), 0) AS out_cents
          FROM transactions
         WHERE is_opening = 0 AND date BETWEEN ? AND ?
         GROUP BY month
         ORDER BY month
        """,
        (start, end),
    ).fetchall()


def uncleared_summary(conn: sqlite3.Connection) -> sqlite3.Row:
    """Everything not yet reconciled: how many (n), their total (net_cents) and the oldest date."""
    return conn.execute(
        """
        SELECT COUNT(*) AS n, COALESCE(SUM(amount_cents), 0) AS net_cents, MIN(date) AS oldest
          FROM transactions WHERE status != 'reconciled'
        """
    ).fetchone()


def old_uncleared_checks(conn: sqlite3.Connection, before: str, limit: int = 3) -> list[sqlite3.Row]:
    """Numbered payments dated before `before` that no reconcile has ticked, oldest first."""
    Date.fromisoformat(before)
    return conn.execute(
        """
        SELECT * FROM transactions
         WHERE status = 'unverified' AND amount_cents < 0 AND number IS NOT NULL AND date < ?
         ORDER BY date, id LIMIT ?
        """,
        (before, limit),
    ).fetchall()


# --- Statement reconciliation ---


@dataclass
class ReconcileState:
    end_date: str
    statement_cents: int
    cleared_cents: int
    candidates: list[sqlite3.Row] = field(default_factory=list)

    @property
    def difference_cents(self) -> int:
        return self.statement_cents - self.cleared_cents

    @property
    def balanced(self) -> bool:
        return self.difference_cents == 0

    @property
    def to_check(self) -> list[sqlite3.Row]:
        """Candidates not ticked yet, shown first so they keep the focus."""
        return [r for r in self.candidates if r["status"] != "verified"]

    @property
    def ticked(self) -> list[sqlite3.Row]:
        """Candidates ticked on this reconcile, grouped at the bottom."""
        return [r for r in self.candidates if r["status"] == "verified"]


def get_draft(conn: sqlite3.Connection) -> tuple[str, int] | None:
    """The in-progress reconcile as (end_date, statement cents), or None."""
    end_date = get_setting(conn, DRAFT_DATE)
    cents = get_setting(conn, DRAFT_BALANCE)
    if end_date is None or cents is None:
        return None
    return end_date, int(cents)


def save_draft(conn: sqlite3.Connection, end_date: str, statement_cents: int) -> None:
    Date.fromisoformat(end_date)
    with conn:
        conn.execute("BEGIN")
        set_setting(conn, DRAFT_DATE, end_date)
        set_setting(conn, DRAFT_BALANCE, str(statement_cents))


def _clear_draft(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM settings WHERE key IN (?, ?, ?)", (DRAFT_DATE, DRAFT_BALANCE, DRAFT_STATEMENT))


def get_statement(conn: sqlite3.Connection) -> dict | None:
    """The statement Claude read for the in-progress reconcile, if any."""
    raw = get_setting(conn, DRAFT_STATEMENT)
    return json.loads(raw) if raw else None


def start_from_statement(conn: sqlite3.Connection, statement: dict) -> None:
    """Start (or update) the draft from a statement: its closing date and ending balance,
    and its lines for the review. Ticks already made stay."""
    Date.fromisoformat(statement["closing_date"])
    with conn:
        conn.execute("BEGIN")
        set_setting(conn, DRAFT_DATE, statement["closing_date"])
        set_setting(conn, DRAFT_BALANCE, str(statement["ending_cents"]))
        set_setting(conn, DRAFT_STATEMENT, json.dumps(statement, separators=(",", ":")))


def discard_draft(conn: sqlite3.Connection) -> None:
    """Abandon the in-progress reconcile and untick everything ticked on it."""
    with conn:
        conn.execute("BEGIN")
        _clear_draft(conn)
        conn.execute(
            "UPDATE transactions SET status = 'unverified', updated_at = datetime('now') WHERE status = 'verified'"
        )


def reconcile_state(conn: sqlite3.Connection, end_date: str, statement_cents: int) -> ReconcileState:
    Date.fromisoformat(end_date)
    cleared = conn.execute(
        """
        SELECT COALESCE(SUM(amount_cents), 0) FROM transactions
         WHERE status = 'reconciled' OR (status = 'verified' AND date <= ?)
        """,
        (end_date,),
    ).fetchone()[0]
    candidates = conn.execute(
        # Deposits, then payments, then checks (payments with a number), each by date.
        """
        SELECT * FROM transactions WHERE status != 'reconciled' AND date <= ?
         ORDER BY CASE WHEN amount_cents >= 0 THEN 0 WHEN number IS NULL THEN 1 ELSE 2 END, date, id
        """,
        (end_date,),
    ).fetchall()
    return ReconcileState(end_date, statement_cents, cleared, candidates)


def finish_statement(conn: sqlite3.Connection, end_date: str, statement_cents: int) -> int:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not reconcile_state(conn, end_date, statement_cents).balanced:
            raise ValueError("Statement does not balance")
        sid = conn.execute(
            "INSERT INTO statements (end_date, ending_balance_cents) VALUES (?, ?)",
            (end_date, statement_cents),
        ).lastrowid
        conn.execute(
            "UPDATE transactions SET status = 'reconciled', statement_id = ?, updated_at = datetime('now') "
            "WHERE status = 'verified' AND date <= ?",
            (sid, end_date),
        )
        # Anything still ticked is dated after the closing date, so it wasn't on this
        # statement (the date was moved, or the draft's closing date was). Untick it.
        conn.execute(
            "UPDATE transactions SET status = 'unverified', updated_at = datetime('now') WHERE status = 'verified'"
        )
        _clear_draft(conn)
    return sid


def last_statement(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM statements ORDER BY end_date DESC, id DESC LIMIT 1").fetchone()


def list_statements(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT s.*, COUNT(t.id) AS item_count
          FROM statements s LEFT JOIN transactions t ON t.statement_id = s.id
         GROUP BY s.id
         ORDER BY s.end_date DESC, s.id DESC
        """
    ).fetchall()


# --- Bills page folds ---

# The Bills page's foldable sections. Which are folded is saved as a setting (so every
# device matches); until it's first changed, Done this month and next month start folded.
BILL_SECTIONS = ("overdue", "open", "done", "next")
BILL_FOLDS = "bills_folded"
DEFAULT_BILL_FOLDS = frozenset({"done", "next"})


def bill_folds(conn: sqlite3.Connection) -> set[str]:
    value = get_setting(conn, BILL_FOLDS)
    if value is None:
        return set(DEFAULT_BILL_FOLDS)
    return {key for key in value.split(",") if key in BILL_SECTIONS}


def set_bill_fold(conn: sqlite3.Connection, key: str, folded: bool) -> None:
    if key not in BILL_SECTIONS:
        raise ValueError(f"No such section: {key!r}")
    folds = bill_folds(conn)
    if folded:
        folds.add(key)
    else:
        folds.discard(key)
    set_setting(conn, BILL_FOLDS, ",".join(sorted(folds)))


# --- Plan ---


def plan_lines(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT label, amount_cents, note FROM plan_lines ORDER BY position, id").fetchall()


def save_plan(conn: sqlite3.Connection, lines: list[PlanLine]) -> None:
    """Replace the whole plan. The window sends every line on each change, which keeps
    adding, removing and reordering simple."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM plan_lines")
        conn.executemany(
            "INSERT INTO plan_lines (position, label, amount_cents, note) VALUES (?, ?, ?, ?)",
            [(i, line.label, line.amount_cents, line.note) for i, line in enumerate(lines)],
        )


# --- Joint bills ---

JOINT_CUSHION = "joint_cushion_cents"


def joint_deposits(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT name, amount_cents, schedule, payday FROM joint_deposits ORDER BY position, id"
    ).fetchall()


def joint_bills(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT name, amount_cents, every, estimate, note FROM joint_bills ORDER BY position, id"
    ).fetchall()


def joint_cushion(conn: sqlite3.Connection) -> int:
    return int(get_setting(conn, JOINT_CUSHION, "0"))


def save_joint(conn: sqlite3.Connection, deposits: list[JointDeposit], bills: list[JointBill], cushion_cents: int) -> None:
    """Replace the whole page, as Plan does: the page sends everything on each change."""
    if not 0 <= cushion_cents <= MAX_CENTS:
        raise ValueError("Amount is out of range")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM joint_deposits")
        conn.executemany(
            "INSERT INTO joint_deposits (position, name, amount_cents, schedule, payday) VALUES (?, ?, ?, ?, ?)",
            [(i, d.name, d.amount_cents, d.schedule, d.payday) for i, d in enumerate(deposits)],
        )
        conn.execute("DELETE FROM joint_bills")
        conn.executemany(
            "INSERT INTO joint_bills (position, name, amount_cents, every, estimate, note) VALUES (?, ?, ?, ?, ?, ?)",
            [(i, b.name, b.amount_cents, b.every, int(b.estimate), b.note) for i, b in enumerate(bills)],
        )
        set_setting(conn, JOINT_CUSHION, str(cushion_cents))


# --- Bills ---


def create_bill(conn: sqlite3.Connection, b: BillInput) -> int:
    cur = conn.execute(
        """
        INSERT INTO bills (payee, amount_cents, day, times, day2, ask, elsewhere, sometimes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (b.payee, b.amount_cents, b.day, b.times, b.day2, int(b.ask), int(b.elsewhere), int(b.sometimes)),
    )
    return cur.lastrowid


def update_bill(conn: sqlite3.Connection, bill_id: int, b: BillInput) -> None:
    # Transactions already added from this bill keep what they were added with. The second
    # day stays when it's switched to once a month, in case it's switched back.
    conn.execute(
        """
        UPDATE bills SET payee = ?, amount_cents = ?, day = ?, times = ?,
                         day2 = CASE WHEN ? = 1 THEN day2 ELSE ? END,
                         ask = ?, elsewhere = ?, sometimes = ?, updated_at = datetime('now')
         WHERE id = ?
        """,
        (b.payee, b.amount_cents, b.day, b.times, b.times, b.day2, int(b.ask), int(b.elsewhere), int(b.sometimes),
         bill_id),
    )


def delete_bill(conn: sqlite3.Connection, bill_id: int) -> None:
    conn.execute("DELETE FROM bills WHERE id = ?", (bill_id,))


def get_bill(conn: sqlite3.Connection, bill_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM bills WHERE id = ?", (bill_id,)).fetchone()


def bill_date(day: int, month: str) -> str:
    """The date a bill comes out in month (YYYY-MM). A late day moves to the month's last day."""
    year, mon = int(month[:4]), int(month[5:7])
    return Date(year, mon, min(day, calendar.monthrange(year, mon)[1])).isoformat()


def bills_for_month(conn: sqlite3.Connection, month: str) -> list[sqlite3.Row]:
    """One row per payment due in month (a twice-a-month bill gives two, seq 1 and 2), with
    the transaction it was added as, or its paid / nothing-due mark, if any. Ordered by
    bill; the page sorts by date."""
    return conn.execute(
        """
        SELECT b.*, s.seq, t.id AS txn_id, t.date AS txn_date, t.amount_cents AS txn_cents,
               t.status AS txn_status, t.number AS txn_number, m.kind AS mark, m.marked_on
          FROM bills b
          JOIN (SELECT 1 AS seq UNION ALL SELECT 2) s ON s.seq <= b.times
          LEFT JOIN transactions t ON t.bill_id = b.id AND t.bill_month = ? AND t.bill_seq = s.seq
          LEFT JOIN bill_marks m ON m.bill_id = b.id AND m.month = ? AND m.seq = s.seq
         ORDER BY b.day, b.payee COLLATE NOCASE, b.id, s.seq
        """,
        (month, month),
    ).fetchall()


def bill_due_date(bill: sqlite3.Row, month: str, seq: int = 1) -> str | None:
    """When payment seq of the bill comes out in month, or None if the bill has no usual day
    (it asks for the date each time)."""
    day = bill["day2"] if seq == 2 else bill["day"]
    if day is None:
        return None
    return bill_date(day, month)


_NOT_MARKED = "NOT EXISTS (SELECT 1 FROM bill_marks WHERE bill_id = ? AND month = ? AND seq = ?)"


def add_bill_txn(
    conn: sqlite3.Connection,
    bill_id: int,
    month: str,
    seq: int = 1,
    on_date: str | None = None,
    cents: int | None = None,
    number: str | None = None,
) -> bool:
    """Add payment seq of the bill to the register for month, by default on its day for the
    bill's amount. False if it's already there (a double tap) or marked paid / nothing due."""
    bill = get_bill(conn, bill_id)
    cents = cents or bill["amount_cents"]
    if not cents:
        raise ValueError("This bill's amount varies, so it needs one")
    on_date = on_date or bill_due_date(bill, month, seq) or Date.today().isoformat()
    cur = conn.execute(
        f"""
        INSERT OR IGNORE INTO transactions (date, payee, amount_cents, number, bill_id, bill_month, bill_seq)
        SELECT ?, ?, ?, ?, ?, ?, ? WHERE {_NOT_MARKED}
        """,
        (on_date, bill["payee"], -cents, clean_text(number), bill_id, month, seq, bill_id, month, seq),
    )
    return cur.rowcount > 0


def remove_bill_txn(conn: sqlite3.Connection, bill_id: int, month: str, seq: int = 1) -> None:
    """Take the bill's transaction back out, unless a reconcile has ticked or locked it."""
    conn.execute(
        "DELETE FROM transactions WHERE bill_id = ? AND bill_month = ? AND bill_seq = ? AND status = 'unverified'",
        (bill_id, month, seq),
    )


def mark_bill(conn: sqlite3.Connection, bill_id: int, month: str, seq: int, kind: str) -> bool:
    """Mark payment seq of the bill done for month without adding anything: 'paid' (from
    another account) or 'skipped' (nothing due). False if it's already marked or added."""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO bill_marks (bill_id, month, seq, kind, marked_on)
        SELECT ?, ?, ?, ?, ? WHERE NOT EXISTS (
            SELECT 1 FROM transactions WHERE bill_id = ? AND bill_month = ? AND bill_seq = ?)
        """,
        (bill_id, month, seq, kind, Date.today().isoformat(), bill_id, month, seq),
    )
    return cur.rowcount > 0


def unmark_bill(conn: sqlite3.Connection, bill_id: int, month: str, seq: int) -> None:
    conn.execute("DELETE FROM bill_marks WHERE bill_id = ? AND month = ? AND seq = ?", (bill_id, month, seq))


def next_check_number(conn: sqlite3.Connection) -> str:
    """One past the highest all-digit check number in the register, or blank if there's none."""
    row = conn.execute(
        "SELECT MAX(CAST(number AS INTEGER)) FROM transactions WHERE number != '' AND number NOT GLOB '*[^0-9]*'"
    ).fetchone()
    return str(row[0] + 1) if row[0] is not None else ""


def all_txns_for_export(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT *, SUM(amount_cents) OVER (ORDER BY date, id) AS running_cents
          FROM transactions ORDER BY date, id
        """
    ).fetchall()
