"""Redirecionamento do link curto. É o último router, porque /{codigo} pega qualquer caminho."""
import os
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    Click,
    Link,
)
from app.rotas.comum import FUSO, inicio_do_dia, interpretar_user_agent, logger

router = APIRouter()

URL_FRONTEND = os.getenv("FRONTEND_URL", "https://linklab-frontend.vercel.app")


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

MAX_CLIQUES_POR_DIA = 10_000  # por link; depois disso ele redireciona, mas não conta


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
