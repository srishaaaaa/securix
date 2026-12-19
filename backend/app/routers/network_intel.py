"""Staff API for Fraud Network Intelligence. Every read is audit-logged."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import auth as auth_utils
from ..core import audit, config
from ..core.rbac import require_permission
from ..database import get_db
from ..modules import network_intel as ni

router = APIRouter(prefix="/api/network-intel", tags=["fraud-network-intelligence"])
CAVEAT = ("Scores are investigation leads from relationship and money-flow patterns, not findings of fraud. "
          "A shared device, IP or phone alone never raises an account above Low.")


@router.get("/summary")
def summary(min_score: float = Query(35, ge=0, le=100), user=Depends(require_permission("network:read")), db: Session = Depends(get_db)):
    snap = ni.build(db)
    accounts = sorted((s for s in snap["scores"].values() if s["score"] >= min_score), key=lambda s: -s["score"])[:100]
    counts = {k: 0 for k in ("low", "medium", "high", "critical")}
    for s in snap["scores"].values():
        counts[s["level"]] += 1
    return {"counts": counts, "networks": snap["networks"][:25], "accounts": accounts, "relationships": snap["relationships"][:60],
            "hubs": snap["hubs"], "window_days": ni.WINDOW_DAYS, "caveat": CAVEAT,
            "demo_data_present": bool(snap["demo_nodes"]), "can_load_demo": user.role.value == "admin" and config.ENABLE_SIMULATOR}


@router.get("/graph")
def graph(network: Optional[str] = Query(None, max_length=20), node: Optional[str] = Query(None, max_length=80),
          user=Depends(require_permission("network:read")), db: Session = Depends(get_db)):
    snap = ni.build(db)
    if node and node not in snap["graph"]:
        raise HTTPException(404, "Node not found.")
    if network and not any(c["id"] == network for c in snap["networks"]):
        raise HTTPException(404, "Network not found.")
    audit.log(db, "access:network_graph", f"network={network} node={node}", user_id=user.id)
    return ni.payload(snap, network=network, node=node)


@router.get("/nodes/{node_id}")
def node(node_id: str, user=Depends(require_permission("network:read")), db: Session = Depends(get_db)):
    out = ni.node_detail(db, ni.build(db), node_id)
    if not out:
        raise HTTPException(404, "Node not found.")
    audit.log(db, "access:network_node", f"node={node_id}", user_id=user.id)
    return out


@router.post("/demo-data")
def demo_data(admin=Depends(auth_utils.require_admin), db: Session = Depends(get_db)):
    if not config.ENABLE_SIMULATOR:
        raise HTTPException(404, "Simulator is disabled in this environment.")
    out = ni.seed_demo(db)
    audit.log(db, "network:load_demo", str(out), user_id=admin.id)
    return out
