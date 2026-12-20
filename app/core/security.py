from datetime import datetime, timedelta, timezone
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.database import get_db
from app.models import User

password_hash = PasswordHasher()
oauth2 = OAuth2PasswordBearer(tokenUrl='/api/v1/auth/token')
ROLE_LEVEL = {'viewer': 1, 'operator': 2, 'editor': 3, 'admin': 4}

def hash_password(password: str) -> str: return password_hash.hash(password)
def verify_password(password: str, hashed: str) -> bool:
    try:
        return password_hash.verify(hashed, password)
    except (VerifyMismatchError, InvalidHashError):
        return False
def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({'sub': user.id, 'role': user.role, 'iat': now, 'exp': now + timedelta(minutes=settings.access_token_minutes)}, settings.jwt_secret, algorithm=settings.jwt_algorithm)

def current_user(token: str = Depends(oauth2), db: Session = Depends(get_db)) -> User:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        user = db.get(User, payload.get('sub'))
    except (jwt.PyJWTError, TypeError):
        user = None
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Invalid authentication credentials', headers={'WWW-Authenticate': 'Bearer'})
    return user

def require_role(minimum: str):
    def dependency(user: User = Depends(current_user)) -> User:
        if ROLE_LEVEL.get(user.role, 0) < ROLE_LEVEL[minimum]:
            raise HTTPException(status_code=403, detail='Insufficient role')
        return user
    return dependency
