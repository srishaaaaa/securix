"""Fraud-intelligence data model (Phases 2-7).

SECURIX never stores raw account numbers or names of bank customers: the bank
gateway sends opaque references (`customer_ref`, `account_ref`, hashed
`device_hash`). Rows created by the synthetic simulator carry
`is_simulated=True` so they can never be confused with real traffic.
"""
import enum
from datetime import datetime

from sqlalchemy import (Boolean, Column, DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint)

from .database import Base
from .models import gen_id


class Transaction(Base):
    __tablename__ = "transactions"
    id = Column(String, primary_key=True, default=gen_id)
    txn_ref = Column(String, nullable=False, unique=True, index=True)   # bank's transaction id
    customer_ref = Column(String, nullable=False, index=True)
    account_ref = Column(String, nullable=False, index=True)            # sender account
    beneficiary_account_ref = Column(String, nullable=False, index=True)
    amount = Column(Float, nullable=False)
    channel = Column(String, default="upi")                              # upi/imps/neft/rtgs
    device_hash = Column(String, nullable=True, index=True)
    ip_address = Column(String, nullable=True)
    geo_city = Column(String, nullable=True)
    geo_lat = Column(Float, nullable=True)
    geo_lon = Column(Float, nullable=True)
    ts = Column(DateTime, default=datetime.utcnow, index=True)
    # ground truth - only ever set for synthetic data or after an investigator confirms
    label = Column(String, nullable=True)                                # fraud / legit
    is_simulated = Column(Boolean, default=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Beneficiary(Base):
    __tablename__ = "beneficiaries"
    __table_args__ = (UniqueConstraint("customer_ref", "beneficiary_account_ref"),)
    id = Column(String, primary_key=True, default=gen_id)
    customer_ref = Column(String, nullable=False, index=True)
    beneficiary_account_ref = Column(String, nullable=False, index=True)
    nickname = Column(String, nullable=True)
    added_at = Column(DateTime, default=datetime.utcnow)
    added_from_device = Column(String, nullable=True)
    is_simulated = Column(Boolean, default=False)


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("customer_ref", "device_hash"),)
    id = Column(String, primary_key=True, default=gen_id)
    customer_ref = Column(String, nullable=False, index=True)
    device_hash = Column(String, nullable=False, index=True)
    label = Column(String, default="")
    os = Column(String, default="")
    model = Column(String, default="")
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    trusted = Column(Boolean, default=False)       # customer/bank-bound device
    revoked = Column(Boolean, default=False)       # customer removed it
    is_simulated = Column(Boolean, default=False)


class LoginEvent(Base):
    __tablename__ = "login_events"
    id = Column(String, primary_key=True, default=gen_id)
    customer_ref = Column(String, nullable=False, index=True)
    event_type = Column(String, default="login")   # login / password_reset / sim_change / mobile_change / session / remote_access_flag
    success = Column(Boolean, default=True)
    device_hash = Column(String, nullable=True, index=True)
    ip_address = Column(String, nullable=True)
    geo_city = Column(String, nullable=True)
    geo_country = Column(String, nullable=True)
    geo_lat = Column(Float, nullable=True)
    geo_lon = Column(Float, nullable=True)
    auth_method = Column(String, nullable=True)    # mpin/password/biometric
    risk_score = Column(Float, nullable=True)
    risk_band = Column(String, nullable=True)
    indicators = Column(Text, default="[]")
    ts = Column(DateTime, default=datetime.utcnow, index=True)
    is_simulated = Column(Boolean, default=False)


class RiskAssessment(Base):
    __tablename__ = "risk_assessments"
    id = Column(String, primary_key=True, default=gen_id)
    subject_type = Column(String, default="transaction")   # transaction / login / beneficiary
    subject_ref = Column(String, index=True)               # txn_ref / login event id / account ref
    customer_ref = Column(String, index=True)
    score = Column(Float, nullable=False)
    band = Column(String, nullable=False)                  # low / medium / high
    indicators = Column(Text, default="[]")                # JSON [{code,label,points,category,evidence}]
    components = Column(Text, default="{}")                # JSON score breakdown
    explanation = Column(Text, default="")
    recommended_action = Column(String, default="allow")
    model_version = Column(String, default="")
    latency_ms = Column(Float, default=0.0)
    investigation_status = Column(String, default="none")  # none / open / confirmed_fraud / false_positive
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    is_simulated = Column(Boolean, default=False)


class FraudAlert(Base):
    __tablename__ = "fraud_alerts"
    id = Column(String, primary_key=True, default=gen_id)
    customer_ref = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)                  # transaction / account_takeover / mule / beneficiary / kyc
    severity = Column(String, default="medium")            # low / medium / high
    title = Column(String, nullable=False)
    customer_message = Column(Text, default="")            # plain-language, safe to show the customer
    internal_detail = Column(Text, default="")             # analyst-only
    subject_ref = Column(String, nullable=True, index=True)
    status = Column(String, default="open")                # open / acknowledged_ok / reported_not_me / closed
    customer_response = Column(String, nullable=True)
    case_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    is_simulated = Column(Boolean, default=False)


class ScamCheck(Base):
    """One ScamShield evaluation (payment, pre-check, message or scam report) and what happened next.
    Message text is never stored - only the indicator codes it matched."""
    __tablename__ = "scam_checks"
    id = Column(String, primary_key=True, default=gen_id)
    customer_ref = Column(String, nullable=False, index=True)
    source = Column(String, default="payment")             # payment / precheck / report
    payment_ref = Column(String, nullable=True, index=True)
    payee_account_no = Column(String, nullable=True, index=True)
    payee_name = Column(String, default="")
    amount = Column(Float, nullable=True)
    score = Column(Float, default=0.0)
    level = Column(String, default="low", index=True)      # low / medium / high / critical
    action = Column(String, default="allow")               # allow / warn / hold
    indicators = Column(Text, default="[]")
    customer_action = Column(String, default="none")       # none / continued / cancelled / reported
    review_status = Column(String, default="pending")      # pending / confirmed_scam / genuine / inconclusive
    reviewed_by_id = Column(String, ForeignKey("users.id"), nullable=True)
    review_note = Column(Text, default="")
    reviewed_at = Column(DateTime, nullable=True)
    case_ref = Column(String, nullable=True)
    report_ref = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    is_simulated = Column(Boolean, default=False)


class CaseStatus(str, enum.Enum):
    open = "open"
    investigating = "investigating"
    escalated = "escalated"
    closed_confirmed_fraud = "closed_confirmed_fraud"
    closed_false_positive = "closed_false_positive"
    closed_inconclusive = "closed_inconclusive"


class FraudCase(Base):
    __tablename__ = "fraud_cases"
    id = Column(String, primary_key=True, default=gen_id)
    case_ref = Column(String, unique=True, index=True)
    title = Column(String, nullable=False)
    customer_ref = Column(String, nullable=True, index=True)
    source_alert_id = Column(String, nullable=True)
    source_report_id = Column(String, nullable=True)
    priority = Column(String, default="medium")            # low / medium / high / urgent
    status = Column(Enum(CaseStatus), default=CaseStatus.open)
    assigned_to_id = Column(String, ForeignKey("users.id"), nullable=True)
    created_by_id = Column(String, ForeignKey("users.id"), nullable=True)
    decision = Column(String, nullable=True)
    decision_by_id = Column(String, ForeignKey("users.id"), nullable=True)
    decision_rationale = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    closed_at = Column(DateTime, nullable=True)


class CaseEvent(Base):
    """Append-only case timeline: notes, status changes, assignments, evidence, decisions."""
    __tablename__ = "case_events"
    id = Column(String, primary_key=True, default=gen_id)
    case_id = Column(String, ForeignKey("fraud_cases.id"), nullable=False, index=True)
    actor_id = Column(String, ForeignKey("users.id"), nullable=True)
    event_type = Column(String, nullable=False)            # note / status / assign / evidence / decision / escalate
    detail = Column(Text, default="")
    evidence_kind = Column(String, nullable=True)          # transaction / alert / verification / graph_snapshot / file_note
    evidence_ref = Column(String, nullable=True)
    evidence_sha256 = Column(String, nullable=True)        # hash of the evidence payload at attach time
    created_at = Column(DateTime, default=datetime.utcnow)


class FraudReport(Base):
    """Customer-submitted fraud complaint."""
    __tablename__ = "fraud_reports"
    id = Column(String, primary_key=True, default=gen_id)
    reference = Column(String, unique=True, index=True)    # e.g. SXR-2026-000123
    customer_ref = Column(String, nullable=False, index=True)
    category = Column(String, nullable=False)
    suggested_category = Column(String, nullable=True)     # AI-assisted triage suggestion
    urgency = Column(String, default="normal")
    description = Column(Text, default="")
    amount = Column(Float, nullable=True)
    txn_ref = Column(String, nullable=True)
    status = Column(String, default="received")            # received / under_review / action_taken / resolved / rejected
    case_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    is_simulated = Column(Boolean, default=False)


class ProtectionRequest(Base):
    """Customer asks for a freeze/restriction/card block. SECURIX only *requests*
    the action from the bank; it never marks the action done on its own."""
    __tablename__ = "protection_requests"
    id = Column(String, primary_key=True, default=gen_id)
    reference = Column(String, unique=True, index=True)
    customer_ref = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)                  # account_hold / txn_restriction / card_block
    reason = Column(Text, default="")
    status = Column(String, default="submitted")           # submitted / sent_to_bank / bank_confirmed / bank_declined / not_connected
    bank_reference = Column(String, nullable=True)
    status_note = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
    is_simulated = Column(Boolean, default=False)


class IntegrationRequest(Base):
    """Idempotency + audit store for bank-gateway calls."""
    __tablename__ = "integration_requests"
    __table_args__ = (UniqueConstraint("key_id", "idempotency_key", "endpoint"),)
    id = Column(String, primary_key=True, default=gen_id)
    key_id = Column(String, nullable=False)
    endpoint = Column(String, nullable=False)
    idempotency_key = Column(String, nullable=False)
    request_sha256 = Column(String, nullable=False)
    response_json = Column(Text, default="")
    status_code = Column(Integer, default=200)
    created_at = Column(DateTime, default=datetime.utcnow)


Index("ix_txn_cust_ts", Transaction.customer_ref, Transaction.ts)
Index("ix_login_cust_ts", LoginEvent.customer_ref, LoginEvent.ts)
