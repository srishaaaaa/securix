"""Demo-bank tables (SIMULATED money - never connected to a real bank).

These give the fraud-intelligence layer something realistic to protect:
accounts, a ledger, payments that can be completed / confirmed / held, and cards.
"""
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text

from .database import Base
from .models import gen_id


class BankAccount(Base):
    __tablename__ = "bank_accounts"
    id = Column(String, primary_key=True, default=gen_id)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
    customer_ref = Column(String, nullable=False, index=True)
    account_no = Column(String, unique=True, nullable=False, index=True)
    account_type = Column(String, default="savings")
    ifsc = Column(String, default="SXDM0000001")
    balance = Column(Float, default=0.0)
    daily_limit = Column(Float, default=200000.0)
    status = Column(String, default="active")
    opened_at = Column(DateTime, default=datetime.utcnow)
    is_simulated = Column(Boolean, default=True)


class BankEntry(Base):
    """Ledger line. amount is signed: credits positive, debits negative."""
    __tablename__ = "bank_entries"
    id = Column(String, primary_key=True, default=gen_id)
    account_id = Column(String, ForeignKey("bank_accounts.id"), nullable=False, index=True)
    ts = Column(DateTime, default=datetime.utcnow, index=True)
    amount = Column(Float, nullable=False)
    description = Column(String, default="")
    ref = Column(String, nullable=True, index=True)
    kind = Column(String, default="transfer")   # opening / transfer / received / history


class BankPayment(Base):
    __tablename__ = "bank_payments"
    id = Column(String, primary_key=True, default=gen_id)
    payment_ref = Column(String, unique=True, nullable=False, index=True)   # == fraud-layer txn_ref
    account_id = Column(String, ForeignKey("bank_accounts.id"), nullable=False, index=True)
    customer_ref = Column(String, nullable=False, index=True)
    payee_name = Column(String, default="")
    payee_account_no = Column(String, nullable=False)
    amount = Column(Float, nullable=False)
    channel = Column(String, default="upi")
    remark = Column(String, default="")
    # completed / pending_confirmation / held_for_review / rejected / cancelled
    status = Column(String, default="completed", index=True)
    risk_band = Column(String, nullable=True)
    risk_score = Column(Float, nullable=True)
    explanation = Column(Text, default="")
    indicators = Column(Text, default="[]")
    case_ref = Column(String, nullable=True)
    resolution_note = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow)
    scenario = Column(String, nullable=True)


class BankCard(Base):
    __tablename__ = "bank_cards"
    id = Column(String, primary_key=True, default=gen_id)
    account_id = Column(String, ForeignKey("bank_accounts.id"), nullable=False, index=True)
    last4 = Column(String, nullable=False)
    network = Column(String, default="VISA")
    kind = Column(String, default="debit")
    status = Column(String, default="active")        # active / blocked
    online_enabled = Column(Boolean, default=True)
    international_enabled = Column(Boolean, default=False)
    daily_limit = Column(Float, default=50000.0)
