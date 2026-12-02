"""Joint bills: the separate joint account's deposits, bills and cushion."""

import json
import re

import pytest

from app import repo
from app.money import MAX_CENTS
from app.repo import JointBill, JointDeposit


@pytest.fixture
def ready(client):
    client.post("/setup", data={"account_name": "Checking", "opening": "1,997.22", "date": "2026-10-01"})
    return client


def page_data(text):
    raw = re.search(r'<script id="jb-data" type="application/json">(.*?)</script>', text, re.S).group(1)
    assert "<" not in raw  # the JSON is escaped for the script tag
    return json.loads(raw)


SAMPLE = {
    "deposits": [
        {"name": "Sam", "cents": 123000, "schedule": "semimonthly", "payday": None},
        {"name": "Alex", "cents": 123000, "schedule": "biweekly", "payday": "2026-11-27"},
    ],
    "bills": [
        {"name": "House", "cents": 185100, "every": 1, "estimate": False, "note": ""},
        {"name": "Water", "cents": 12500, "every": 2, "estimate": False, "note": "Billed Jan, Mar, May…"},
        {"name": "Gas & electric", "cents": 15000, "every": 1, "estimate": True, "note": ""},
    ],
    "cushion": 20000,
}


# --- repo ---


def test_joint_starts_empty(conn):
    assert repo.joint_deposits(conn) == []
    assert repo.joint_bills(conn) == []
    assert repo.joint_cushion(conn) == 0


def test_save_joint_keeps_order_and_trims_text(conn):
    repo.save_joint(
        conn,
        [JointDeposit(" Sam ", 123000, "semimonthly", None), JointDeposit("Alex", 123000, "biweekly", "2026-11-27")],
        [JointBill("  House ", 185100, 1, False, "  "), JointBill("Water", 12500, 2, True, " every other month ")],
        20000,
    )
    assert [dict(r) for r in repo.joint_deposits(conn)] == [
        {"name": "Sam", "amount_cents": 123000, "schedule": "semimonthly", "payday": None},
        {"name": "Alex", "amount_cents": 123000, "schedule": "biweekly", "payday": "2026-11-27"},
    ]
    assert [dict(r) for r in repo.joint_bills(conn)] == [
        {"name": "House", "amount_cents": 185100, "every": 1, "estimate": 0, "note": None},
        {"name": "Water", "amount_cents": 12500, "every": 2, "estimate": 1, "note": "every other month"},
    ]
    assert repo.joint_cushion(conn) == 20000


def test_save_joint_replaces_everything(conn):
    repo.save_joint(conn, [JointDeposit("Sam", 1, "monthly", None)], [JointBill("A", 1, 1, False, None)], 5)
    repo.save_joint(conn, [], [JointBill("B", 2, 3, False, None)], 0)
    assert repo.joint_deposits(conn) == []
    assert [r["name"] for r in repo.joint_bills(conn)] == ["B"]
    assert repo.joint_cushion(conn) == 0


def test_new_rows_can_be_unnamed(conn):
    # Add person and Add bill save before anything is typed.
    repo.save_joint(conn, [JointDeposit("  ", 0, "semimonthly", None)], [JointBill("", 0, 1, False, None)], 0)
    assert repo.joint_deposits(conn)[0]["name"] == ""
    assert repo.joint_bills(conn)[0]["name"] == ""


@pytest.mark.parametrize("make", [
    lambda: JointDeposit("Sam", -1, "monthly", None),
    lambda: JointDeposit("Sam", MAX_CENTS + 1, "monthly", None),
    lambda: JointDeposit("Sam", 1, "fortnightly", None),
    lambda: JointDeposit("Sam", 1, "biweekly", "2026-02-30"),
    lambda: JointBill("A", -1, 1, False, None),
    lambda: JointBill("A", 1, 4, False, None),
])
def test_bad_rows_are_refused(make):
    with pytest.raises(ValueError):
        make()


def test_cushion_out_of_range(conn):
    with pytest.raises(ValueError):
        repo.save_joint(conn, [], [], MAX_CENTS + 1)


# --- routes ---


def test_joint_requires_setup(client):
    r = client.get("/joint", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/setup"


def test_saving_and_showing_the_page(ready):
    assert ready.post("/joint", json=SAMPLE).status_code == 204
    r = ready.get("/joint")
    assert r.status_code == 200
    data = page_data(r.text)
    assert data["deposits"] == SAMPLE["deposits"]
    assert data["bills"] == SAMPLE["bills"]
    assert data["cushion"] == 20000
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["today"])


def test_the_page_escapes_what_was_typed(ready):
    body = {**SAMPLE, "bills": [{"name": "</script><b>x", "cents": 1, "every": 1, "estimate": False, "note": "<i>"}]}
    ready.post("/joint", json=body)
    text = ready.get("/joint").text
    assert "</script><b>" not in text
    assert page_data(text)["bills"][0]["name"] == "</script><b>x"


@pytest.mark.parametrize("change", [
    {"cushion": -1},
    {"cushion": MAX_CENTS + 1},
    {"deposits": [{"name": "Sam", "cents": 1.5, "schedule": "monthly"}]},
    {"deposits": [{"name": "Sam", "cents": 1, "schedule": "fortnightly"}]},
    {"deposits": [{"name": "Sam", "cents": 1, "schedule": "biweekly", "payday": "not a date"}]},
    {"deposits": [{"name": "x" * 61, "cents": 1, "schedule": "monthly"}]},
    {"bills": [{"name": "A", "cents": 1, "every": 4}]},
    {"bills": [{"name": "A", "cents": -1, "every": 1}]},
    {"bills": [{"name": "A", "cents": 1, "every": 1, "note": "x" * 201}]},
    {"bills": [{"name": "x" * 101, "cents": 1, "every": 1}]},
])
def test_saving_a_bad_page_changes_nothing(ready, change):
    ready.post("/joint", json=SAMPLE)
    assert ready.post("/joint", json={**SAMPLE, **change}).status_code == 422
    assert [r["name"] for r in repo.joint_bills(ready.app.state.conn)] == ["House", "Water", "Gas & electric"]
    assert repo.joint_cushion(ready.app.state.conn) == 20000


def test_joint_has_row_limits(ready):
    people = [{"name": f"P{i}", "cents": 1, "schedule": "monthly"} for i in range(11)]
    assert ready.post("/joint", json={**SAMPLE, "deposits": people}).status_code == 422


def test_sidebar_and_menu_link_to_joint_bills(ready):
    text = ready.get("/joint").text
    assert re.search(r'<a class="side-link" href="/joint" aria-current="page"', text)
    assert re.search(r'<a role="menuitem" href="/joint"', ready.get("/register").text)


def test_joint_bills_is_saved_for_offline(ready):
    assert '"/joint"' in ready.get("/sw.js").text
