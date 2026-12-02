"""Joint bills: whether what the two of you put into the joint account from each paycheck
covers its bills and a cushion, planning on a typical month (two paychecks each when paid
twice a month or every two weeks). The joint account isn't this register; the page keeps
its own deposits and bills. joint.js does the sums as you type and saves the whole page on
every change."""

import sqlite3
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field

from app import repo
from app.money import MAX_CENTS
from app.routes.deps import get_conn, masthead_context, render

router = APIRouter()


class DepositIn(BaseModel):
    name: str = Field("", max_length=60)
    cents: int = Field(0, ge=0, le=MAX_CENTS)
    schedule: Literal["semimonthly", "biweekly", "weekly", "monthly"] = "semimonthly"
    payday: date | None = None


class BillIn(BaseModel):
    name: str = Field("", max_length=100)
    cents: int = Field(0, ge=0, le=MAX_CENTS)
    every: Literal[1, 2, 3, 6, 12] = 1
    estimate: bool = False
    note: str = Field("", max_length=200)


class JointIn(BaseModel):
    deposits: list[DepositIn] = Field(max_length=10)
    bills: list[BillIn] = Field(max_length=200)
    cushion: int = Field(0, ge=0, le=MAX_CENTS)


def joint_data(conn: sqlite3.Connection) -> dict:
    """The page's state, as joint.js reads and sends it."""
    return {
        "deposits": [
            {"name": r["name"], "cents": r["amount_cents"], "schedule": r["schedule"], "payday": r["payday"]}
            for r in repo.joint_deposits(conn)
        ],
        "bills": [
            {"name": r["name"], "cents": r["amount_cents"], "every": r["every"],
             "estimate": bool(r["estimate"]), "note": r["note"] or ""}
            for r in repo.joint_bills(conn)
        ],
        "cushion": repo.joint_cushion(conn),
    }


@router.get("/joint")
def joint(request: Request, conn: sqlite3.Connection = Depends(get_conn)):
    if not repo.is_setup(conn):
        return RedirectResponse("/setup", status_code=303)
    data = {**joint_data(conn), "today": date.today().isoformat()}  # the 12 months start here
    return render(request, "joint.html", {"data": data, **masthead_context(conn)})


@router.post("/joint")
def save_joint(body: JointIn, conn: sqlite3.Connection = Depends(get_conn)):
    repo.save_joint(
        conn,
        [repo.JointDeposit(d.name, d.cents, d.schedule, d.payday.isoformat() if d.payday else None)
         for d in body.deposits],
        [repo.JointBill(b.name, b.cents, b.every, b.estimate, b.note) for b in body.bills],
        body.cushion,
    )
    return Response(status_code=204)
