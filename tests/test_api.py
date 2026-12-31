import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app import auth
from app.database import SessionLocal, engine, normalizar_url, preparar_banco
from app.main import app
from app.models import AcaoAdmin, Aparelho, Click, Link, Tentativa
from app.rotas import comum, contas, links, publico, visitantes

client = TestClient(app)


@pytest.fixture(autouse=True)
def sem_tentativas_anteriores():
    """Os testes usam todos o mesmo IP: os limites começam zerados em cada um."""
    with SessionLocal() as db:
        db.query(Tentativa).delete()
        db.commit()


def excluir_a_propria_conta(headers, senha="senha12345"):
    return client.request("DELETE", "/auth/me", headers=headers, json={"senha": senha})


def entrar(email, senha, ip="10.0.0.1"):
    return client.post(
        "/auth/login", json={"email": email, "senha": senha}, headers={"x-real-ip": ip}
    )


def criar_usuario_e_logar():
    """Cria um usuário com e-mail único e retorna o header de autorização pronto pra usar."""
    email = f"usuario_{uuid.uuid4().hex[:10]}@teste.com"
    senha = "senha12345"

    resposta_registro = client.post(
        "/auth/registrar",
        json={"nome": "Usuário Teste", "email": email, "senha": senha},
    )
    assert resposta_registro.status_code == 200

    resposta_login = client.post("/auth/login", json={"email": email, "senha": senha})
    assert resposta_login.status_code == 200
    token = resposta_login.json()["access_token"]

    return {"Authorization": f"Bearer {token}"}, email


# ---------- Autenticação ----------

def test_registrar_usuario():
    email = f"usuario_{uuid.uuid4().hex[:10]}@teste.com"
    response = client.post(
        "/auth/registrar",
        json={"nome": "Fulano", "email": email, "senha": "senha12345"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == email
    assert data["nome"] == "Fulano"
    assert "senha" not in data
    assert "senha_hash" not in data


def test_registrar_email_duplicado():
    email = f"usuario_{uuid.uuid4().hex[:10]}@teste.com"
    payload = {"nome": "Fulano", "email": email, "senha": "senha12345"}

    primeira = client.post("/auth/registrar", json=payload)
    assert primeira.status_code == 200

    segunda = client.post("/auth/registrar", json=payload)
    assert segunda.status_code == 400


def test_login_com_credenciais_corretas():
    _, email = criar_usuario_e_logar()
    assert email is not None


def test_login_com_senha_errada():
    email = f"usuario_{uuid.uuid4().hex[:10]}@teste.com"
    client.post(
        "/auth/registrar",
        json={"nome": "Fulano", "email": email, "senha": "senha12345"},
    )

    response = client.post("/auth/login", json={"email": email, "senha": "senha-errada"})
    assert response.status_code == 401


def test_auth_me_com_token_valido():
    headers, email = criar_usuario_e_logar()
    response = client.get("/auth/me", headers=headers)
    assert response.status_code == 200
    assert response.json()["email"] == email


def test_auth_me_sem_token():
    response = client.get("/auth/me")
    assert response.status_code == 401


# ---------- Links (exigem autenticação) ----------

def test_criar_link_sem_token_e_rejeitado():
    response = client.post("/shorten", json={"url_original": "https://exemplo.com"})
    assert response.status_code == 401


def test_criar_link_valido():
    headers, _ = criar_usuario_e_logar()
    response = client.post(
        "/shorten",
        json={"url_original": "https://exemplo.com"},
        headers=headers,
    )
    assert response.status_code == 200
    data = response.json()
    assert "codigo_curto" in data
    assert data["url_original"] == "https://exemplo.com/"


def test_criar_link_url_invalida():
    headers, _ = criar_usuario_e_logar()
    response = client.post(
        "/shorten",
        json={"url_original": "isso-nao-e-uma-url"},
        headers=headers,
    )
    assert response.status_code == 422


def test_listar_links_mostra_apenas_os_do_usuario_logado():
    headers_a, _ = criar_usuario_e_logar()
    headers_b, _ = criar_usuario_e_logar()

    client.post(
        "/shorten", json={"url_original": "https://do-usuario-a.com"}, headers=headers_a
    )

    resposta_a = client.get("/links", headers=headers_a)
    resposta_b = client.get("/links", headers=headers_b)

    urls_a = [item["url_original"] for item in resposta_a.json()]
    urls_b = [item["url_original"] for item in resposta_b.json()]

    assert "https://do-usuario-a.com/" in urls_a
    assert "https://do-usuario-a.com/" not in urls_b


def test_redirecionar_link_existente():
    headers, _ = criar_usuario_e_logar()
    criar = client.post(
        "/shorten", json={"url_original": "https://google.com"}, headers=headers
    )
    codigo = criar.json()["codigo_curto"]

    response = client.get(f"/{codigo}", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "https://google.com/"


def test_redirecionar_codigo_inexistente():
    response = client.get("/codigo-que-nao-existe")
    assert response.status_code == 404
    assert response.json()["detail"] == "Link não encontrado"


def test_estatisticas_link_existente():
    headers, _ = criar_usuario_e_logar()
    criar = client.post(
        "/shorten", json={"url_original": "https://github.com"}, headers=headers
    )
    codigo = criar.json()["codigo_curto"]

    client.get(f"/{codigo}", follow_redirects=False)
    client.get(f"/{codigo}", follow_redirects=False)

    assert client.get(f"/stats/{codigo}").status_code == 401
    outro, _ = criar_usuario_e_logar()
    assert client.get(f"/stats/{codigo}", headers=outro).status_code == 404
    response = client.get(f"/stats/{codigo}", headers=headers)
    assert response.status_code == 200
    assert response.json()["total_clicks"] == 2


def test_estatisticas_codigo_inexistente():
    headers, _ = criar_usuario_e_logar()
    response = client.get("/stats/nao-existe-esse", headers=headers)
    assert response.status_code == 404


# ---------- Dashboard / resumo ----------

def test_resumo_sem_token_e_rejeitado():
    response = client.get("/dashboard/resumo")
    assert response.status_code == 401


def test_resumo_sem_links_retorna_zerado():
    headers, _ = criar_usuario_e_logar()
    response = client.get("/dashboard/resumo", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert data["total_links"] == 0
    assert data["total_cliques"] == 0
    assert data["cliques_hoje"] == 0
    assert data["taxa_cliques"] == 0.0
    assert len(data["cliques_por_dia"]) == 7
    assert data["top_links"] == []


def test_resumo_reflete_links_e_cliques_criados():
    headers, _ = criar_usuario_e_logar()
    criar = client.post(
        "/shorten", json={"url_original": "https://exemplo.com"}, headers=headers
    )
    codigo = criar.json()["codigo_curto"]

    client.get(f"/{codigo}", follow_redirects=False)
    client.get(f"/{codigo}", follow_redirects=False)

    response = client.get("/dashboard/resumo", headers=headers)
    data = response.json()

    assert data["total_links"] == 1
    assert data["total_cliques"] == 2
    assert data["cliques_hoje"] == 2
    assert data["taxa_cliques"] == 100.0
    assert data["cliques_por_dispositivo"]["desktop"] == 2
    assert len(data["top_links"]) == 1
    assert data["top_links"][0]["codigo_curto"] == codigo
    assert data["top_links"][0]["total_clicks"] == 2


def test_resumo_isola_dados_entre_usuarios():
    headers_a, _ = criar_usuario_e_logar()
    headers_b, _ = criar_usuario_e_logar()

    client.post(
        "/shorten", json={"url_original": "https://so-do-a.com"}, headers=headers_a
    )

    resumo_b = client.get("/dashboard/resumo", headers=headers_b)
    assert resumo_b.json()["total_links"] == 0


# ---------- Regressões ----------

UA_CELULAR = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def criar_codigo(headers):
    resposta = client.post(
        "/shorten", json={"url_original": "https://exemplo.com"}, headers=headers
    )
    return resposta.json()["codigo_curto"]


def registrar_clique_em(codigo, momento):
    with SessionLocal() as db:
        link = db.query(Link).filter(Link.codigo_curto == codigo).one()
        db.add(Click(link_id=link.id, device_type="desktop", timestamp=momento))
        db.commit()


def test_normalizar_url_do_banco():
    esperado = "postgresql+psycopg://u:s@host/db"
    assert normalizar_url("postgres://u:s@host/db") == esperado
    assert normalizar_url("postgresql://u:s@host/db") == esperado
    assert normalizar_url(esperado) == esperado


def test_login_ignora_maiusculas_no_email():
    _, email = criar_usuario_e_logar()
    credenciais = {"email": email.upper(), "senha": "senha12345"}
    assert client.post("/auth/login", json=credenciais).status_code == 200
    assert client.post("/auth/registrar", json={"nome": "X", **credenciais}).status_code == 400


def test_colisao_de_codigo_sorteia_outro(monkeypatch):
    headers, _ = criar_usuario_e_logar()
    existente = criar_codigo(headers)
    novo = f"n{uuid.uuid4().hex[:8]}"
    codigos = iter([existente, novo])
    monkeypatch.setattr(links, "gerar_codigo", lambda: next(codigos))
    assert criar_codigo(headers) == novo


def test_robo_e_redirecionado_mas_nao_conta_clique():
    headers, _ = criar_usuario_e_logar()
    codigo = criar_codigo(headers)
    resposta = client.get(
        f"/{codigo}",
        headers={"User-Agent": "LinkedInBot/1.0 (compatible; Mozilla/5.0; +http://www.linkedin.com)"},
        follow_redirects=False,
    )
    assert resposta.status_code == 307
    client.get(f"/{codigo}", headers={"User-Agent": UA_CELULAR}, follow_redirects=False)
    resumo = client.get("/dashboard/resumo", headers=headers).json()
    assert resumo["cliques_por_dispositivo"] == {"desktop": 0, "mobile": 1, "tablet": 0}


def test_clique_a_noite_conta_no_dia_do_brasil():
    headers, _ = criar_usuario_e_logar()
    codigo = criar_codigo(headers)
    ontem = datetime.now(comum.FUSO).date() - timedelta(days=1)
    # 23h de ontem no Brasil já é "hoje" em UTC
    registrar_clique_em(codigo, datetime.combine(ontem, time(23), tzinfo=comum.FUSO))

    dias = client.get("/dashboard/resumo", headers=headers).json()["cliques_por_dia"]
    assert dias[-1]["cliques"] == 0
    assert dias[-2] == {"dia": ontem.isoformat(), "cliques": 1}


@pytest.mark.parametrize("periodo, qtd", [("dia", 7), ("semana", 8), ("mes", 6)])
def test_evolucao_soma_cliques_sem_repetir_periodos(periodo, qtd):
    headers, _ = criar_usuario_e_logar()
    codigo = criar_codigo(headers)
    client.get(f"/{codigo}", follow_redirects=False)
    registrar_clique_em(codigo, datetime.now(comum.FUSO) - timedelta(days=400))

    dados = client.get(f"/estatisticas/evolucao?periodo={periodo}", headers=headers).json()
    labels = [ponto["label"] for ponto in dados["pontos"]]
    assert len(set(labels)) == qtd
    assert dados["pontos"][-1]["cliques"] == 1
    assert sum(ponto["cliques"] for ponto in dados["pontos"]) == 1
    assert dados["total_cliques"] == 2


def test_alterar_senha_e_excluir_conta():
    headers, email = criar_usuario_e_logar()
    codigo = criar_codigo(headers)
    client.get(f"/{codigo}", follow_redirects=False)

    errada = {"senha_atual": "nao-e-essa", "nova_senha": "outrasenha1"}
    assert client.put("/auth/senha", json=errada, headers=headers).status_code == 400
    certa = {"senha_atual": "senha12345", "nova_senha": "outrasenha1"}
    outro_aparelho = {"Authorization": f"Bearer {entrar(email, 'senha12345').json()['access_token']}"}
    troca = client.put("/auth/senha", json=certa, headers=headers)
    assert troca.status_code == 200
    # As sessões antigas caem; quem trocou segue com o token novo
    assert client.get("/auth/me", headers=outro_aparelho).status_code == 401
    assert client.get("/auth/me", headers=headers).status_code == 401
    headers = {"Authorization": f"Bearer {troca.json()['access_token']}"}
    assert entrar(email, "outrasenha1").status_code == 200

    assert excluir_a_propria_conta(headers, "senha12345").status_code == 400
    assert excluir_a_propria_conta(headers, "outrasenha1").status_code == 200
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.get(f"/{codigo}", follow_redirects=False).status_code == 404


def test_cors_libera_frontend_da_vercel():
    origem = "https://linklab-frontend.vercel.app"
    resposta = client.get("/auth/me", headers={"Origin": origem})
    assert resposta.headers["access-control-allow-origin"] == origem
    assert "access-control-allow-origin" not in client.get(
        "/auth/me", headers={"Origin": "https://outro-site.com"}
    ).headers


def test_chave_jwt_gerada_e_reaproveitada(monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    auth.obter_chave_jwt.cache_clear()
    primeira = auth.obter_chave_jwt()
    auth.obter_chave_jwt.cache_clear()  # simula outra instância subindo
    assert len(primeira) == 64
    assert auth.obter_chave_jwt() == primeira
    auth.obter_chave_jwt.cache_clear()


def test_editar_link_mantem_codigo_e_cliques():
    headers, _ = criar_usuario_e_logar()
    codigo = criar_codigo(headers)
    client.get(f"/{codigo}", follow_redirects=False)

    novo = {"url_original": "https://novo-destino.com/pagina"}
    assert client.patch(f"/links/{codigo}", json=novo, headers=headers).status_code == 200
    resposta = client.get(f"/{codigo}", follow_redirects=False)
    assert resposta.headers["location"] == novo["url_original"]
    assert client.get("/links", headers=headers).json()[0]["total_clicks"] == 2


def test_editar_link_rejeita_outro_usuario_e_url_invalida():
    dono, _ = criar_usuario_e_logar()
    outro, _ = criar_usuario_e_logar()
    codigo = criar_codigo(dono)
    novo = {"url_original": "https://malicioso.com"}
    assert client.patch(f"/links/{codigo}", json=novo).status_code == 401
    assert client.patch(f"/links/{codigo}", json=novo, headers=outro).status_code == 404
    invalida = {"url_original": "nao-e-url"}
    assert client.patch(f"/links/{codigo}", json=invalida, headers=dono).status_code == 422


# ---------- Teste sem conta ----------

def criar_teste(ip):
    return client.post(
        "/shorten/teste", json={"url_original": "https://exemplo.com"}, headers={"X-Real-IP": ip}
    )


def test_link_de_teste_funciona_e_e_resgatado_uma_vez():
    teste = criar_teste(uuid.uuid4().hex).json()
    redirecionar = client.get(f"/{teste['codigo_curto']}", follow_redirects=False)
    assert redirecionar.status_code == 307

    headers, _ = criar_usuario_e_logar()
    corpo = {"token": teste["token"]}
    assert client.post("/links/resgatar", json=corpo).status_code == 401
    assert client.post("/links/resgatar", json=corpo, headers=headers).status_code == 200
    link = client.get("/links", headers=headers).json()[0]
    assert (link["codigo_curto"], link["total_clicks"]) == (teste["codigo_curto"], 1)

    outro, _ = criar_usuario_e_logar()
    assert client.post("/links/resgatar", json=corpo, headers=outro).status_code == 404
    falso = {"token": "invalido"}
    assert client.post("/links/resgatar", json=falso, headers=outro).status_code == 404


def test_link_de_teste_tem_limite_por_ip():
    ip = uuid.uuid4().hex
    respostas = [criar_teste(ip).status_code for _ in range(links.TESTES_POR_DIA + 1)]
    assert respostas == [200] * links.TESTES_POR_DIA + [429]
    assert criar_teste(uuid.uuid4().hex).status_code == 200


def test_token_de_link_nao_serve_para_login():
    token = criar_teste(uuid.uuid4().hex).json()["token"]
    resposta = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resposta.status_code == 401


def em_paralelo(funcao, vezes):
    with ThreadPoolExecutor(vezes) as executor:
        return [f.result() for f in [executor.submit(funcao) for _ in range(vezes)]]


def test_limite_de_teste_resiste_a_pedidos_simultaneos():
    ip = uuid.uuid4().hex
    status = em_paralelo(lambda: criar_teste(ip).status_code, 12)
    assert status.count(200) == links.TESTES_POR_DIA


def test_cadastros_simultaneos_com_o_mesmo_email():
    dados = {"nome": "X", "email": f"{uuid.uuid4().hex}@teste.com", "senha": "senha12345"}
    status = em_paralelo(lambda: client.post("/auth/registrar", json=dados).status_code, 6)
    assert sorted(status) == [200, 400, 400, 400, 400, 400]


def test_instancias_simultaneas_preparam_o_banco():
    em_paralelo(preparar_banco, 5)


@pytest.mark.parametrize(
    "url, status",
    [
        ("https://asdf", 422),
        ("https://lklab.vercel.app/abcde", 400),
        ("https://linklab-frontend.vercel.app", 200),
    ],
)
def test_destinos_recusados(url, status):
    headers, _ = criar_usuario_e_logar()
    codigo = criar_codigo(headers)
    corpo = {"url_original": url}
    assert client.post("/shorten", json=corpo, headers=headers).status_code == status
    assert client.patch(f"/links/{codigo}", json=corpo, headers=headers).status_code == status


def test_link_inexistente_mostra_pagina_no_navegador():
    resposta = client.get("/zzzzzzz", headers={"Accept": "text/html,*/*"})
    assert resposta.status_code == 404
    assert "Link não encontrado" in resposta.text and "<html" in resposta.text


def test_nome_so_com_espacos_e_recusado():
    dados = {"nome": "   ", "email": f"{uuid.uuid4().hex}@teste.com", "senha": "senha12345"}
    assert client.post("/auth/registrar", json=dados).status_code == 422


def test_lista_de_espera_de_dominio():
    headers, _ = criar_usuario_e_logar()
    rota = "/dominios/interesse"
    assert client.get(rota).status_code == 401
    assert client.get(rota, headers=headers).json() == {"dominio": None}
    for dominio in ("Link.Loja.com.br", "outro.com"):
        resposta = client.put(rota, json={"dominio": dominio}, headers=headers)
        assert resposta.json() == {"dominio": dominio.lower()}
    assert client.get(rota, headers=headers).json() == {"dominio": "outro.com"}

    for invalido in ("loja", "https://loja.com", "loja .com", "-a.com", ""):
        assert client.put(rota, json={"dominio": invalido}, headers=headers).status_code == 422

    assert client.delete(rota, headers=headers).json() == {"dominio": None}
    client.put(rota, json={"dominio": "loja.com"}, headers=headers)
    assert excluir_a_propria_conta(headers).status_code == 200


# ---------- Visitantes do site ----------

IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)


def visitar(aparelho, user_agent=IPHONE, **corpo):
    return client.post(
        "/visitas",
        json={"aparelho": aparelho, **corpo},
        headers={
            "user-agent": user_agent,
            "x-vercel-ip-country": "BR",
            "x-vercel-ip-city": "S%C3%A3o%20Paulo",
        },
    )


@pytest.fixture
def admin(monkeypatch):
    headers, email = criar_usuario_e_logar()
    monkeypatch.setattr(auth, "ADMIN_EMAIL", email)
    return headers


def buscar_aparelho(admin, aparelho):
    lista = client.get("/visitas", headers=admin).json()["aparelhos"]
    return next((item for item in lista if item["id"] == aparelho), None)


def voltar_no_tempo(aparelho, **intervalo):
    with SessionLocal() as db:
        registro = db.get(Aparelho, uuid.UUID(aparelho))
        registro.ultima_visita -= timedelta(**intervalo)
        for visita in registro.visitas:
            visita.criado_em -= timedelta(**intervalo)
        db.commit()


def test_reconhece_o_aparelho_que_volta(admin):
    aparelho = str(uuid.uuid4())
    assert visitar(aparelho).status_code == 204
    visitar(aparelho)  # logo em seguida: ainda é a mesma visita

    dados = buscar_aparelho(admin, aparelho)
    assert (dados["tipo"], dados["modelo"], dados["sistema"]) == ("mobile", "iPhone", "iOS 18.1")
    assert dados["total_visitas"] == 1
    assert (dados["visitas"][0]["pais"], dados["visitas"][0]["cidade"]) == ("BR", "São Paulo")

    voltar_no_tempo(aparelho, hours=1)
    visitar(aparelho)
    assert buscar_aparelho(admin, aparelho)["total_visitas"] == 2


def test_so_o_admin_ve_os_visitantes(admin, monkeypatch):
    outro, _ = criar_usuario_e_logar()
    assert client.get("/visitas").status_code == 401
    assert client.get("/visitas", headers=outro).status_code == 403
    assert client.get("/auth/me", headers=outro).json()["admin"] is False
    assert client.get("/visitas", headers=admin).status_code == 200
    assert client.get("/auth/me", headers=admin).json()["admin"] is True

    monkeypatch.setattr(auth, "ADMIN_EMAIL", "")
    assert client.get("/visitas", headers=admin).status_code == 403


@pytest.mark.parametrize(
    "user_agent",
    [
        "Mozilla/5.0 (compatible; Googlebot/2.1)",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 HeadlessChrome/140.0.0.0 Safari/537.36",
    ],
)
def test_robo_nao_conta_como_visitante(admin, user_agent):
    aparelho = str(uuid.uuid4())
    visitar(aparelho, user_agent=user_agent)
    assert buscar_aparelho(admin, aparelho) is None


def test_visitas_simultaneas_contam_uma_vez(admin):
    aparelho = str(uuid.uuid4())
    with ThreadPoolExecutor(5) as executor:
        respostas = list(executor.map(lambda _: visitar(aparelho), range(5)))
    assert {r.status_code for r in respostas} == {204}
    assert buscar_aparelho(admin, aparelho)["total_visitas"] == 1


def test_visitante_pode_apagar_o_historico(admin):
    aparelho = str(uuid.uuid4())
    visitar(aparelho)
    assert client.delete(f"/visitas/{aparelho}").status_code == 204
    assert buscar_aparelho(admin, aparelho) is None


def test_visitas_antigas_sao_apagadas(admin):
    antigo = str(uuid.uuid4())
    visitar(antigo)
    voltar_no_tempo(antigo, days=91)
    visitar(str(uuid.uuid4()))
    assert buscar_aparelho(admin, antigo) is None


def test_limite_diario_de_aparelhos_novos(monkeypatch):
    monkeypatch.setattr(visitantes, "MAX_APARELHOS_POR_DIA", 0)
    assert visitar(str(uuid.uuid4())).status_code == 429


def test_codigo_de_aparelho_invalido():
    assert visitar("123").status_code == 422


def test_email_do_admin_fica_reservado(monkeypatch):
    # Ainda sem conta: ninguém pode se cadastrar com ele e virar administrador
    email = f"admin_{uuid.uuid4().hex[:10]}@teste.com"
    monkeypatch.setattr(auth, "ADMIN_EMAIL", email)
    dados = {"nome": "Outro", "email": email.upper(), "senha": "senha12345"}
    assert client.post("/auth/registrar", json=dados).status_code == 400


# ---------- Administração de contas ----------

def buscar_conta(admin, email):
    dados = client.get("/admin/contas", params={"busca": email}, headers=admin).json()
    return next((conta for conta in dados["contas"] if conta["email"] == email), None)


def test_so_o_admin_gerencia_contas(admin):
    alvo = buscar_conta(admin, auth.ADMIN_EMAIL)["id"]
    comum, email = criar_usuario_e_logar()
    outro = buscar_conta(admin, email)["id"]
    nova = {"nome": "X", "email": f"{uuid.uuid4().hex}@teste.com", "senha": "senha12345"}

    for headers, esperado in ((None, 401), (comum, 403)):
        assert client.get("/admin/contas", headers=headers).status_code == esperado
        assert client.post("/admin/contas", json=nova, headers=headers).status_code == esperado
        for conta_id in (alvo, outro):
            resposta = client.delete(f"/admin/contas/{conta_id}", headers=headers)
            assert resposta.status_code == esperado
    assert buscar_conta(admin, nova["email"]) is None
    assert buscar_conta(admin, email) is not None


def test_admin_cria_conta_que_consegue_entrar(admin):
    login = {"email": f"{uuid.uuid4().hex}@teste.com", "senha": "senha12345"}
    resposta = client.post("/admin/contas", json={"nome": "Nova", **login}, headers=admin)
    assert resposta.status_code == 201
    assert "senha" not in resposta.text
    assert client.post("/auth/login", json=login).status_code == 200
    assert buscar_conta(admin, login["email"])["admin"] is False
    repetida = client.post("/admin/contas", json={"nome": "Nova", **login}, headers=admin)
    assert repetida.status_code == 400


def test_admin_exclui_conta_com_links_e_cliques(admin):
    comum, email = criar_usuario_e_logar()
    link = client.post("/shorten", json={"url_original": "https://exemplo.com"}, headers=comum)
    codigo = link.json()["codigo_curto"]
    criar_codigo(comum)
    for _ in range(3):
        client.get(f"/{codigo}", follow_redirects=False)
    client.put("/dominios/interesse", json={"dominio": "loja.com"}, headers=comum)
    conta = buscar_conta(admin, email)
    assert (conta["total_links"], conta["total_cliques"]) == (2, 3)

    rota = f"/admin/contas/{conta['id']}"
    assert client.delete(rota, headers=admin).status_code == 204
    assert client.delete(rota, headers=admin).status_code == 404
    assert client.get("/auth/me", headers=comum).status_code == 401
    assert client.get(f"/{codigo}", follow_redirects=False).status_code == 404


def test_conta_do_admin_nao_pode_ser_excluida(admin):
    conta = buscar_conta(admin, auth.ADMIN_EMAIL)
    assert conta["admin"] is True
    assert client.delete(f"/admin/contas/{conta['id']}", headers=admin).status_code == 400
    assert excluir_a_propria_conta(admin).status_code == 400
    assert client.get("/auth/me", headers=admin).status_code == 200


def test_busca_de_contas_nao_trata_simbolos_como_curinga(admin):
    dados = client.get("/admin/contas", params={"busca": "%"}, headers=admin).json()
    assert dados == {"total": 0, "contas": []}


ROTAS_ADMIN = [
    ("GET", "/admin/links", None),
    ("GET", "/admin/resumo", None),
    ("GET", "/admin/historico", None),
    ("PATCH", "/admin/links/{codigo}", {"ativo": False}),
    ("PATCH", "/admin/contas/{id}", {"bloqueada": True}),
    ("PUT", "/admin/contas/{id}/senha", {"nova_senha": "outra-senha-1"}),
    ("DELETE", "/admin/contas/{id}/sessoes", None),
]


@pytest.mark.parametrize("metodo, rota, corpo", ROTAS_ADMIN)
def test_conta_comum_nao_usa_as_permissoes_de_admin(admin, metodo, rota, corpo):
    comum, email = criar_usuario_e_logar()
    codigo = criar_codigo(comum)
    rota = rota.format(codigo=codigo, id=buscar_conta(admin, email)["id"])
    assert client.request(metodo, rota, json=corpo).status_code == 401
    assert client.request(metodo, rota, json=corpo, headers=comum).status_code == 403
    assert client.get("/auth/me", headers=comum).status_code == 200
    assert client.get(f"/{codigo}", follow_redirects=False).status_code == 307


def test_bloquear_e_desbloquear_conta(admin):
    comum, email = criar_usuario_e_logar()
    codigo = criar_codigo(comum)
    rota = f"/admin/contas/{buscar_conta(admin, email)['id']}"
    login = {"email": email, "senha": "senha12345"}

    assert client.patch(rota, json={"bloqueada": True}, headers=admin).status_code == 204
    assert client.get("/auth/me", headers=comum).status_code == 401
    assert client.post("/auth/login", json=login).status_code == 403
    # Sem a senha certa, não conta para ninguém que a conta está bloqueada
    assert client.post("/auth/login", json={**login, "senha": "errada123"}).status_code == 401
    assert client.get(f"/{codigo}", follow_redirects=False).status_code == 307
    assert buscar_conta(admin, email)["bloqueado_em"]

    assert client.patch(rota, json={"bloqueada": False}, headers=admin).status_code == 204
    assert client.post("/auth/login", json=login).status_code == 200
    assert client.get("/auth/me", headers=comum).status_code == 401


def test_redefinir_senha_derruba_as_sessoes(admin):
    comum, email = criar_usuario_e_logar()
    rota = f"/admin/contas/{buscar_conta(admin, email)['id']}/senha"
    assert client.put(rota, json={"nova_senha": "curta"}, headers=admin).status_code == 422
    assert client.put(rota, json={"nova_senha": "outra-senha-1"}, headers=admin).status_code == 204
    assert client.get("/auth/me", headers=comum).status_code == 401
    login = {"email": email, "senha": "senha12345"}
    assert client.post("/auth/login", json=login).status_code == 401
    assert client.post("/auth/login", json={**login, "senha": "outra-senha-1"}).status_code == 200


def test_encerrar_sessoes_mantem_a_senha(admin):
    comum, email = criar_usuario_e_logar()
    outra, _ = criar_usuario_e_logar()
    rota = f"/admin/contas/{buscar_conta(admin, email)['id']}/sessoes"
    assert client.delete(rota, headers=admin).status_code == 204
    assert client.get("/auth/me", headers=comum).status_code == 401
    assert client.get("/auth/me", headers=outra).status_code == 200
    novo = client.post("/auth/login", json={"email": email, "senha": "senha12345"}).json()
    headers = {"Authorization": f"Bearer {novo['access_token']}"}
    assert client.get("/auth/me", headers=headers).status_code == 200


def test_login_feito_antes_da_atualizacao_continua_valendo(admin):
    _, email = criar_usuario_e_logar()
    antigo = auth.criar_access_token({"sub": str(buscar_conta(admin, email)["id"])})
    headers = {"Authorization": f"Bearer {antigo}"}
    assert client.get("/auth/me", headers=headers).status_code == 200


def test_admin_nao_se_tranca_para_fora(admin):
    rota = f"/admin/contas/{buscar_conta(admin, auth.ADMIN_EMAIL)['id']}"
    respostas = [
        client.patch(rota, json={"bloqueada": True}, headers=admin),
        client.put(f"{rota}/senha", json={"nova_senha": "outra-senha-1"}, headers=admin),
        client.delete(f"{rota}/sessoes", headers=admin),
    ]
    assert [r.status_code for r in respostas] == [400, 400, 400]
    assert client.get("/auth/me", headers=admin).status_code == 200


def test_desativar_e_reativar_link(admin):
    comum, email = criar_usuario_e_logar()
    codigo = criar_codigo(comum)
    client.get(f"/{codigo}", follow_redirects=False)
    rota = f"/admin/links/{codigo}"

    def abrir(**kwargs):
        return client.get(f"/{codigo}", follow_redirects=False, **kwargs)

    assert client.patch(rota, json={"ativo": False}, headers=admin).status_code == 204
    assert abrir().status_code == 410
    pagina = abrir(headers={"accept": "text/html"})
    assert pagina.status_code == 410 and "Link desativado" in pagina.text
    # Trocar o destino não serve para reativar o link por conta própria
    client.patch(f"/links/{codigo}", json={"url_original": "https://b.com"}, headers=comum)
    assert abrir().status_code == 410

    lista = client.get("/admin/links", params={"busca": email}, headers=admin).json()
    assert lista["total"] == 1
    link = lista["links"][0]
    assert (link["dono_email"], link["ativo"], link["total_clicks"]) == (email, False, 1)

    assert client.patch(rota, json={"ativo": True}, headers=admin).status_code == 204
    assert abrir().status_code == 307
    inexistente = client.patch("/admin/links/nao-existe", json={"ativo": False}, headers=admin)
    assert inexistente.status_code == 404


def test_resumo_do_admin(admin):
    antes = client.get("/admin/resumo", headers=admin).json()
    comum, email = criar_usuario_e_logar()
    codigo = criar_codigo(comum)
    client.get(f"/{codigo}", follow_redirects=False)
    client.patch(f"/admin/links/{codigo}", json={"ativo": False}, headers=admin)
    rota = f"/admin/contas/{buscar_conta(admin, email)['id']}"
    client.patch(rota, json={"bloqueada": True}, headers=admin)
    depois = client.get("/admin/resumo", headers=admin).json()
    assert {chave: depois[chave] - antes[chave] for chave in antes} == dict.fromkeys(antes, 1)


def test_historico_registra_so_o_que_mudou(admin):
    _, email = criar_usuario_e_logar()
    rota = f"/admin/contas/{buscar_conta(admin, email)['id']}"
    for _ in range(2):  # a segunda vez não muda nada
        client.patch(rota, json={"bloqueada": True}, headers=admin)
    client.put(f"{rota}/senha", json={"nova_senha": "outra-senha-1"}, headers=admin)
    client.delete(rota, headers=admin)
    resposta = client.get("/admin/historico", headers=admin)
    assert [a["descricao"] for a in resposta.json() if email in a["descricao"]] == [
        f"Excluiu a conta {email}",
        f"Redefiniu a senha de {email}",
        f"Bloqueou a conta {email}",
    ]
    assert "outra-senha-1" not in resposta.text


def test_banco_antigo_ganha_as_colunas_novas():
    with engine.begin() as conexao:
        conexao.execute(text("ALTER TABLE links DROP COLUMN desativado_em"))
    preparar_banco()
    assert "desativado_em" in {c["name"] for c in inspect(engine).get_columns("links")}


def test_historico_antigo_e_apagado(admin):
    antiga = f"antiga {uuid.uuid4().hex}"
    with SessionLocal() as db:
        db.add(AcaoAdmin(descricao=antiga, criado_em=datetime.now(comum.FUSO) - timedelta(days=91)))
        db.commit()
    _, email = criar_usuario_e_logar()
    rota = f"/admin/contas/{buscar_conta(admin, email)['id']}/sessoes"
    client.delete(rota, headers=admin)
    historico = client.get("/admin/historico", headers=admin).json()
    assert antiga not in [acao["descricao"] for acao in historico]


def test_login_bloqueia_depois_de_cinco_senhas_erradas():
    _, email = criar_usuario_e_logar()
    for _ in range(comum.SENHAS_ERRADAS):
        assert entrar(email, "errada123").status_code == 401
    assert entrar(email, "senha12345").status_code == 429
    # O dono, de outro lugar, continua entrando
    assert entrar(email, "senha12345", ip="10.0.0.2").status_code == 200


def test_acertar_a_senha_nao_gasta_tentativa():
    _, email = criar_usuario_e_logar()
    for _ in range(comum.SENHAS_ERRADAS * 2):
        assert entrar(email, "senha12345").status_code == 200


def test_limite_de_senha_resiste_a_pedidos_simultaneos():
    _, email = criar_usuario_e_logar()
    status = em_paralelo(lambda: entrar(email, "errada123").status_code, 12)
    assert sorted(set(status)) == [401, 429]
    assert status.count(401) == comum.SENHAS_ERRADAS


def test_login_bloqueia_quem_tenta_muitas_contas():
    for i in range(comum.SENHAS_ERRADAS_POR_IP):
        assert entrar(f"ninguem{i}@teste.com", "errada123").status_code == 401
    assert entrar("mais-um@teste.com", "errada123").status_code == 429


def test_limites_de_cadastro_links_e_cliques(monkeypatch):
    headers, _ = criar_usuario_e_logar()
    codigo = criar_codigo(headers)

    monkeypatch.setattr(contas, "CADASTROS_POR_DIA", 1)
    dados = {"nome": "x", "email": f"{uuid.uuid4().hex}@teste.com", "senha": "senha12345"}
    assert client.post("/auth/registrar", json=dados).status_code == 429

    monkeypatch.setattr(links, "LINKS_POR_DIA", 1)
    novo = client.post("/shorten", json={"url_original": "https://github.com"}, headers=headers)
    assert novo.status_code == 429

    monkeypatch.setattr(publico, "MAX_CLIQUES_POR_DIA", 2)
    for _ in range(3):
        assert client.get(f"/{codigo}", follow_redirects=False).status_code == 307
    assert client.get(f"/stats/{codigo}", headers=headers).json()["total_clicks"] == 2


@pytest.mark.parametrize(
    "dados",
    [
        {"nome": "a" * 101},
        {"senha": "a" * 73},
        {"senha": "com\0nulo12"},
    ],
)
def test_cadastro_recusa_dados_invalidos(dados):
    corpo = {"nome": "x", "email": f"{uuid.uuid4().hex}@teste.com", "senha": "senha12345", **dados}
    assert client.post("/auth/registrar", json=corpo).status_code == 422


def test_dados_que_o_banco_recusa_nao_viram_erro_500(admin):
    assert client.get("/%00").status_code == 400
    assert client.delete("/admin/contas/99999999999999", headers=admin).status_code == 400


def test_link_curto_com_ponto_no_fim_tambem_e_recusado():
    headers, _ = criar_usuario_e_logar()
    destino = {"url_original": "https://lklab.vercel.app./a"}
    assert client.post("/shorten", json=destino, headers=headers).status_code == 400


def test_login_com_apelido_admin(monkeypatch):
    _, email = criar_usuario_e_logar()
    monkeypatch.setattr(contas, "ADMIN_EMAIL", email)
    assert entrar(" Admin ", "senha12345").status_code == 200
    assert entrar("admin", "errada123").status_code == 401
    assert entrar("fulano", "senha12345").status_code == 422
    monkeypatch.setattr(contas, "ADMIN_EMAIL", "")
    assert entrar("admin", "senha12345").status_code == 401
