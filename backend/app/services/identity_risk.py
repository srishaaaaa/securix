"""Cross-document consistency and synthetic-identity risk indicators.

Inputs are already-extracted fields (OCR / Aadhaar-QR / account profile) plus
simple counters the caller queries from the DB. Pure function => unit-testable.
Output is a 0-100 score (higher = more suspicious) and human-readable
indicators. These are *indicators for a human reviewer*, not a verdict:
many legitimate customers trip one of them (e.g. a nickname on the account).
"""
import re
from datetime import date, datetime
from difflib import SequenceMatcher

DISPOSABLE_DOMAINS = {"mailinator.com", "10minutemail.com", "guerrillamail.com", "tempmail.com",
                      "yopmail.com", "trashmail.com", "sharklasers.com", "getnada.com"}
POINTS = {
    "name_mismatch_profile": 15, "name_mismatch_qr": 25, "dob_mismatch_qr": 25, "dob_implausible": 25,
    "underage": 30, "disposable_email": 15, "mobile_shared": 20, "multi_identity_same_device": 20,
    "doc_number_many_names": 30, "sequential_mobile": 10,
}


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z ]", "", (s or "").lower()).strip()


def name_similarity(a: str | None, b: str | None) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 1.0  # nothing to compare - not evidence of mismatch
    ta, tb = sorted(a.split()), sorted(b.split())
    return max(SequenceMatcher(None, a, b).ratio(), SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio())


def parse_dob(s: str | None):
    if not s:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
    return None


def assess_synthetic_identity(*, profile_name, ocr_name, qr_name=None, ocr_dob=None, qr_dob=None,
                              email="", mobile="", users_sharing_mobile=0, identities_on_device=0,
                              names_on_doc_number=1, today: date | None = None) -> dict:
    today = today or date.today()
    fired: list[tuple[str, str]] = []

    if name_similarity(profile_name, ocr_name) < 0.6:
        fired.append(("name_mismatch_profile", "Name on the document differs from the account holder's name."))
    if qr_name and name_similarity(qr_name, ocr_name) < 0.6:
        fired.append(("name_mismatch_qr", "Name in the signed QR differs from the printed/OCR name."))

    d_ocr, d_qr = parse_dob(ocr_dob), parse_dob(qr_dob)
    if d_ocr and d_qr and d_ocr != d_qr:
        fired.append(("dob_mismatch_qr", "Date of birth differs between printed text and signed QR."))
    if d_ocr:
        age = (today - d_ocr).days / 365.25
        if age < 0 or age > 110:
            fired.append(("dob_implausible", "Date of birth is not plausible."))
        elif age < 18:
            fired.append(("underage", "Applicant appears to be under 18."))

    dom = (email.split("@")[-1] if "@" in email else "").lower()
    if dom in DISPOSABLE_DOMAINS:
        fired.append(("disposable_email", "Disposable e-mail domain."))
    if users_sharing_mobile >= 2:
        fired.append(("mobile_shared", f"Mobile number is used by {users_sharing_mobile + 1} accounts."))
    if identities_on_device >= 3:
        fired.append(("multi_identity_same_device", f"{identities_on_device} different identities verified from this device."))
    if names_on_doc_number >= 2:
        fired.append(("doc_number_many_names", "Same document number submitted under different names."))
    digits = re.sub(r"\D", "", mobile or "")[-10:]
    if len(digits) == 10 and (digits in "01234567890123456789" or len(set(digits)) <= 2):
        fired.append(("sequential_mobile", "Mobile number looks sequential/repetitive."))

    score = float(min(100, sum(POINTS[k] for k, _ in fired)))
    return {"score": score, "indicators": [k for k, _ in fired], "explanations": [m for _, m in fired]}
