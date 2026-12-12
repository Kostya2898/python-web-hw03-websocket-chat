from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select

from .database import DbSession
from .models import ModerationLog, User, UserRole
from .schemas import ModerationLogOut, RegisterIn, TokenOut, UserOut
from .security import CurrentUser, create_access_token, hash_password, require_role, verify_password

router = APIRouter(prefix="/api", tags=["auth"])


def token_response(user: User) -> TokenOut:
    token, expires_in = create_access_token(user)
    return TokenOut(access_token=token, expires_in=expires_in, user=UserOut.model_validate(user))


@router.post("/auth/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterIn, db: DbSession):
    exists = db.scalar(select(User).where(func.lower(User.username) == payload.username.lower()))
    if exists:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Такий нік уже зайнятий")
    user = User(
        username=payload.username,
        display_name=payload.display_name.strip(),
        hashed_password=hash_password(payload.password),
        role=UserRole.user.value,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@router.post("/auth/login", response_model=TokenOut)
def login(form: Annotated[OAuth2PasswordRequestForm, Depends()], db: DbSession):
    user = db.scalar(select(User).where(func.lower(User.username) == form.username.lower()))
    if user is None or not verify_password(form.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Невірний нік або пароль",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.is_banned:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Ваш акаунт заблоковано")
    return token_response(user)


@router.post("/auth/refresh", response_model=TokenOut)
def refresh(current_user: CurrentUser):
    return token_response(current_user)


@router.get("/users/me", response_model=UserOut)
def me(current_user: CurrentUser):
    return current_user


@router.get("/moderation/log", response_model=list[ModerationLogOut])
def moderation_log(
    db: DbSession,
    moderator: Annotated[User, Depends(require_role(UserRole.moderator))],
    limit: int = 50,
):
    return db.scalars(select(ModerationLog).order_by(ModerationLog.id.desc()).limit(limit)).all()
