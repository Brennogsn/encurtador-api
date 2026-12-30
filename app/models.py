from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Uuid, text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class Configuracao(Base):
    __tablename__ = "configuracoes"

    chave = Column(String, primary_key=True)
    valor = Column(String, nullable=False)

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    nome = Column(String, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    senha_hash = Column(String, nullable=False)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())
    bloqueado_em = Column(DateTime(timezone=True), nullable=True)
    # Vai dentro do token de login: aumentar o número derruba todas as sessões da conta
    versao_sessao = Column(Integer, nullable=False, default=0, server_default=text("0"))

    links = relationship("Link", back_populates="dono", cascade="all, delete-orphan")

class Link(Base):
    __tablename__ = "links"

    id = Column(Integer, primary_key=True, index=True)
    url_original = Column(String, nullable=False)
    codigo_curto = Column(String, unique=True, index=True, nullable=False)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())
    # Nulo enquanto o link é um teste de visitante, ainda sem conta
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    desativado_em = Column(DateTime(timezone=True), nullable=True)

    dono = relationship("User", back_populates="links")
    cliques = relationship("Click", back_populates="link", cascade="all, delete-orphan")

class TesteVisitante(Base):
    """Registra os testes sem conta para limitar abusos. O IP nunca é salvo, só um hash."""

    __tablename__ = "testes_visitante"

    id = Column(Integer, primary_key=True)
    ip_hash = Column(String, index=True, nullable=False)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())

class Tentativa(Base):
    """Ações repetidas recentes (login errado, cadastro...) para limitar abusos; some em 24 horas."""

    __tablename__ = "tentativas"

    id = Column(Integer, primary_key=True)
    chave = Column(String, index=True, nullable=False)  # hash: não guarda o IP nem o e-mail
    criado_em = Column(DateTime(timezone=True), server_default=func.now(), index=True)

class InteresseDominio(Base):
    """Lista de espera do domínio personalizado: um domínio por usuário."""

    __tablename__ = "interesses_dominio"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    dominio = Column(String, nullable=False)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())

class AcaoAdmin(Base):
    """Histórico do administrador. Guarda o texto pronto, porque a conta ou o link podem sumir."""

    __tablename__ = "acoes_admin"

    id = Column(Integer, primary_key=True)
    descricao = Column(String, nullable=False)
    criado_em = Column(DateTime(timezone=True), server_default=func.now())

class Aparelho(Base):
    """Navegador que visitou o site, reconhecido por um código aleatório. O IP nunca é salvo."""

    __tablename__ = "aparelhos"

    id = Column(Uuid, primary_key=True)
    tipo = Column(String, nullable=False)  # "desktop" | "mobile" | "tablet"
    modelo = Column(String, nullable=True)  # ex: "iPhone"; no computador fica vazio
    sistema = Column(String, nullable=False)
    navegador = Column(String, nullable=False)
    primeira_visita = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    ultima_visita = Column(DateTime(timezone=True), server_default=func.now(), index=True)

    visitas = relationship(
        "Visita",
        back_populates="aparelho",
        order_by="Visita.criado_em.desc()",
        passive_deletes=True,
    )

class Visita(Base):
    __tablename__ = "visitas"

    id = Column(Integer, primary_key=True)
    aparelho_id = Column(
        Uuid, ForeignKey("aparelhos.id", ondelete="CASCADE"), index=True, nullable=False
    )
    criado_em = Column(DateTime(timezone=True), server_default=func.now(), index=True)
    pais = Column(String, nullable=True)
    cidade = Column(String, nullable=True)

    aparelho = relationship("Aparelho", back_populates="visitas")

class Click(Base):
    __tablename__ = "clicks"

    id = Column(Integer, primary_key=True, index=True)
    link_id = Column(Integer, ForeignKey("links.id"), nullable=False)
    timestamp = Column(DateTime(timezone=True), server_default=func.now())
    device_type = Column(String, nullable=True)  # "desktop" | "mobile" | "tablet"

    link = relationship("Link", back_populates="cliques")
