import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="securix_test_")
os.environ.update({
    "SECURIX_ENV": "development",
    "SECURIX_SECRET_KEY": "test-secret-key-test-secret-key-test-secret",
    "SECURIX_DATA_KEY": "test-data-key-test-data-key-test-data-key",
    "SECURIX_BANK_GATEWAY_SECRET": "test-gateway-secret-0123456789",
    "SECURIX_BOOTSTRAP_ADMIN_EMAIL": "root.admin@bank.test",
    "SECURIX_BOOTSTRAP_ADMIN_PASSWORD": "Adm1n-Test-Passw0rd",
    "SECURIX_ENABLE_SIMULATOR": "1",
    "DATABASE_URL": f"sqlite:///{_tmp}/test.db",
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core import rate_limit  # noqa: E402

PW = "Str0ng-Passw0rd!"


@pytest.fixture(autouse=True)
def _reset_limits():
    rate_limit.reset_for_tests()
    yield


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def login(client, email, password):
    rate_limit.reset_for_tests()
    r = client.post("/api/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="session")
def admin_h(client):
    return login(client, "root.admin@bank.test", "Adm1n-Test-Passw0rd")


def make_staff(client, admin_h, email, role):
    r = client.post("/api/admin/staff", json={"email": email, "full_name": f"{role.title()} Tester", "role": role, "password": PW}, headers=admin_h)
    assert r.status_code == 200 or "exists" in r.text, r.text
    return login(client, email, PW)


@pytest.fixture(scope="session")
def staff(client, admin_h):
    return {role: make_staff(client, admin_h, f"{role}@securix-bank.example.com", role) for role in ("investigator", "reviewer", "compliance")}


@pytest.fixture(scope="session")
def customer_h(client):
    r = client.post("/api/auth/register", json={"full_name": "Asha Verma", "email": "asha.customer@example.com", "mobile": "9876501234", "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}
