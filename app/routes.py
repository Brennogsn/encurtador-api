import logging
import os
import secrets
import string
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import HttpUrl
from sqlalchemy import func, literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from user_agents import parse as parse_user_agent

from app.auth import (
    criar_access_token,
    criar_token_link,
    get_current_user,
    hash_ip,
    hash_senha,
    ler_token_link,
    verificar_senha,
)
from app.database import get_db
from app.models import Click, InteresseDominio, Link, TesteVisitante, User
from app.schemas import (
    AlterarSenha,
    CliquesPorDia,
    CliquesPorDispositivo,
    DashboardResumo,
    EvolucaoResponse,
    InteresseDominioCreate,
    InteresseDominioResponse,
    LinkCreate,
    LinkRanking,
    LinkResponse,
    LinkTesteResponse,
    PontoEvolucao,
    ResgatarLink,
    StatsResponse,
    Token,
    UsuarioLogin,
    UsuarioRegistrar,
    UsuarioResponse,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("encurtador")

router = APIRouter()

URL_FRONTEND = os.getenv("FRONTEND_URL", "https://linklab-frontend.vercel.app")
DOMINIOS_CURTOS = os.getenv(
    "DOMINIOS_CURTOS", "lklab.vercel.app,encurtador-api.vercel.app"
).split(",")
PAGINA_NAO_ENCONTRADO = f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Link não encontrado - LinkLab</title>
  <style>
    body {{ margin: 0; min-height: 100vh; display: flex; flex-direction: column; gap: 16px;
      align-items: center; justify-content: center; text-align: center; padding: 24px;
      box-sizing: border-box; background: #0a0a12; color: #fff; font-family: system-ui, sans-serif }}
    p {{ margin: 0; color: #9ca3af }}
    a {{ background: #9333ea; color: #fff; padding: 12px 24px; border-radius: 8px;
      text-decoration: none; font-weight: 500 }}
  </style>
</head>
<body>
  <h1>Link não encontrado</h1>
  <p>Ele pode ter sido digitado errado ou apagado por quem criou.</p>
  <a href="{URL_FRONTEND}">Criar meu link curto</a>
</body>
</html>"""

# Fuso usado para decidir em que "dia" um clique caiu.
FUSO = ZoneInfo(os.getenv("APP_TIMEZONE", "America/Sao_Paulo"))
CARACTERES = string.ascii_letters + string.digits
RESERVADOS = {"links", "redoc"}  # rotas da API com o tamanho de um código
TENTATIVAS_CODIGO = 5
TESTES_POR_DIA = int(os.getenv("TESTES_POR_DIA", "5"))  # por IP, sem conta


def validar_destino(url: HttpUrl, request: Request) -> str:
    """Um link curto que aponta para outro link curto pode criar um redirecionamento sem fim."""
    if url.host in {*DOMINIOS_CURTOS, request.url.hostname}:
        raise HTTPException(status_code=400, detail="Esse endereço já é um link curto do LinkLab.")
    return str(url)


def gerar_codigo(tamanho=5):
    while (codigo := "".join(secrets.choice(CARACTERES) for _ in range(tamanho))) in RESERVADOS:
        pass
    return codigo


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
    try:
        db.commit()
    except IntegrityError:  # dois cadastros iguais ao mesmo tempo
        db.rollback()
        raise HTTPException(status_code=400, detail="E-mail já cadastrado")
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
    novo_link = salvar_link(db, validar_destino(link.url_original, request), usuario_atual.id)
    logger.info(f"Link criado: {novo_link.codigo_curto} (usuário {usuario_atual.id})")
    return novo_link

@router.post("/shorten/teste", response_model=LinkTesteResponse)
def criar_link_teste(link: LinkCreate, request: Request, db: Session = Depends(get_db)):
    """Link de teste para quem ainda não tem conta, com limite diário por IP."""
    destino = validar_destino(link.url_original, request)
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "")
    ip_hash = hash_ip(ip)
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
        if "text/html" in request.headers.get("accept", ""):
            return HTMLResponse(PAGINA_NAO_ENCONTRADO, status_code=404)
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

# ---------- Domínio personalizado (lista de espera) ----------

@router.get("/dominios/interesse", response_model=InteresseDominioResponse)
def ver_interesse_dominio(
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    interesse = db.get(InteresseDominio, usuario_atual.id)
    return InteresseDominioResponse(dominio=interesse.dominio if interesse else None)

@router.put("/dominios/interesse", response_model=InteresseDominioResponse)
def registrar_interesse_dominio(
    dados: InteresseDominioCreate,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    db.merge(InteresseDominio(user_id=usuario_atual.id, dominio=dados.dominio))
    db.commit()
    return InteresseDominioResponse(dominio=dados.dominio)

@router.delete("/dominios/interesse", response_model=InteresseDominioResponse)
def remover_interesse_dominio(
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    db.query(InteresseDominio).filter(InteresseDominio.user_id == usuario_atual.id).delete()
    db.commit()
    return InteresseDominioResponse(dominio=None)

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
