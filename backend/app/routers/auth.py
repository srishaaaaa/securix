import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from .. import models, schemas, auth as auth_utils
from ..core import config
from ..core.rate_limit import rate_limit
from ..database import get_db

router = APIRouter(prefix="/api/auth", tags=["auth"])

_COMMON = {"password", "password1", "12345678", "123456789", "qwerty123", "admin123", "letmein123", "iloveyou1"}


def validate_password_strength(pw: str, email: str = "") -> None:
    problems = []
    if len(pw) < 10:
        problems.append("at least 10 characters")
    if not re.search(r"[a-z]", pw) or not re.search(r"[A-Z]", pw):
        problems.append("upper and lower case letters")
    if not re.search(r"\d", pw):
        problems.append("a digit")
    if pw.lower() in _COMMON or (email and len(email.split("@")[0]) >= 4 and email.split("@")[0].lower() in pw.lower()):
        problems.append("not a common password or contain your e-mail name")
    if problems:
        raise HTTPException(status_code=422, detail="Password must contain: " + ", ".join(problems) + ".")


@router.post("/register", response_model=schemas.Token, dependencies=[Depends(rate_limit("register", 10, 3600))])
def register(payload: schemas.UserCreate, db: Session = Depends(get_db)):
    validate_password_strength(payload.password, payload.email)
    existing = db.query(models.User).filter(models.User.email == payload.email).first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists.")

    user = models.User(
        full_name=payload.full_name,
        email=payload.email,
        mobile=payload.mobile,
        password_hash=auth_utils.hash_password(payload.password),
        role=models.UserRole.customer,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    db.add(models.AuditLog(user_id=user.id, action="register", detail=f"New account created for {user.email}"))
    db.commit()

    token = auth_utils.create_access_token({"sub": user.id, "role": user.role.value})
    return schemas.Token(access_token=token, user=schemas.UserOut.model_validate(user))


@router.post("/login", response_model=schemas.Token, dependencies=[Depends(rate_limit("login", 20, 60))])
def login(request: Request, form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == form_data.username).first()
    now = datetime.utcnow()
    if user and user.locked_until and user.locked_until > now:
        db.add(models.AuditLog(user_id=user.id, action="login_blocked_locked", detail="Attempt while account locked"))
        db.commit()
        raise HTTPException(status_code=423, detail="Account temporarily locked after repeated failed sign-ins. Try again later.")

    if not user or not auth_utils.verify_password(form_data.password, user.password_hash):
        if user:
            user.failed_logins = (user.failed_logins or 0) + 1
            detail = f"Failed sign-in #{user.failed_logins}"
            if user.failed_logins >= config.LOGIN_MAX_FAILURES:
                user.locked_until = now + timedelta(minutes=config.LOGIN_LOCK_MINUTES)
                user.failed_logins = 0
                detail += f"; locked for {config.LOGIN_LOCK_MINUTES} min"
            db.add(models.AuditLog(user_id=user.id, action="login_failed", detail=detail))
            db.commit()
        # same message either way: no account enumeration
        raise HTTPException(status_code=401, detail="Incorrect email or password.")

    user.failed_logins, user.locked_until = 0, None
    token = auth_utils.create_access_token({"sub": user.id, "role": user.role.value})
    out = schemas.UserOut.model_validate(user)   # before commit: reading it afterwards reloads the row (one more DB trip)
    db.add(models.AuditLog(user_id=user.id, action="login", detail=f"{user.email} logged in"))
    db.commit()
    return schemas.Token(access_token=token, user=out)


@router.get("/me", response_model=schemas.UserOut)
def me(current_user: models.User = Depends(auth_utils.get_current_user)):
    return current_user
