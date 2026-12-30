import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Optional

import jwt
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from passlib.context import CryptContext
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.models import Configuracao, User

load_dotenv()

ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "1440"))


@lru_cache
def obter_chave_jwt() -> str:
    """Usa JWT_SECRET_KEY; sem ela, gera uma chave aleatória e a guarda no banco."""
    if chave := os.getenv("JWT_SECRET_KEY"):
        return chave

    with SessionLocal() as db:
        # Se várias instâncias subirem juntas, só a primeira grava; todas leem a mesma chave.
        db.execute(
            insert(Configuracao)
            .values(chave="jwt_secret_key", valor=secrets.token_hex(32))
            .on_conflict_do_nothing()
        )
        db.commit()
        return db.get(Configuracao, "jwt_secret_key").valor


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Conta de administrador do site. Sem ela configurada, ninguém é administrador.
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=True)


def hash_senha(senha: str) -> str:
    return pwd_context.hash(senha)


def verificar_senha(senha_plana: str, senha_hash: str) -> bool:
    return pwd_context.verify(senha_plana, senha_hash)


@lru_cache
def hash_falso() -> str:
    return hash_senha(secrets.token_hex(16))


def conferir_login(usuario: User | None, senha: str) -> bool:
    """Demora o mesmo com ou sem conta, para o tempo não revelar quais e-mails têm cadastro."""
    senha_certa = verificar_senha(senha, usuario.senha_hash if usuario else hash_falso())
    return usuario is not None and senha_certa


def criar_access_token(dados: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = dados.copy()
    expira = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expira})
    return jwt.encode(to_encode, obter_chave_jwt(), algorithm=ALGORITHM)


def criar_token_login(usuario: User) -> str:
    return criar_access_token({"sub": str(usuario.id), "sessao": usuario.versao_sessao})


def criar_token_link(link_id: int) -> str:
    """Prova de que o visitante criou o link. Não tem `sub`, então não serve para login."""
    return criar_access_token({"link_teste": link_id}, timedelta(days=30))


def ler_token_link(token: str) -> int | None:
    try:
        return jwt.decode(token, obter_chave_jwt(), algorithms=[ALGORITHM]).get("link_teste")
    except jwt.PyJWTError:
        return None


def gerar_hash(texto: str) -> str:
    return hmac.new(obter_chave_jwt().encode(), texto.encode(), hashlib.sha256).hexdigest()


def get_current_user(
    token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)
) -> User:
    credenciais_invalidas = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Credenciais inválidas ou expiradas",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = jwt.decode(token, obter_chave_jwt(), algorithms=[ALGORITHM])
        user_id = payload.get("sub")
        if user_id is None:
            raise credenciais_invalidas
    except jwt.PyJWTError:
        raise credenciais_invalidas

    usuario = db.query(User).filter(User.id == int(user_id)).first()
    # Tokens emitidos antes de existir "sessao" valem como versão 0
    if (
        usuario is None
        or usuario.bloqueado_em
        or payload.get("sessao", 0) != usuario.versao_sessao
    ):
        raise credenciais_invalidas

    return usuario


def eh_email_admin(email: str) -> bool:
    return bool(ADMIN_EMAIL) and email.lower() == ADMIN_EMAIL


def eh_admin(usuario: User) -> bool:
    return eh_email_admin(usuario.email)


def get_admin(usuario: User = Depends(get_current_user)) -> User:
    if not eh_admin(usuario):
        raise HTTPException(status_code=403, detail="Só o administrador pode fazer isso.")
    return usuario
