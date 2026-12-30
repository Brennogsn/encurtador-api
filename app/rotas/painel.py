"""Resumo do dashboard e evolução dos cliques."""
from bisect import bisect_right
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import (
    get_current_user,
)
from app.database import get_db
from app.models import (
    Click,
    Link,
    User,
)
from app.rotas.comum import FUSO, cliques_por_data
from app.schemas import (
    CliquesPorDia,
    CliquesPorDispositivo,
    DashboardResumo,
    EvolucaoResponse,
    LinkRanking,
    PontoEvolucao,
)

router = APIRouter()


@router.get("/dashboard/resumo", response_model=DashboardResumo)
def dashboard_resumo(
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    user_id = usuario_atual.id
    total_links = db.query(func.count(Link.id)).filter(Link.user_id == user_id).scalar()

    # Sempre devolve os 7 dias, mesmo sem cliques, pra manter o contrato da API estável
    hoje = datetime.now(FUSO).date()
    primeiro_dia = hoje - timedelta(days=6)
    por_data = cliques_por_data(db, user_id, primeiro_dia)
    dias = [primeiro_dia + timedelta(days=i) for i in range(7)]
    cliques_por_dia = [CliquesPorDia(dia=dia, cliques=por_data.get(dia, 0)) for dia in dias]
    cliques_hoje = por_data.get(hoje, 0)

    por_dispositivo = dict(
        db.query(Click.device_type, func.count(Click.id))
        .join(Link, Click.link_id == Link.id)
        .filter(Link.user_id == user_id)
        .group_by(Click.device_type)
        .all()
    )
    total_cliques = sum(por_dispositivo.values())
    taxa_cliques = round((cliques_hoje / total_cliques) * 100, 2) if total_cliques else 0.0

    total = func.count(Click.id)
    top = (
        db.query(Link, total)
        .join(Click, Click.link_id == Link.id)
        .filter(Link.user_id == user_id)
        .group_by(Link.id)
        .order_by(total.desc())
        .limit(5)
        .all()
    )

    return DashboardResumo(
        total_links=total_links,
        total_cliques=total_cliques,
        cliques_hoje=cliques_hoje,
        taxa_cliques=taxa_cliques,
        cliques_por_dia=cliques_por_dia,
        cliques_por_dispositivo=CliquesPorDispositivo(
            desktop=por_dispositivo.get("desktop", 0),
            mobile=por_dispositivo.get("mobile", 0),
            tablet=por_dispositivo.get("tablet", 0),
        ),
        top_links=[
            LinkRanking(
                codigo_curto=link.codigo_curto,
                url_original=link.url_original,
                total_clicks=quantidade,
            )
            for link, quantidade in top
        ],
    )


@router.get("/estatisticas/evolucao", response_model=EvolucaoResponse)
def evolucao(
    periodo: str = "dia",
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    if periodo not in ("dia", "semana", "mes"):
        raise HTTPException(status_code=400, detail="Período inválido. Use 'dia', 'semana' ou 'mes'.")

    hoje = datetime.now(FUSO).date()

    # Início de cada período, do mais antigo ao atual (que ainda está em andamento)
    if periodo == "dia":
        formato = "%d/%m"
        inicios = [hoje - timedelta(days=i) for i in range(6, -1, -1)]
    elif periodo == "semana":
        formato = "sem %d/%m"
        segunda = hoje - timedelta(days=hoje.weekday())
        inicios = [segunda - timedelta(weeks=i) for i in range(7, -1, -1)]
    else:
        formato = "%m/%Y"
        mes_atual = hoje.year * 12 + hoje.month - 1
        inicios = [date(m // 12, m % 12 + 1, 1) for m in range(mes_atual - 5, mes_atual + 1)]

    contagem = [0] * len(inicios)
    for dia, quantidade in cliques_por_data(db, usuario_atual.id, inicios[0]).items():
        contagem[bisect_right(inicios, dia) - 1] += quantidade

    total_cliques = (
        db.query(func.count(Click.id))
        .join(Link, Click.link_id == Link.id)
        .filter(Link.user_id == usuario_atual.id)
        .scalar()
    )

    return EvolucaoResponse(
        periodo=periodo,
        total_cliques=total_cliques,
        pontos=[
            PontoEvolucao(label=inicio.strftime(formato), cliques=quantidade)
            for inicio, quantidade in zip(inicios, contagem)
        ],
    )
