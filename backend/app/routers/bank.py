"""Customer net-banking API for the SIMULATED demo bank (see modules/bank.py)."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import auth as auth_utils
from .. import models
from ..bank_models import BankCard
from ..core.rate_limit import rate_limit
from ..database import get_db
from ..fraud_models import Beneficiary
from ..modules import bank as svc

router = APIRouter(prefix="/api/bank", tags=["demo-bank"])


def customer(user: models.User = Depends(auth_utils.get_current_user)) -> models.User:
    if user.role != models.UserRole.customer:
        raise HTTPException(403, "The net-banking portal is for customers. Staff use Fraud intelligence.")
    return user


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/overview")
def overview(user=Depends(customer), db: Session = Depends(get_db), x_device_id: Optional[str] = Header(default=None)):
    return svc.overview(db, user, x_device_id)


@router.post("/open-account", dependencies=[Depends(rate_limit("bank-open", 5, 3600))])
def open_account(user=Depends(customer), db: Session = Depends(get_db), x_device_id: Optional[str] = Header(default=None)):
    a = svc.open_account(db, user, x_device_id)
    return svc.account_dict(a, user)


@router.get("/statement")
def statement(q: Optional[str] = None, limit: int = Query(200, le=500), user=Depends(customer), db: Session = Depends(get_db)):
    return svc.statement(db, svc.require_account(db, user), q, limit)


@router.get("/statement.csv")
def statement_csv(user=Depends(customer), db: Session = Depends(get_db)):
    a = svc.require_account(db, user)
    return Response(svc.statement_csv(svc.statement(db, a, limit=500), a), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=securix-demo-statement.csv"})


# ---- payees
class PayeeIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    account_no: str = Field(pattern=r"^[A-Za-z0-9]{6,20}$")


@router.get("/payees")
def payees(user=Depends(customer), db: Session = Depends(get_db)):
    a = svc.require_account(db, user)
    rows = db.query(Beneficiary).filter_by(customer_ref=a.customer_ref).order_by(Beneficiary.added_at.desc()).all()
    return [svc.payee_dict(b, db) for b in rows]


@router.post("/payees", dependencies=[Depends(rate_limit("bank-payee", 20, 3600))])
def add_payee(body: PayeeIn, user=Depends(customer), db: Session = Depends(get_db), x_device_id: Optional[str] = Header(default=None)):
    return svc.add_payee(db, user, svc.require_account(db, user), body.name.strip(), body.account_no.strip().upper(), x_device_id)


@router.delete("/payees/{payee_id}")
def remove_payee(payee_id: str, user=Depends(customer), db: Session = Depends(get_db)):
    a = svc.require_account(db, user)
    b = db.query(Beneficiary).filter_by(id=payee_id, customer_ref=a.customer_ref).first()
    if not b:
        raise HTTPException(404, "Payee not found.")
    db.delete(b)
    db.commit()
    return {"ok": True}


# ---- payments
class PayIn(BaseModel):
    payee_id: str
    amount: float = Field(gt=0, le=1_000_000)
    channel: Literal["upi", "imps", "neft", "rtgs"] = "upi"
    remark: str = Field(default="", max_length=120)
    asked_by_stranger: bool = False
    feeling_rushed: bool = False
    on_call: bool = False


class ConfirmIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=72)


class CancelIn(BaseModel):
    not_me: bool = False


@router.post("/payments", dependencies=[Depends(rate_limit("bank-pay", 30, 3600))])
def pay(body: PayIn, request: Request, user=Depends(customer), db: Session = Depends(get_db), x_device_id: Optional[str] = Header(default=None)):
    a = svc.require_account(db, user)
    b = db.query(Beneficiary).filter_by(id=body.payee_id, customer_ref=a.customer_ref).first()
    if not b:
        raise HTTPException(404, "Choose a payee from your list.")
    return svc.submit_payment(db, user, a, payee_account_no=b.beneficiary_account_ref, payee_name=b.nickname or "Payee", amount=body.amount,
                              channel=body.channel, remark=body.remark, device_id=x_device_id, ip=_ip(request),
                              declared={"asked_by_stranger": body.asked_by_stranger, "feeling_rushed": body.feeling_rushed, "on_call": body.on_call})


@router.get("/payments")
def payments(user=Depends(customer), db: Session = Depends(get_db)):
    from ..bank_models import BankPayment
    a = svc.require_account(db, user)
    return [svc.payment_dict(p) for p in db.query(BankPayment).filter_by(account_id=a.id).order_by(BankPayment.created_at.desc()).limit(50).all()]


@router.post("/payments/{ref}/confirm", dependencies=[Depends(rate_limit("bank-confirm", 20, 3600))])
def confirm(ref: str, body: ConfirmIn, user=Depends(customer), db: Session = Depends(get_db)):
    return svc.confirm_payment(db, user, svc.require_account(db, user), ref, body.current_password)


@router.post("/payments/{ref}/cancel")
def cancel(ref: str, body: CancelIn, user=Depends(customer), db: Session = Depends(get_db)):
    return svc.cancel_payment(db, user, svc.require_account(db, user), ref, body.not_me)


# ---- cards
class CardIn(BaseModel):
    action: Literal["block", "unblock", "online_on", "online_off", "international_on", "international_off"]


@router.get("/cards")
def cards(user=Depends(customer), db: Session = Depends(get_db)):
    return svc.cards_list(db, svc.require_account(db, user))


@router.post("/cards/{card_id}")
def card_action(card_id: str, body: CardIn, user=Depends(customer), db: Session = Depends(get_db)):
    a = svc.require_account(db, user)
    c = db.query(BankCard).filter_by(id=card_id, account_id=a.id).first()
    if not c:
        raise HTTPException(404, "Card not found.")
    act = body.action
    if act in ("block", "unblock"):
        c.status = "blocked" if act == "block" else "active"
    elif act.startswith("online"):
        c.online_enabled = act.endswith("on")
    else:
        c.international_enabled = act.endswith("on")
    db.commit()
    return svc.cards_list(db, a)


# ---- demo lab
@router.get("/demo/scenarios")
def scenarios(user=Depends(customer)):
    return svc.list_scenarios()


@router.post("/demo/scenarios/{key}", dependencies=[Depends(rate_limit("bank-demo", 40, 3600))])
def run(key: str, request: Request, user=Depends(customer), db: Session = Depends(get_db), x_device_id: Optional[str] = Header(default=None)):
    return svc.run_scenario(db, user, svc.require_account(db, user), key, x_device_id, _ip(request))


@router.post("/demo/reset")
def reset(user=Depends(customer), db: Session = Depends(get_db)):
    svc.reset_demo(db, user, svc.require_account(db, user))
    return {"ok": True}
