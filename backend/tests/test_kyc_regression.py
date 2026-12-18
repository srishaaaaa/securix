"""Regression: the original KYC flow must keep working after the hardening
(encrypted storage, new trust rules, RBAC, rate limits)."""
import io
import os

import pytest
from conftest import PW
from PIL import Image, ImageDraw

from app import models
from app.core import crypto
from app.database import SessionLocal

pytest.importorskip("pytesseract")
import shutil  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None and not os.path.exists(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
                                reason="tesseract binary not installed")


def pan_image():
    img = Image.new("RGB", (900, 560), "white")
    d = ImageDraw.Draw(img)
    d.text((40, 40), "INCOME TAX DEPARTMENT", fill="black")
    d.text((40, 120), "Name", fill="black"); d.text((40, 160), "RAVI KUMAR SHARMA", fill="black")
    d.text((40, 240), "Date of Birth 12/05/1990", fill="black")
    d.text((40, 320), "Permanent Account Number", fill="black"); d.text((40, 360), "ABCPE1234F", fill="black")
    buf = io.BytesIO(); img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


@pytest.fixture(scope="module")
def kyc_user(client):
    r = client.post("/api/auth/register", json={"full_name": "Ravi Kumar Sharma", "email": "ravi.sharma@example.com", "mobile": "9876543210", "password": PW})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_document_upload_ocr_and_encrypted_at_rest(client, kyc_user):
    r = client.post("/api/kyc/document", data={"document_type": "pan"}, files={"file": ("pan.jpg", pan_image(), "image/jpeg")}, headers=kyc_user)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["document_type"] == "pan" and v["ocr_confidence"] > 0
    db = SessionLocal()
    try:
        row = db.get(models.Verification, v["id"])
        raw = open(row.document_path, "rb").read()
        assert raw.startswith(b"SXENC1") and b"JFIF" not in raw[:64]        # file encrypted on disk
        assert crypto.read_secure_file(row.document_path)[:2] == b"\xff\xd8"  # still a JPEG once decrypted
        if row.ocr_doc_number:
            r2 = db.connection().exec_driver_sql("select ocr_doc_number from verifications where id=?", (row.id,)).scalar()
            assert r2.startswith("det1:")
    finally:
        db.close()
    pytest.shared_vid = v["id"]


def test_face_step_rejects_faceless_frames_cleanly(client, kyc_user):
    blank = io.BytesIO(); Image.new("RGB", (400, 400), "gray").save(blank, "JPEG")
    r = client.post(f"/api/kyc/face/{pytest.shared_vid}", files=[("frames", ("f.jpg", blank.getvalue(), "image/jpeg"))] * 3, headers=kyc_user)
    assert r.status_code == 422


def test_finalize_runs_new_and_old_engines_and_report_works(client, kyc_user, staff, admin_h):
    vid = pytest.shared_vid
    r = client.post(f"/api/kyc/finalize/{vid}", headers=kyc_user)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["risk_band"] in ("low", "medium", "high") and v["trust_score"] is not None
    rep = client.get(f"/api/kyc/{vid}/full-report", headers=kyc_user)
    assert rep.status_code == 200
    # ownership still enforced
    other = client.post("/api/auth/register", json={"full_name": "Other Person", "email": "other.person@example.com", "mobile": "9000011111", "password": PW})
    oh = {"Authorization": f"Bearer {other.json()['access_token']}"}
    assert client.get(f"/api/kyc/{vid}", headers=oh).status_code in (403, 404)
    # staff KYC investigation view reads the same record, masked
    row = next(x for x in client.get("/api/fraud-intel/kyc", headers=staff["investigator"]).json() if x["id"] == vid)
    assert row["document_number"] is None or "X" in row["document_number"]
    # legacy admin override + audit still work
    d = client.post(f"/api/admin/verifications/{vid}/decision", json={"status": "approved", "admin_note": "ok"}, headers=admin_h)
    assert d.status_code == 200 and d.json()["status"] == "approved"
    assert client.get("/api/admin/stats", headers=admin_h).json()["total_verifications"] >= 1


def test_customers_cannot_reach_staff_apis(client, kyc_user):
    for path in ("/api/admin/stats", "/api/admin/verifications", "/api/fraud-intel/overview", "/api/compliance/audit", "/api/cases"):
        assert client.get(path, headers=kyc_user).status_code == 403, path
    assert client.get("/api/admin/stats").status_code == 401
