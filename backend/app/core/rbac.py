"""Role-based access control.

Roles: customer, admin, investigator, reviewer, compliance.
Permissions are explicit; `admin` holds all of them. Keep this table the
single source of truth - routers only ever ask `require_permission(...)`.
"""
from fastapi import Depends, HTTPException

PERMISSIONS = {
    "admin": {"*"},
    "investigator": {"txn:read", "alert:read", "alert:update", "case:read", "case:write", "network:read",
                     "kyc:read", "kyc:read_masked", "overview:read", "device:read"},
    "reviewer": {"txn:read", "alert:read", "case:read", "case:decide", "case:write", "kyc:read",
                 "kyc:read_masked", "kyc:decide", "overview:read", "network:read"},
    "compliance": {"audit:read", "case:read", "overview:read", "kyc:read_masked", "txn:read",
                   "pii:unmask", "alert:read"},
    "customer": set(),
}


def has_permission(role: str, perm: str) -> bool:
    p = PERMISSIONS.get(role, set())
    return "*" in p or perm in p


def require_permission(perm: str):
    from .. import auth  # late import: avoid cycle

    def dep(user=Depends(auth.get_current_user)):
        role = user.role.value if hasattr(user.role, "value") else user.role
        if not has_permission(role, perm):
            raise HTTPException(status_code=403, detail=f"Missing permission: {perm}")
        return user
    return dep
