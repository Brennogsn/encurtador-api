"""Regras usadas por mais de um grupo de rotas."""
import logging
import os
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from sqlalchemy import func, literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from user_agents import parse as parse_user_agent

from app.auth import (
    conferir_login,
    eh_admin,
    eh_email_admin,
    gerar_hash,
    hash_senha,
)
from app.models import (
    Click,
    Link,
    Tentativa,
    User,
)
from app.schemas import (
    UsuarioRegistrar,
)

logger = logging.getLogger("encurtador")

# Fuso usado para decidir em que "dia" um clique caiu.
FUSO = ZoneInfo(os.getenv("APP_TIMEZONE", "America/Sao_Paulo"))

SENHAS_ERRADAS = 5  # por pessoa e conta, a cada JANELA_SENHA

SENHAS_ERRADAS_POR_IP = 30  # somando todas as contas que ela tentar

JANELA_SENHA = timedelta(minutes=15)

UM_DIA = timedelta(days=1)

ITENS_NA_LISTA = 100  # nas telas do administrador


def interpretar_user_agent(user_agent_str: str) -> tuple[str, bool]:
    """Retorna (tipo de dispositivo, se é um robô)."""
    ua = parse_user_agent(user_agent_str or "")
    if ua.is_tablet:
        dispositivo = "tablet"
    elif ua.is_mobile:
        dispositivo = "mobile"
    else:
        dispositivo = "desktop"
    return dispositivo, ua.is_bot


def inicio_do_dia(dia: date) -> datetime:
    return datetime.combine(dia, time.min, tzinfo=FUSO)


def buscar_usuario_por_email(db: Session, email: str) -> User | None:
    return db.query(User).filter(func.lower(User.email) == email.lower()).first()


def cliques_por_data(db: Session, user_id: int, desde: date) -> dict[date, int]:
    """Cliques do usuário agrupados por dia (no fuso da aplicação), a partir de `desde`."""
    dia = func.date(func.timezone(literal_column(f"'{FUSO.key}'"), Click.timestamp))
    linhas = (
        db.query(dia, func.count(Click.id))
        .join(Link, Click.link_id == Link.id)
        .filter(Link.user_id == user_id, Click.timestamp >= inicio_do_dia(desde))
        .group_by(dia)
        .all()
    )
    return dict(linhas)


def ip_do_visitante(request: Request) -> str:
    # A Vercel preenche o x-real-ip; o visitante não consegue falsificar
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "")


def limitar(db: Session, limites: dict[str, int], janela: timedelta, mensagem: str) -> list[int]:
    """Registra uma tentativa em cada chave, ou recusa se alguma já chegou ao seu limite.

    Fica no banco porque na Vercel cada instância tem a própria memória. A tentativa é salva
    antes de conferir a senha, senão pedidos simultâneos furariam o limite.
    """
    agora = datetime.now(FUSO)
    maximos = {gerar_hash(chave): maximo for chave, maximo in limites.items()}
    for chave in sorted(maximos):  # sempre na mesma ordem, para dois pedidos não se travarem
        db.execute(select(func.pg_advisory_xact_lock(func.hashtext(chave))))
    for chave, maximo in maximos.items():
        usadas = (
            db.query(func.count(Tentativa.id))
            .filter(Tentativa.chave == chave, Tentativa.criado_em > agora - janela)
            .scalar()
        )
        if usadas >= maximo:
            db.rollback()
            raise HTTPException(status_code=429, detail=mensagem)

    novas = [Tentativa(chave=chave, criado_em=agora) for chave in maximos]
    db.add_all(novas)
    db.query(Tentativa).filter(Tentativa.criado_em < agora - UM_DIA).delete()
    db.flush()
    ids = [nova.id for nova in novas]
    db.commit()
    return ids


def exigir_senha(db: Session, request: Request, usuario: User | None, email: str, senha: str,
                 erro: HTTPException):
    """Confere a senha com limite de erros. Acertar não gasta tentativa."""
    ip = ip_do_visitante(request)
    tentativas = limitar(
        db,
        {f"senha:{ip}:{email.lower()}": SENHAS_ERRADAS, f"senha:{ip}": SENHAS_ERRADAS_POR_IP},
        JANELA_SENHA,
        "Muitas tentativas. Tente de novo em 15 minutos.",
    )
    if not conferir_login(usuario, senha):
        raise erro
    db.query(Tentativa).filter(Tentativa.id.in_(tentativas)).delete()
    db.commit()


def criar_conta(db: Session, dados: UsuarioRegistrar) -> User:
    # O e-mail do admin fica reservado mesmo se a conta dele for excluída
    if eh_email_admin(dados.email) or buscar_usuario_por_email(db, dados.email):
        raise HTTPException(status_code=400, detail="E-mail já cadastrado")

    novo_usuario = User(
        nome=dados.nome,
        email=dados.email.lower(),
        senha_hash=hash_senha(dados.senha),
    )
    db.add(novo_usuario)
    try:
        db.commit()
    except IntegrityError:  # dois cadastros iguais ao mesmo tempo
        db.rollback()
        raise HTTPException(status_code=400, detail="E-mail já cadastrado")
    db.refresh(novo_usuario)

    return novo_usuario


def apagar_conta(db: Session, usuario: User):
    # O e-mail do admin é reservado: se a conta sumisse, ninguém conseguiria criá-la de novo
    if eh_admin(usuario):
        raise HTTPException(
            status_code=400, detail="A conta de administrador não pode ser excluída."
        )
    db.delete(usuario)
    db.commit()
