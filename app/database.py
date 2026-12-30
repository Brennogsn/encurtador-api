import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text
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
    # Mantém e-mails e hashes de senha fora das mensagens de erro.
    hide_parameters=True,
    connect_args={"prepare_threshold": None},
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# O create_all só cria tabelas inteiras; colunas novas em tabelas antigas entram por aqui.
COLUNAS_NOVAS = [
    ("users", "bloqueado_em", "TIMESTAMPTZ"),
    ("users", "versao_sessao", "INTEGER NOT NULL DEFAULT 0"),
    ("links", "desativado_em", "TIMESTAMPTZ"),
]


def preparar_banco():
    """Cria as tabelas que faltam e ajusta bancos criados por versões anteriores."""
    with engine.begin() as conexao:
        # Várias instâncias podem subir juntas: a trava faz uma preparar e as outras esperarem.
        conexao.execute(text("SET LOCAL lock_timeout = '10s'"))
        conexao.execute(text("SELECT pg_advisory_xact_lock(727274)"))
        Base.metadata.create_all(bind=conexao)
        colunas = {coluna["name"]: coluna for coluna in inspect(conexao).get_columns("links")}
        if not colunas["user_id"]["nullable"]:
            conexao.execute(text("ALTER TABLE links ALTER COLUMN user_id DROP NOT NULL"))
        for tabela, coluna, tipo in COLUNAS_NOVAS:
            if coluna not in {c["name"] for c in inspect(conexao).get_columns(tabela)}:
                conexao.execute(text(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {tipo}"))
        # Deixa rápida a conta de cliques do dia, feita a cada clique
        conexao.execute(
            text('CREATE INDEX IF NOT EXISTS ix_clicks_link_dia ON clicks (link_id, "timestamp")')
        )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
