from fastapi import APIRouter, HTTPException, Request, status

from app.core.security import is_authenticated, login_session, logout_session, verify_app_password
from app.db.session import DBSession
from app.schemas.auth import AuthStatus, LoginRequest

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=AuthStatus)
async def login(
    payload: LoginRequest, request: Request, db: DBSession
) -> AuthStatus:
    version = await verify_app_password(db, payload.password)
    if version is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect password")
    login_session(request, version)
    return AuthStatus(authenticated=True)


@router.post("/logout", response_model=AuthStatus)
def logout(request: Request) -> AuthStatus:
    logout_session(request)
    return AuthStatus(authenticated=False)


@router.get("/me", response_model=AuthStatus)
async def me(request: Request, db: DBSession) -> AuthStatus:
    return AuthStatus(authenticated=await is_authenticated(request, db))
