"""Lista de espera do domínio personalizado."""
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth import (
    get_current_user,
)
from app.database import get_db
from app.models import (
    InteresseDominio,
    User,
)
from app.schemas import (
    InteresseDominioCreate,
    InteresseDominioResponse,
)

router = APIRouter()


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
