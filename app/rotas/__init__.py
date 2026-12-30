import logging

from fastapi import APIRouter

from app.rotas import admin, contas, dominios, links, painel, publico, visitantes

logging.basicConfig(level=logging.INFO)

router = APIRouter()
# publico fica por último: /{codigo} aceitaria qualquer um dos caminhos acima
for modulo in (contas, links, painel, visitantes, admin, dominios, publico):
    router.include_router(modulo.router)
