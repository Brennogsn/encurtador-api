import logging
import os
import secrets
import string
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, literal_column
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from user_agents import parse as parse_user_agent

from app.auth import criar_access_token, get_current_user, hash_senha, verificar_senha
from app.database import get_db
from app.models import Click, Link, User
from app.schemas import (
    AlterarSenha,
    CliquesPorDia,
    CliquesPorDispositivo,
    DashboardResumo,
    EvolucaoResponse,
    LinkCreate,
    LinkRanking,
    LinkResponse,
    PontoEvolucao,
    StatsResponse,
    Token,
    UsuarioLogin,
    UsuarioRegistrar,
    UsuarioResponse,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("encurtador")

router = APIRouter()

# Fuso usado para decidir em que "dia" um clique caiu.
FUSO = ZoneInfo(os.getenv("APP_TIMEZONE", "America/Sao_Paulo"))
CARACTERES = string.ascii_letters + string.digits
TENTATIVAS_CODIGO = 5


def gerar_codigo(tamanho=6):
    return "".join(secrets.choice(CARACTERES) for _ in range(tamanho))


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


# ---------- Autenticação ----------

@router.post("/auth/registrar", response_model=UsuarioResponse)
def registrar(dados: UsuarioRegistrar, db: Session = Depends(get_db)):
    if buscar_usuario_por_email(db, dados.email):
        raise HTTPException(status_code=400, detail="E-mail já cadastrado")

    novo_usuario = User(
        nome=dados.nome,
        email=dados.email.lower(),
        senha_hash=hash_senha(dados.senha),
    )
    db.add(novo_usuario)
    db.commit()
    db.refresh(novo_usuario)

    logger.info(f"Usuário registrado: {novo_usuario.id}")
    return novo_usuario

@router.post("/auth/login", response_model=Token)
def login(dados: UsuarioLogin, db: Session = Depends(get_db)):
    usuario = buscar_usuario_por_email(db, dados.email)

    if not usuario or not verificar_senha(dados.senha, usuario.senha_hash):
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos")

    token = criar_access_token({"sub": str(usuario.id)})
    logger.info(f"Login realizado: {usuario.id}")
    return Token(access_token=token)

@router.get("/auth/me", response_model=UsuarioResponse)
def me(usuario_atual: User = Depends(get_current_user)):
    return usuario_atual

# ---------- Links ----------

@router.post("/shorten", response_model=LinkResponse)
def criar_link(
    link: LinkCreate,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    # O código é aleatório: em caso de colisão com um existente, sorteia outro.
    for _ in range(TENTATIVAS_CODIGO):
        novo_link = Link(
            url_original=str(link.url_original),
            codigo_curto=gerar_codigo(),
            user_id=usuario_atual.id,
        )
        db.add(novo_link)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            continue
        logger.info(f"Link criado: {novo_link.codigo_curto} (usuário {usuario_atual.id})")
        return novo_link

    raise HTTPException(status_code=503, detail="Não foi possível gerar o link. Tente novamente.")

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

# ---------- Dashboard ----------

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

# ---------- Rotas públicas (estatísticas + redirect) ----------

@router.get("/stats/{codigo}", response_model=StatsResponse)
def estatisticas(codigo: str, db: Session = Depends(get_db)):
    link = db.query(Link).filter(Link.codigo_curto == codigo).first()

    if not link:
        raise HTTPException(status_code=404, detail="Link não encontrado")

    total = db.query(func.count(Click.id)).filter(Click.link_id == link.id).scalar()

    return StatsResponse(
        codigo_curto=link.codigo_curto,
        url_original=link.url_original,
        total_clicks=total,
        criado_em=link.criado_em,
    )

@router.get("/{codigo}")
def redirecionar(codigo: str, request: Request, db: Session = Depends(get_db)):
    link = db.query(Link).filter(Link.codigo_curto == codigo).first()

    if not link:
        logger.warning(f"Tentativa de acessar código inexistente: {codigo}")
        raise HTTPException(status_code=404, detail="Link não encontrado")

    # Prévias de link (LinkedIn, WhatsApp...) também acessam a URL; não contam como clique.
    dispositivo, robo = interpretar_user_agent(request.headers.get("user-agent", ""))
    destino = link.url_original
    if not robo:
        db.add(Click(link_id=link.id, device_type=dispositivo))
        db.commit()

    logger.info(f"Redirecionando: {codigo} (dispositivo: {dispositivo}, robô: {robo})")
    return RedirectResponse(url=destino)

# ---------- Estatísticas (evolução por período) ----------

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

# ---------- Conta (senha e exclusão) ----------

@router.put("/auth/senha")
def alterar_senha(
    dados: AlterarSenha,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    if not verificar_senha(dados.senha_atual, usuario_atual.senha_hash):
        raise HTTPException(status_code=400, detail="Senha atual incorreta")

    usuario_atual.senha_hash = hash_senha(dados.nova_senha)
    db.commit()

    logger.info(f"Senha alterada: {usuario_atual.id}")
    return {"detail": "Senha alterada com sucesso"}

@router.delete("/auth/me")
def excluir_conta(
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    user_id = usuario_atual.id
    db.delete(usuario_atual)
    db.commit()

    logger.info(f"Conta excluída: {user_id}")
    return {"detail": "Conta excluída com sucesso"}
