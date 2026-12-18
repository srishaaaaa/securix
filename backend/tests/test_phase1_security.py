import os
from datetime import datetime

import pytest
from conftest import PW, login

from app import models
from app.core import audit, config, crypto
from app.database import SessionLocal
from app.services import ocr


def test_no_default_admin_credentials(client):
    r = client.post("/api/auth/login", data={"username": "admin@securix.io", "password": "Admin@123"})
    assert r.status_code == 401


def test_no_hardcoded_default_secret():
    assert config.SECRET_KEY != "dev-secret-change-me-in-production"


def test_production_requires_secrets():
    import importlib, subprocess, sys
    code = "import os;os.environ['SECURIX_ENV']='production';os.environ.pop('SECURIX_SECRET_KEY',None);import app.core.config"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert r.returncode != 0 and "SECURIX_SECRET_KEY" in r.stderr


def test_weak_password_rejected(client):
    r = client.post("/api/auth/register", json={"full_name": "Weak User", "email": "weak@example.com", "mobile": "9999999999", "password": "password1"})
    assert r.status_code in (422,)


def test_login_lockout_and_generic_error(client):
    client.post("/api/auth/register", json={"full_name": "Lock Me", "email": "lockme@example.com", "mobile": "9111111111", "password": PW})
    msgs = set()
    for _ in range(config.LOGIN_MAX_FAILURES):
        r = client.post("/api/auth/login", data={"username": "lockme@example.com", "password": "wrong"})
        msgs.add(r.json()["detail"])
    assert msgs == {"Incorrect email or password."}
    r = client.post("/api/auth/login", data={"username": "lockme@example.com", "password": PW})
    assert r.status_code == 423  # locked even with the right password
    ghost = client.post("/api/auth/login", data={"username": "nobody@example.com", "password": "x"})
    assert ghost.json()["detail"] == "Incorrect email or password."  # no account enumeration


def test_login_rate_limit(client):
    codes = [client.post("/api/auth/login", data={"username": "x@example.com", "password": "x"}).status_code for _ in range(25)]
    assert 429 in codes


def test_rbac_matrix(client, staff, customer_h):
    assert client.get("/api/compliance/audit", headers=staff["compliance"]).status_code == 200
    assert client.get("/api/compliance/audit", headers=staff["investigator"]).status_code == 403
    assert client.get("/api/fraud-intel/overview", headers=staff["investigator"]).status_code == 200
    assert client.get("/api/fraud-intel/overview", headers=customer_h).status_code == 403
    assert client.post("/api/admin/staff", json={"email": "x@y.com", "full_name": "X Y", "role": "admin", "password": PW}, headers=staff["reviewer"]).status_code == 403


def test_audit_chain_detects_tampering(client, admin_h):
    db = SessionLocal()
    try:
        audit.log(db, "test:a", "one"); audit.log(db, "test:b", "two"); audit.log(db, "test:c", "three")
        assert audit.verify_chain(db)["valid"]
        row = db.query(models.AuditLog).filter(models.AuditLog.action == "test:b").first()
        row.detail = "tampered"
        db.commit()
        res = audit.verify_chain(db)
        assert not res["valid"] and res["broken_at_seq"] == row.seq
        row.detail = "two"
        db.commit()
        assert audit.verify_chain(db)["valid"]
    finally:
        db.close()


def test_field_encryption_roundtrip_and_at_rest():
    db = SessionLocal()
    try:
        u = models.User(full_name="Enc Test", email="enc@example.com", mobile="9000000001", password_hash="x")
        db.add(u); db.commit()
        v = models.Verification(user_id=u.id, ocr_doc_number="ABCDE1234F", ocr_address="12 Secret Lane", ocr_dob="01/01/1990")
        db.add(v); db.commit()
        raw = db.connection().exec_driver_sql("select ocr_doc_number, ocr_address, ocr_dob from verifications where id=?", (v.id,)).one()
        assert all(x.startswith(("enc1:", "det1:")) for x in raw) and "ABCDE" not in raw[0] and "Secret" not in raw[1]
        db.expire_all()
        v2 = db.get(models.Verification, v.id)
        assert (v2.ocr_doc_number, v2.ocr_address) == ("ABCDE1234F", "12 Secret Lane")
        # deterministic: equality lookups (duplicate-identity detection) still work
        assert db.query(models.Verification).filter(models.Verification.ocr_doc_number == "ABCDE1234F").count() >= 1
    finally:
        db.close()


def test_encrypted_files_and_legacy_plaintext(tmp_path):
    p = tmp_path / "x.jpg"
    crypto.write_secure_file(str(p), b"\xff\xd8secret-image")
    assert b"secret-image" not in p.read_bytes()
    assert crypto.read_secure_file(str(p)) == b"\xff\xd8secret-image"
    legacy = tmp_path / "old.jpg"; legacy.write_bytes(b"plain")
    assert crypto.read_secure_file(str(legacy)) == b"plain"


def test_masking():
    assert crypto.mask_id("ABCDE1234F") == "XXXXXX234F"


def test_real_verhoeff_aadhaar():
    def make(first11):
        for d in range(10):
            if ocr._verhoeff_check(first11 + str(d)):
                return first11 + str(d)
    good = make("23456789012")
    assert good and ocr._verhoeff_check(good)
    bad = good[:-1] + str((int(good[-1]) + 1) % 10)
    assert not ocr._verhoeff_check(bad)
    assert not ocr._verhoeff_check("0" + good[1:]) and not ocr._verhoeff_check("123")
    assert not ocr._verhoeff_check("111111111111")


def test_pan_holder_type():
    assert ocr._pan_structural_check("ABCPE1234F") and not ocr._pan_structural_check("ABCXE1234F")


def test_security_headers_and_cors(client):
    r = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in r.headers


def test_dev_otp_not_exposed_by_default():
    from app.services import step_up
    assert step_up.should_expose_dev_otp() is False


def test_dev_default_admin_only_in_development(monkeypatch):
    from app import main
    from app.database import SessionLocal
    from app import models
    monkeypatch.setattr(config, "BOOTSTRAP_ADMIN_EMAIL", None)
    monkeypatch.setattr(config, "BOOTSTRAP_ADMIN_PASSWORD", None)
    db = SessionLocal()
    try:
        monkeypatch.setattr(config, "IS_PROD", True)
        main._bootstrap_admin()
        assert db.query(models.User).filter_by(email="admin@gmail.com").first() is None  # never in production
        monkeypatch.setattr(config, "IS_PROD", False)
        main._bootstrap_admin()
        u = db.query(models.User).filter_by(email="admin@gmail.com").first()
        assert u and u.role == models.UserRole.admin
        from app import auth
        assert auth.verify_password("admin123", u.password_hash)
    finally:
        db.close()


def test_weak_bootstrap_password_needs_explicit_optin(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app.routers.auth import validate_password_strength
    with pytest.raises(HTTPException):
        validate_password_strength("admin123", "admin@gmail.com")
