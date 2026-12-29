import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

load_dotenv()


def normalizar_url(url: str) -> str:
    """Neon, Vercel e afins entregam `postgres://`; o SQLAlchemy precisa do driver psycopg v3."""
    for prefixo in ("postgres://", "postgresql://"):
        if url.startswith(prefixo):
            return "postgresql+psycopg://" + url[len(prefixo):]
    return url


DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL não configurada. Copie .env.example para .env e defina um valor."
    )

engine = create_engine(
    normalizar_url(DATABASE_URL),
    # Bancos serverless derrubam conexões ociosas: testa antes de reutilizar.
    pool_pre_ping=True,
    pool_recycle=240,
    # Prepared statements não funcionam bem atrás de um pooler (PgBouncer).
    connect_args={"prepare_threshold": None},
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
