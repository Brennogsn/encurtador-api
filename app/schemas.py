from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    StringConstraints,
)


def exigir_dominio(url: HttpUrl) -> HttpUrl:
    if "." not in (url.host or "").strip("."):
        raise ValueError("a URL precisa de um domínio completo, como exemplo.com")
    return url


def exigir_senha_valida(senha: str) -> str:
    if "\0" in senha:
        raise ValueError("a senha tem um caractere inválido")
    return senha


def exigir_ate_72_bytes(senha: str) -> str:
    if len(senha.encode()) > 72:  # o bcrypt ignora o que passa disso
        raise ValueError("a senha pode ter no máximo 72 caracteres")
    return senha


def exigir_admin(valor: str) -> str:
    if valor != "admin":
        raise ValueError("Digite um e-mail válido.")
    return valor


# Senha digitada para conferir: aceita as longas, criadas antes do limite de 72
SenhaDigitada = Annotated[str, Field(max_length=1024), AfterValidator(exigir_senha_valida)]
SenhaNova = Annotated[SenhaDigitada, Field(min_length=8), AfterValidator(exigir_ate_72_bytes)]


class LinkCreate(BaseModel):
    url_original: Annotated[HttpUrl, AfterValidator(exigir_dominio)]

class LinkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    codigo_curto: str
    url_original: str

class LinkTesteResponse(LinkResponse):
    token: str

class ResgatarLink(BaseModel):
    token: str

class InteresseDominioCreate(BaseModel):
    dominio: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            to_lower=True,
            max_length=253,
            pattern=r"^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$",
        ),
    ]

class InteresseDominioResponse(BaseModel):
    dominio: str | None

class StatsResponse(BaseModel):
    codigo_curto: str
    url_original: str
    total_clicks: int
    criado_em: datetime

class UsuarioRegistrar(BaseModel):
    nome: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    email: EmailStr
    senha: SenhaNova

# "admin" é o atalho para a conta de administrador
ApelidoAdmin = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True), AfterValidator(exigir_admin)]


class UsuarioLogin(BaseModel):
    email: EmailStr | ApelidoAdmin
    senha: SenhaDigitada

class UsuarioResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    nome: str
    email: str
    criado_em: datetime
    admin: bool = False

class ContaAdmin(UsuarioResponse):
    total_links: int
    total_cliques: int
    bloqueado_em: datetime | None

class ContasResponse(BaseModel):
    total: int
    contas: list[ContaAdmin]

class ContaBloqueio(BaseModel):
    bloqueada: bool

class RedefinirSenha(BaseModel):
    nova_senha: SenhaNova

class LinkAdmin(BaseModel):
    codigo_curto: str
    url_original: str
    criado_em: datetime
    total_clicks: int
    dono_email: str | None  # vazio nos links de teste, feitos sem conta
    ativo: bool

class LinksAdminResponse(BaseModel):
    total: int
    links: list[LinkAdmin]

class LinkAtivo(BaseModel):
    ativo: bool

class AcaoAdminResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    descricao: str
    criado_em: datetime

class ResumoAdmin(BaseModel):
    contas: int
    contas_novas_7_dias: int
    contas_bloqueadas: int
    links: int
    links_desativados: int
    cliques: int
    cliques_hoje: int

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"

class CliquesPorDia(BaseModel):
    dia: date
    cliques: int

class CliquesPorDispositivo(BaseModel):
    desktop: int
    mobile: int
    tablet: int

class LinkRanking(BaseModel):
    codigo_curto: str
    url_original: str
    total_clicks: int

class DashboardResumo(BaseModel):
    total_links: int
    total_cliques: int
    cliques_hoje: int
    taxa_cliques: float
    cliques_por_dia: list[CliquesPorDia]
    cliques_por_dispositivo: CliquesPorDispositivo
    top_links: list[LinkRanking]

class PontoEvolucao(BaseModel):
    label: str
    cliques: int

class EvolucaoResponse(BaseModel):
    periodo: str
    total_cliques: int
    pontos: list[PontoEvolucao]

class VisitaCreate(BaseModel):
    aparelho: UUID
    modelo: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None

class VisitaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    criado_em: datetime
    pais: str | None
    cidade: str | None

class AparelhoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    tipo: str
    modelo: str | None
    sistema: str
    navegador: str
    primeira_visita: datetime
    ultima_visita: datetime
    total_visitas: int
    visitas: list[VisitaResponse]

class VisitantesResponse(BaseModel):
    total_aparelhos: int
    voltaram: int
    aparelhos: list[AparelhoResponse]

class AlterarSenha(BaseModel):
    senha_atual: SenhaDigitada
    nova_senha: SenhaNova

class ExcluirConta(BaseModel):
    senha: SenhaDigitada
