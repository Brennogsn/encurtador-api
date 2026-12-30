import logging
import os
import secrets
import string
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from urllib.parse import unquote
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import HttpUrl
from sqlalchemy import func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from user_agents import parse as parse_user_agent

from app.auth import (
    conferir_login,
    criar_token_link,
    criar_token_login,
    eh_admin,
    eh_email_admin,
    get_admin,
    get_current_user,
    gerar_hash,
    hash_senha,
    ler_token_link,
)
from app.database import get_db
from app.models import (
    AcaoAdmin,
    Aparelho,
    Click,
    InteresseDominio,
    Link,
    Tentativa,
    TesteVisitante,
    User,
    Visita,
)
from app.schemas import (
    AcaoAdminResponse,
    AlterarSenha,
    AparelhoResponse,
    CliquesPorDia,
    CliquesPorDispositivo,
    ContaAdmin,
    ContaBloqueio,
    ContasResponse,
    DashboardResumo,
    EvolucaoResponse,
    ExcluirConta,
    InteresseDominioCreate,
    InteresseDominioResponse,
    LinkAdmin,
    LinkAtivo,
    LinkCreate,
    LinkRanking,
    LinkResponse,
    LinksAdminResponse,
    LinkTesteResponse,
    PontoEvolucao,
    RedefinirSenha,
    ResgatarLink,
    ResumoAdmin,
    StatsResponse,
    Token,
    UsuarioLogin,
    UsuarioRegistrar,
    UsuarioResponse,
    VisitaCreate,
    VisitantesResponse,
    VisitaResponse,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("encurtador")

router = APIRouter()

URL_FRONTEND = os.getenv("FRONTEND_URL", "https://linklab-frontend.vercel.app")
DOMINIOS_CURTOS = os.getenv(
    "DOMINIOS_CURTOS", "lklab.vercel.app,encurtador-api.vercel.app"
).split(",")
def pagina_de_aviso(titulo: str, texto: str) -> str:
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{titulo} - LinkLab</title>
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
  <h1>{titulo}</h1>
  <p>{texto}</p>
  <a href="{URL_FRONTEND}">Criar meu link curto</a>
</body>
</html>"""


PAGINA_NAO_ENCONTRADO = pagina_de_aviso(
    "Link não encontrado", "Ele pode ter sido digitado errado ou apagado por quem criou."
)
PAGINA_DESATIVADO = pagina_de_aviso(
    "Link desativado", "Este link foi desativado pela administração do LinkLab."
)


# Fuso usado para decidir em que "dia" um clique caiu.
FUSO = ZoneInfo(os.getenv("APP_TIMEZONE", "America/Sao_Paulo"))
CARACTERES = string.ascii_letters + string.digits
RESERVADOS = {"links", "redoc"}  # rotas da API com o tamanho de um código
TENTATIVAS_CODIGO = 5
TESTES_POR_DIA = int(os.getenv("TESTES_POR_DIA", "5"))  # por IP, sem conta


INTERVALO_VISITA = timedelta(minutes=30)  # abrir várias páginas seguidas é uma visita só
GUARDAR_VISITAS = timedelta(days=90)
MAX_APARELHOS_POR_DIA = 1000  # protege o banco grátis se alguém tentar encher a tabela
APARELHOS_NA_LISTA = 100
VISITAS_POR_APARELHO = 10
MAX_APARELHOS_POR_IP = 20  # por dia: uma pessoa só não consegue gastar o limite de todos
MAX_CLIQUES_POR_DIA = 10_000  # por link; depois disso ele redireciona, mas não conta
LINKS_POR_DIA = int(os.getenv("LINKS_POR_DIA", "200"))  # por conta
CADASTROS_POR_DIA = int(os.getenv("CADASTROS_POR_DIA", "20"))  # por IP
SENHAS_ERRADAS = 5  # por pessoa e conta, a cada JANELA_SENHA
SENHAS_ERRADAS_POR_IP = 30  # somando todas as contas que ela tentar
JANELA_SENHA = timedelta(minutes=15)
UM_DIA = timedelta(days=1)
GUARDAR_HISTORICO = timedelta(days=90)
ITENS_NA_LISTA = 100  # nas telas do administrador


def validar_destino(url: HttpUrl, request: Request) -> str:
    """Um link curto que aponta para outro link curto pode criar um redirecionamento sem fim."""
    if (url.host or "").rstrip(".") in {*DOMINIOS_CURTOS, request.url.hostname}:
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


# ---------- Autenticação ----------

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

@router.post("/auth/registrar", response_model=UsuarioResponse)
def registrar(dados: UsuarioRegistrar, request: Request, db: Session = Depends(get_db)):
    limitar(
        db,
        {f"cadastro:{ip_do_visitante(request)}": CADASTROS_POR_DIA},
        UM_DIA,
        "Muitos cadastros feitos daqui. Tente de novo amanhã.",
    )
    usuario = criar_conta(db, dados)
    logger.info(f"Usuário registrado: {usuario.id}")
    return usuario

@router.post("/auth/login", response_model=Token)
def login(dados: UsuarioLogin, request: Request, db: Session = Depends(get_db)):
    usuario = buscar_usuario_por_email(db, dados.email)

    erro = HTTPException(status_code=401, detail="E-mail ou senha incorretos")
    exigir_senha(db, request, usuario, dados.email, dados.senha, erro)

    if usuario.bloqueado_em:
        raise HTTPException(status_code=403, detail="Esta conta está bloqueada.")

    token = criar_token_login(usuario)
    logger.info(f"Login realizado: {usuario.id}")
    return Token(access_token=token)

@router.get("/auth/me", response_model=UsuarioResponse)
def me(usuario_atual: User = Depends(get_current_user)):
    resposta = UsuarioResponse.model_validate(usuario_atual)
    resposta.admin = eh_admin(usuario_atual)
    return resposta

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

# ---------- Visitantes do site ----------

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

# ---------- Administração de contas ----------

@router.get("/admin/contas", response_model=ContasResponse)
def listar_contas(busca: str = "", db: Session = Depends(get_db), _: User = Depends(get_admin)):
    """As contas mais novas primeiro; `busca` procura no nome e no e-mail."""
    filtro = or_(
        User.nome.icontains(busca, autoescape=True),
        User.email.icontains(busca, autoescape=True),
    )
    linhas = (
        db.query(User, func.count(Link.id.distinct()), func.count(Click.id))
        .outerjoin(Link, Link.user_id == User.id)
        .outerjoin(Click, Click.link_id == Link.id)
        .filter(filtro)
        .group_by(User.id)
        .order_by(User.id.desc())
        .limit(ITENS_NA_LISTA)
        .all()
    )
    return ContasResponse(
        total=db.query(func.count(User.id)).filter(filtro).scalar(),
        contas=[
            ContaAdmin(
                id=conta.id,
                nome=conta.nome,
                email=conta.email,
                criado_em=conta.criado_em,
                admin=eh_admin(conta),
                total_links=total_links,
                total_cliques=total_cliques,
                bloqueado_em=conta.bloqueado_em,
            )
            for conta, total_links, total_cliques in linhas
        ],
    )

def anotar(db: Session, descricao: str):
    """Entra no histórico junto com a mudança: ou as duas são salvas, ou nenhuma."""
    db.add(AcaoAdmin(descricao=descricao))
    # As ações citam e-mails: some com as antigas para não guardar dado pessoal para sempre
    db.query(AcaoAdmin).filter(
        AcaoAdmin.criado_em < datetime.now(FUSO) - GUARDAR_HISTORICO
    ).delete()

def buscar_conta_comum(db: Session, conta_id: int) -> User:
    conta = db.get(User, conta_id)
    if not conta:
        raise HTTPException(status_code=404, detail="Conta não encontrada")
    if eh_admin(conta):
        raise HTTPException(
            status_code=400, detail="Isso não pode ser feito na conta de administrador."
        )
    return conta

@router.post("/admin/contas", response_model=UsuarioResponse, status_code=201)
def admin_criar_conta(
    dados: UsuarioRegistrar, db: Session = Depends(get_db), _: User = Depends(get_admin)
):
    conta = criar_conta(db, dados)
    anotar(db, f"Criou a conta {conta.email}")
    db.commit()
    return conta

@router.patch("/admin/contas/{conta_id}", status_code=204)
def admin_bloquear_conta(
    conta_id: int,
    dados: ContaBloqueio,
    db: Session = Depends(get_db),
    _: User = Depends(get_admin),
):
    """Conta bloqueada não entra no site, mas os links dela continuam funcionando."""
    conta = buscar_conta_comum(db, conta_id)
    if bool(conta.bloqueado_em) == dados.bloqueada:
        return
    conta.bloqueado_em = datetime.now(FUSO) if dados.bloqueada else None
    if dados.bloqueada:
        conta.versao_sessao += 1  # desbloquear depois não traz de volta um login antigo
    anotar(db, f"{'Bloqueou' if dados.bloqueada else 'Desbloqueou'} a conta {conta.email}")
    db.commit()

@router.put("/admin/contas/{conta_id}/senha", status_code=204)
def admin_redefinir_senha(
    conta_id: int,
    dados: RedefinirSenha,
    db: Session = Depends(get_db),
    _: User = Depends(get_admin),
):
    conta = buscar_conta_comum(db, conta_id)
    conta.senha_hash = hash_senha(dados.nova_senha)
    conta.versao_sessao += 1
    anotar(db, f"Redefiniu a senha de {conta.email}")
    db.commit()

@router.delete("/admin/contas/{conta_id}/sessoes", status_code=204)
def admin_encerrar_sessoes(
    conta_id: int, db: Session = Depends(get_db), _: User = Depends(get_admin)
):
    conta = buscar_conta_comum(db, conta_id)
    conta.versao_sessao += 1
    anotar(db, f"Encerrou as sessões de {conta.email}")
    db.commit()

@router.delete("/admin/contas/{conta_id}", status_code=204)
def admin_excluir_conta(
    conta_id: int, db: Session = Depends(get_db), _: User = Depends(get_admin)
):
    """Apaga a conta, os links e os cliques dela."""
    conta = buscar_conta_comum(db, conta_id)
    anotar(db, f"Excluiu a conta {conta.email}")
    apagar_conta(db, conta)

# ---------- Administração do site ----------

@router.get("/admin/links", response_model=LinksAdminResponse)
def admin_listar_links(
    busca: str = "", db: Session = Depends(get_db), _: User = Depends(get_admin)
):
    """Links de todas as contas; `busca` procura no código, no destino e no e-mail do dono."""
    base = db.query(Link).outerjoin(User, Link.user_id == User.id)
    if busca:
        base = base.filter(
            or_(
                Link.codigo_curto.icontains(busca, autoescape=True),
                Link.url_original.icontains(busca, autoescape=True),
                User.email.icontains(busca, autoescape=True),
            )
        )
    cliques = (
        select(func.count(Click.id)).where(Click.link_id == Link.id).correlate(Link).scalar_subquery()
    )
    linhas = (
        base.with_entities(Link, User.email, cliques)
        .order_by(Link.id.desc())
        .limit(ITENS_NA_LISTA)
        .all()
    )
    return LinksAdminResponse(
        total=base.count(),
        links=[
            LinkAdmin(
                codigo_curto=link.codigo_curto,
                url_original=link.url_original,
                criado_em=link.criado_em,
                total_clicks=total,
                dono_email=email,
                ativo=link.desativado_em is None,
            )
            for link, email, total in linhas
        ],
    )

@router.patch("/admin/links/{codigo}", status_code=204)
def admin_ativar_link(
    codigo: str,
    dados: LinkAtivo,
    db: Session = Depends(get_db),
    _: User = Depends(get_admin),
):
    link = db.query(Link).filter(Link.codigo_curto == codigo).first()
    if not link:
        raise HTTPException(status_code=404, detail="Link não encontrado")
    if (link.desativado_em is None) == dados.ativo:
        return
    link.desativado_em = None if dados.ativo else datetime.now(FUSO)
    anotar(db, f"{'Reativou' if dados.ativo else 'Desativou'} o link /{codigo}")
    db.commit()

@router.get("/admin/resumo", response_model=ResumoAdmin)
def admin_resumo(db: Session = Depends(get_db), _: User = Depends(get_admin)):
    hoje = datetime.now(FUSO).date()
    contas, novas, bloqueadas = db.query(
        func.count(User.id),
        func.count().filter(User.criado_em >= inicio_do_dia(hoje - timedelta(days=6))),
        func.count(User.bloqueado_em),
    ).one()
    links, desativados = db.query(func.count(Link.id), func.count(Link.desativado_em)).one()
    cliques, cliques_hoje = db.query(
        func.count(Click.id), func.count().filter(Click.timestamp >= inicio_do_dia(hoje))
    ).one()
    return ResumoAdmin(
        contas=contas,
        contas_novas_7_dias=novas,
        contas_bloqueadas=bloqueadas,
        links=links,
        links_desativados=desativados,
        cliques=cliques,
        cliques_hoje=cliques_hoje,
    )

@router.get("/admin/historico", response_model=list[AcaoAdminResponse])
def admin_historico(db: Session = Depends(get_db), _: User = Depends(get_admin)):
    return db.query(AcaoAdmin).order_by(AcaoAdmin.id.desc()).limit(ITENS_NA_LISTA).all()

# ---------- Estatísticas de um link + redirect público ----------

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

def cliques_de_hoje(db: Session, link_id: int) -> int:
    hoje = datetime.now(FUSO).date()
    return (
        db.query(func.count(Click.id))
        .filter(Click.link_id == link_id, Click.timestamp >= inicio_do_dia(hoje))
        .scalar()
    )

@router.get("/{codigo}")
def redirecionar(codigo: str, request: Request, db: Session = Depends(get_db)):
    link = db.query(Link).filter(Link.codigo_curto == codigo).first()

    if not link:
        logger.warning(f"Tentativa de acessar código inexistente: {codigo}")
        if "text/html" in request.headers.get("accept", ""):
            return HTMLResponse(PAGINA_NAO_ENCONTRADO, status_code=404)
        raise HTTPException(status_code=404, detail="Link não encontrado")

    if link.desativado_em:
        if "text/html" in request.headers.get("accept", ""):
            return HTMLResponse(PAGINA_DESATIVADO, status_code=410)
        raise HTTPException(status_code=410, detail="Link desativado")

    # Prévias de link (LinkedIn, WhatsApp...) também acessam a URL; não contam como clique.
    dispositivo, robo = interpretar_user_agent(request.headers.get("user-agent", ""))
    destino = link.url_original
    if not robo and cliques_de_hoje(db, link.id) < MAX_CLIQUES_POR_DIA:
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
    request: Request,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    """Derruba as outras sessões; quem trocou continua com o token novo da resposta."""
    erro = HTTPException(status_code=400, detail="Senha atual incorreta")
    exigir_senha(db, request, usuario_atual, usuario_atual.email, dados.senha_atual, erro)

    usuario_atual.senha_hash = hash_senha(dados.nova_senha)
    usuario_atual.versao_sessao += 1
    db.commit()

    logger.info(f"Senha alterada: {usuario_atual.id}")
    return {
        "detail": "Senha alterada com sucesso",
        "access_token": criar_token_login(usuario_atual),
    }

def apagar_conta(db: Session, usuario: User):
    # O e-mail do admin é reservado: se a conta sumisse, ninguém conseguiria criá-la de novo
    if eh_admin(usuario):
        raise HTTPException(
            status_code=400, detail="A conta de administrador não pode ser excluída."
        )
    db.delete(usuario)
    db.commit()

@router.delete("/auth/me")
def excluir_conta(
    dados: ExcluirConta,
    request: Request,
    db: Session = Depends(get_db),
    usuario_atual: User = Depends(get_current_user),
):
    erro = HTTPException(status_code=400, detail="Senha incorreta")
    exigir_senha(db, request, usuario_atual, usuario_atual.email, dados.senha, erro)

    user_id = usuario_atual.id
    apagar_conta(db, usuario_atual)

    logger.info(f"Conta excluída: {user_id}")
    return {"detail": "Conta excluída com sucesso"}
