import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.exc import DataError

from app.database import preparar_banco
from app.routes import router

# As prévias da Vercel usam o mesmo banco do site no ar: só a versão publicada mexe nas tabelas.
if os.getenv("VERCEL_ENV") != "preview":
    preparar_banco()

# Origens extras (domínio próprio, por exemplo), separadas por vírgula.
ORIGENS_EXTRAS = [
    origem.strip().rstrip("/")
    for origem in os.getenv("CORS_ORIGINS", "").split(",")
    if origem.strip()
]

app = FastAPI(
    title="Encurtador de Links API",
    description="API para encurtar URLs e ver estatísticas de cliques",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", *ORIGENS_EXTRAS],
    allow_origin_regex=r"https://linklab-frontend.*\.vercel\.app",
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(DataError)
def dados_que_o_banco_recusa(request: Request, erro: DataError):
    """Número grande demais ou caractere nulo: o erro é de quem pediu, não do servidor."""
    return JSONResponse({"detail": "Dados inválidos."}, status_code=400)


@app.get("/", include_in_schema=False)
def raiz():
    return RedirectResponse(url="/docs")


app.include_router(router)
