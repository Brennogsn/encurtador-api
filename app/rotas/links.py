"""Criar, listar, editar e ver os números de um link."""
import os
import secrets
import string
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import HttpUrl
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import (
    criar_token_link,
    gerar_hash,
    get_current_user,
    ler_token_link,
)
from app.database import get_db
from app.models import (
    Click,
    Link,
    TesteVisitante,
    User,
)
from app.rotas.comum import FUSO, UM_DIA, ip_do_visitante, logger
from app.schemas import (
    LinkCreate,
    LinkResponse,
    LinkTesteResponse,
    ResgatarLink,
    StatsResponse,
)

router = APIRouter()

DOMINIOS_CURTOS = os.getenv(
    "DOMINIOS_CURTOS", "lklab.vercel.app,encurtador-api.vercel.app"
).split(",")

CARACTERES = string.ascii_letters + string.digits

RESERVADOS = {"links", "redoc"}  # rotas da API com o tamanho de um código

TENTATIVAS_CODIGO = 5

TESTES_POR_DIA = int(os.getenv("TESTES_POR_DIA", "5"))  # por IP, sem conta

LINKS_POR_DIA = int(os.getenv("LINKS_POR_DIA", "200"))  # por conta


def validar_destino(url: HttpUrl, request: Request) -> str:
    """Um link curto que aponta para outro link curto pode criar um redirecionamento sem fim."""
    if (url.host or "").rstrip(".") in {*DOMINIOS_CURTOS, request.url.hostname}:
        raise HTTPException(status_code=400, detail="Esse endereço já é um link curto do LinkLab.")
    return str(url)


def gerar_codigo(tamanho=5):
    while (codigo := "".join(secrets.choice(CARACTERES) for _ in range(tamanho))) in RESERVADOS:
        pass
    return codigo


def salvar_link(db: Session, url_original: str, user_id: int | None) -> Link:
    # O código é aleatório: em caso de colisão com um existente, sorteia outro.
    for _ in range(TENTATIVAS_CODIGO):
        link = Link(url_original=url_original, codigo_curto=gerar_codigo(), user_id=user_id)
        try:
            with db.begin_nested():
                db.add(link)
        except IntegrityError:
            continue
        db.commit()
        return link

    raise HTTPException(status_code=503, detail="Não foi possível gerar o link. Tente novamente.")


@router.post("/shorten", response_model=LinkResponse)
def criar_link(
    link: LinkCreate,
    request: Request,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    destino = validar_destino(link.url_original, request)
    # Um pedido por vez para a mesma conta, senão pedidos simultâneos furam o limite
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"links:{usuario_atual.id}"))))
    criados_hoje = (
        db.query(func.count(Link.id))
        .filter(Link.user_id == usuario_atual.id, Link.criado_em > datetime.now(FUSO) - UM_DIA)
        .scalar()
    )
    if criados_hoje >= LINKS_POR_DIA:
        raise HTTPException(status_code=429, detail="Limite diário de links atingido.")

    novo_link = salvar_link(db, destino, usuario_atual.id)
    logger.info(f"Link criado: {novo_link.codigo_curto} (usuário {usuario_atual.id})")
    return novo_link


@router.post("/shorten/teste", response_model=LinkTesteResponse)
def criar_link_teste(link: LinkCreate, request: Request, db: Session = Depends(get_db)):
    """Link de teste para quem ainda não tem conta, com limite diário por IP."""
    destino = validar_destino(link.url_original, request)
    ip = ip_do_visitante(request)
    ip_hash = gerar_hash(ip)
    # Um pedido por vez para o mesmo IP, senão pedidos simultâneos furam o limite
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(ip_hash))))
    ultimas_24h = datetime.now(FUSO) - timedelta(days=1)
    usados = (
        db.query(func.count(TesteVisitante.id))
        .filter(TesteVisitante.ip_hash == ip_hash, TesteVisitante.criado_em >= ultimas_24h)
        .scalar()
    )
    if usados >= TESTES_POR_DIA:
        raise HTTPException(status_code=429, detail="Limite de testes sem conta atingido.")

    db.add(TesteVisitante(ip_hash=ip_hash))
    novo_link = salvar_link(db, destino, user_id=None)
    logger.info(f"Link de teste criado: {novo_link.codigo_curto}")
    return LinkTesteResponse(
        codigo_curto=novo_link.codigo_curto,
        url_original=novo_link.url_original,
        token=criar_token_link(novo_link.id),
    )


@router.post("/links/resgatar", response_model=LinkResponse)
def resgatar_link_teste(
    dados: ResgatarLink,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    """Passa o link de teste do visitante para a conta que ele acabou de criar."""
    link_id = ler_token_link(dados.token)
    link = (
        db.query(Link).filter(Link.id == link_id, Link.user_id.is_(None)).with_for_update().first()
        if link_id
        else None
    )
    if not link:
        raise HTTPException(status_code=404, detail="Link de teste não encontrado")

    link.user_id = usuario_atual.id
    db.commit()
    return link


@router.get("/links")
def listar_links(
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    linhas = (
        db.query(Link, func.count(Click.id))
        .outerjoin(Click, Click.link_id == Link.id)
        .filter(Link.user_id == usuario_atual.id)
        .group_by(Link.id)
        .order_by(Link.criado_em.desc())
        .all()
    )
    return [
        {
            "codigo_curto": link.codigo_curto,
            "url_original": link.url_original,
            "criado_em": link.criado_em,
            "total_clicks": total,
        }
        for link, total in linhas
    ]


@router.patch("/links/{codigo}", response_model=LinkResponse)
def editar_link(
    codigo: str,
    dados: LinkCreate,
    request: Request,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    """Troca o destino do link; o código curto e os cliques são mantidos."""
    link = (
        db.query(Link)
        .filter(Link.codigo_curto == codigo, Link.user_id == usuario_atual.id)
        .first()
    )
    if not link:
        raise HTTPException(status_code=404, detail="Link não encontrado")

    link.url_original = validar_destino(dados.url_original, request)
    db.commit()
    logger.info(f"Link editado: {codigo} (usuário {usuario_atual.id})")
    return link


@router.get("/stats/{codigo}", response_model=StatsResponse)
def estatisticas(
    codigo: str,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    """Só para o dono do link."""
    link = (
        db.query(Link)
        .filter(Link.codigo_curto == codigo, Link.user_id == usuario_atual.id)
        .first()
    )

    if not link:
        raise HTTPException(status_code=404, detail="Link não encontrado")

    total = db.query(func.count(Click.id)).filter(Click.link_id == link.id).scalar()

    return StatsResponse(
        codigo_curto=link.codigo_curto,
        url_original=link.url_original,
        total_clicks=total,
        criado_em=link.criado_em,
    )
