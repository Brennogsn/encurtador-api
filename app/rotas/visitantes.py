"""Quem visita o site."""
from datetime import datetime, timedelta
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, selectinload
from user_agents import parse as parse_user_agent

from app.auth import (
    get_admin,
)
from app.database import get_db
from app.models import (
    Aparelho,
    User,
    Visita,
)
from app.rotas.comum import (
    FUSO,
    UM_DIA,
    interpretar_user_agent,
    ip_do_visitante,
    limitar,
)
from app.schemas import (
    AparelhoResponse,
    VisitaCreate,
    VisitantesResponse,
    VisitaResponse,
)

router = APIRouter()

INTERVALO_VISITA = timedelta(minutes=30)  # abrir várias páginas seguidas é uma visita só

GUARDAR_VISITAS = timedelta(days=90)

MAX_APARELHOS_POR_DIA = 1000  # protege o banco grátis se alguém tentar encher a tabela

APARELHOS_NA_LISTA = 100

VISITAS_POR_APARELHO = 10

MAX_APARELHOS_POR_IP = 20  # por dia: uma pessoa só não consegue gastar o limite de todos


@router.post("/visitas", status_code=204)
def registrar_visita(dados: VisitaCreate, request: Request, db: Session = Depends(get_db)):
    """Chamada pelo site. Reconhece o aparelho pelo código aleatório salvo no navegador."""
    user_agent = request.headers.get("user-agent", "")
    tipo, robo = interpretar_user_agent(user_agent)
    # A Vercel abre o site com um Chrome automático ("HeadlessChrome") a cada publicação
    if robo or "Headless" in user_agent:
        return

    agora = datetime.now(FUSO)
    # with_for_update: duas abas abertas juntas não viram duas visitas
    aparelho = db.get(Aparelho, dados.aparelho, with_for_update=True)
    visita_nova = aparelho is None or agora - aparelho.ultima_visita >= INTERVALO_VISITA

    if aparelho is None:
        novos_hoje = (
            db.query(func.count(Aparelho.id))
            .filter(Aparelho.primeira_visita >= agora - timedelta(days=1))
            .scalar()
        )
        if novos_hoje >= MAX_APARELHOS_POR_DIA:
            raise HTTPException(status_code=429, detail="Limite diário de registros atingido.")
        limitar(
            db,
            {f"aparelho:{ip_do_visitante(request)}": MAX_APARELHOS_POR_IP},
            UM_DIA,
            "Limite diário de registros atingido.",
        )

        ua = parse_user_agent(user_agent)
        modelo = dados.modelo or (ua.device.model if tipo != "desktop" else None)
        criado = db.execute(
            insert(Aparelho)
            .values(
                id=dados.aparelho,
                tipo=tipo,
                modelo=modelo if modelo != "K" else None,  # "K" é o Android escondendo o modelo
                sistema=f"{ua.os.family} {ua.os.version_string}".strip()[:60],
                navegador=ua.browser.family[:60],
                primeira_visita=agora,
                ultima_visita=agora,
            )
            .on_conflict_do_nothing()
            .returning(Aparelho.id)
        ).first()
        visita_nova = criado is not None
    else:
        aparelho.ultima_visita = agora

    if visita_nova:
        # A Vercel descobre o lugar pelo IP e manda pronto; o IP em si não é salvo
        cidade = request.headers.get("x-vercel-ip-city")
        db.add(
            Visita(
                aparelho_id=dados.aparelho,
                criado_em=agora,
                pais=request.headers.get("x-vercel-ip-country"),
                cidade=unquote(cidade)[:100] if cidade else None,
            )
        )
        # Apaga o que passou do prazo prometido no aviso de privacidade
        limite = agora - GUARDAR_VISITAS
        db.query(Visita).filter(Visita.criado_em < limite).delete()
        db.query(Aparelho).filter(Aparelho.ultima_visita < limite).delete()
    db.commit()


@router.delete("/visitas/{aparelho_id}", status_code=204)
def apagar_visitas(aparelho_id: UUID, db: Session = Depends(get_db)):
    """Quem não quer ser registrado apaga o próprio histórico; só o navegador dele sabe o código."""
    db.query(Aparelho).filter(Aparelho.id == aparelho_id).delete()
    db.commit()


@router.get("/visitas", response_model=VisitantesResponse)
def listar_visitantes(db: Session = Depends(get_db), _: User = Depends(get_admin)):
    total = func.count(Visita.id)
    contagem = (
        select(Visita.aparelho_id, total.label("total")).group_by(Visita.aparelho_id).subquery()
    )
    total_aparelhos, voltaram = db.query(
        func.count(), func.count().filter(contagem.c.total > 1)
    ).select_from(contagem).one()

    linhas = (
        db.query(Aparelho, contagem.c.total)
        .join(contagem, contagem.c.aparelho_id == Aparelho.id)
        .options(selectinload(Aparelho.visitas))
        .order_by(Aparelho.ultima_visita.desc())
        .limit(APARELHOS_NA_LISTA)
        .all()
    )
    return VisitantesResponse(
        total_aparelhos=total_aparelhos,
        voltaram=voltaram,
        aparelhos=[
            AparelhoResponse(
                id=aparelho.id,
                tipo=aparelho.tipo,
                modelo=aparelho.modelo,
                sistema=aparelho.sistema,
                navegador=aparelho.navegador,
                primeira_visita=aparelho.primeira_visita,
                ultima_visita=aparelho.ultima_visita,
                total_visitas=quantidade,
                visitas=[
                    VisitaResponse.model_validate(visita)
                    for visita in aparelho.visitas[:VISITAS_POR_APARELHO]
                ],
            )
            for aparelho, quantidade in linhas
        ],
    )
