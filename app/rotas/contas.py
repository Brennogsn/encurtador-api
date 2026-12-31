"""Cadastro, login, senha e exclusão da própria conta."""
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth import (
    ADMIN_EMAIL,
    criar_token_login,
    eh_admin,
    get_current_user,
    hash_senha,
)
from app.database import get_db
from app.models import (
    User,
)
from app.rotas.comum import (
    UM_DIA,
    apagar_conta,
    buscar_usuario_por_email,
    criar_conta,
    exigir_senha,
    ip_do_visitante,
    limitar,
    logger,
)
from app.schemas import (
    AlterarSenha,
    ExcluirConta,
    Token,
    UsuarioLogin,
    UsuarioRegistrar,
    UsuarioResponse,
)

router = APIRouter()

CADASTROS_POR_DIA = int(os.getenv("CADASTROS_POR_DIA", "20"))  # por IP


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
    email = ADMIN_EMAIL if dados.email == "admin" else dados.email
    usuario = buscar_usuario_por_email(db, email)

    erro = HTTPException(status_code=401, detail="E-mail ou senha incorretos")
    exigir_senha(db, request, usuario, email, dados.senha, erro)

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
