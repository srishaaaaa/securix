import pytest


@pytest.mark.parametrize("seed,customers,days", [(11, 25, 30), (3, 15, 20), (42, 20, 45)])
def test_simulator_seeds_cleanly_for_varied_parameters(client, admin_h, seed, customers, days):
    r = client.post("/api/simulation/seed", json={"customers": customers, "days": days, "seed": seed, "reset": True}, headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json()["transactions"] > 50
    ov = client.get("/api/fraud-intel/overview", headers=admin_h).json()
    assert ov["kpis"]["transactions_monitored"] > 0
    client.delete("/api/simulation/data", headers=admin_h)
