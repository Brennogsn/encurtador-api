"""Telas do administrador."""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.auth import (
    eh_admin,
    get_admin,
    hash_senha,
)
from app.database import get_db
from app.models import (
    AcaoAdmin,
    Click,
    Link,
    User,
)
from app.rotas.comum import (
    FUSO,
    ITENS_NA_LISTA,
    apagar_conta,
    criar_conta,
    inicio_do_dia,
)
from app.schemas import (
    AcaoAdminResponse,
    ContaAdmin,
    ContaBloqueio,
    ContasResponse,
    LinkAdmin,
    LinkAtivo,
    LinksAdminResponse,
    RedefinirSenha,
    ResumoAdmin,
    UsuarioRegistrar,
    UsuarioResponse,
)

router = APIRouter()

GUARDAR_HISTORICO = timedelta(days=90)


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
