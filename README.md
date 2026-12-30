# Encurtador API

**No ar:** https://encurtador-api.vercel.app

Backend do **LinkLab** — API de encurtamento de URLs com contagem de cliques,
construída com FastAPI e Postgres.

## O que este projeto faz

- Encurta uma URL longa em um código curto (`/shorten`)
- Redireciona quem acessa o código curto para a URL original, registrando o clique (`/{codigo}`)
- Lista os links do usuário logado (`/links`)
- Mostra estatísticas de cliques de um link (`/stats/{codigo}`, só para o dono)
- Autenticação de usuários com JWT (`/auth/registrar`, `/auth/login`, `/auth/me`)

Cada link pertence a um usuário. A exceção é o link de teste, criado sem conta e com limite
por IP, que passa para a conta quando o visitante se cadastra.

## Stack

- **FastAPI** — framework web
- **SQLAlchemy** — ORM
- **Postgres** — banco de dados
- **psycopg (v3)** — driver de conexão com o Postgres
- **Passlib (bcrypt)** — hash de senha
- **PyJWT** — geração e validação de JWT

## Rodando localmente

### Pré-requisitos

- **Python 3.13** (versão travada do projeto — veja `.python-version`).
  Versões mais novas (3.14+) ainda não têm suporte oficial de algumas
  dependências (`pydantic-core`/PyO3), então evite usá-las aqui.
- Docker (para subir o Postgres) ou um Postgres já rodando na sua máquina

No Ubuntu/WSL, se você tiver uma versão diferente instalada, adicione o
Python 3.13 sem remover a que já existe:

```bash
sudo add-apt-repository ppa:deadsnakes/ppa -y
sudo apt update
sudo apt install python3.13 python3.13-venv -y
```

### 1. Clonar e criar o ambiente virtual

```bash
python3.13 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
```

### 2. Subir o banco de dados

```bash
docker compose up -d
```

Isso sobe um Postgres em `localhost:5432` com usuário `admin`, senha `admin123`
e banco `encurtador` (valores definidos em `docker-compose.yml`).

### 3. Configurar variáveis de ambiente

```bash
cp .env.example .env
```

Os valores padrão do `.env.example` já são compatíveis com o `docker-compose.yml`.
Ajuste `JWT_SECRET_KEY` se quiser (para desenvolvimento local, o padrão já funciona).

Repare que a `DATABASE_URL` usa o prefixo `postgresql+psycopg://` — isso indica
ao SQLAlchemy para usar o driver psycopg v3.

### 4. Rodar a API

```bash
uvicorn app.main:app --reload
```

A API sobe em `http://localhost:8000`. A documentação interativa (Swagger) fica
em `http://localhost:8000/docs`.

### 5. Rodar os testes

Com o Postgres do passo 2 rodando:

```bash
pytest
```

## Publicando na Vercel (grátis)

1. Em [vercel.com/new](https://vercel.com/new), importe este repositório. A Vercel
   detecta o FastAPI em `app/main.py` sozinha.
2. No projeto, em **Storage**, crie um banco **Neon Postgres** (plano Free) e
   conecte ao projeto. Isso preenche a variável `DATABASE_URL`.
3. (Opcional) Em **Settings → Environment Variables**, crie `JWT_SECRET_KEY`
   (`openssl rand -hex 32`). Sem ela, a API gera uma chave e a guarda no banco.
4. Faça um **Redeploy** e abra a URL do projeto: deve aparecer a documentação da API.

As tabelas são criadas automaticamente na primeira execução. Se o frontend usar um
domínio próprio, inclua-o em `CORS_ORIGINS`.

## Estrutura do projeto

```
app/
  main.py       # instancia o FastAPI, CORS e inclui as rotas
  database.py   # conexão com o Postgres (SQLAlchemy)
  models.py     # modelos de tabela: User, Link, Click, TesteVisitante, Tentativa, InteresseDominio, AcaoAdmin, Aparelho, Visita, Configuracao
  schemas.py    # schemas Pydantic (validação de entrada/saída)
  rotas/        # rotas separadas por assunto (contas, links, painel, visitas...)
  auth.py       # hash de senha, criação/validação de JWT
tests/
  test_api.py   # testes automatizados (pytest)
```

## Endpoints principais

| Método | Rota               | Autenticação | Descrição                          |
|--------|--------------------|--------------|--------------------------------------|
| POST   | `/auth/registrar`  | não          | Cria uma conta                      |
| POST   | `/auth/login`      | não          | Retorna um token JWT                |
| GET    | `/auth/me`         | sim          | Dados do usuário logado             |
| POST   | `/shorten`         | sim          | Encurta uma URL (o link fica na sua conta) |
| POST   | `/shorten/teste`   | não          | Link de teste sem conta (limite por IP) |
| POST   | `/links/resgatar`  | sim          | Leva o link de teste para a conta   |
| GET    | `/links`           | sim          | Lista os links do usuário logado    |
| PATCH  | `/links/{codigo}`  | sim          | Troca o destino de um link          |
| GET    | `/dashboard/resumo` | sim         | Totais, últimos 7 dias, dispositivos e top links |
| GET    | `/estatisticas/evolucao` | sim    | Cliques por `dia`, `semana` ou `mes` |
| GET, PUT, DELETE | `/dominios/interesse` | sim | Lista de espera do domínio personalizado |
| PUT    | `/auth/senha`      | sim          | Altera a senha                      |
| DELETE | `/auth/me`         | sim          | Exclui a conta e todos os dados     |
| POST   | `/visitas`         | não          | Registra a visita de um aparelho ao site |
| DELETE | `/visitas/{id}`    | não          | Apaga o histórico de um aparelho    |
| GET    | `/visitas`         | sim (`ADMIN_EMAIL`) | Lista os aparelhos que visitaram o site |
| GET, POST | `/admin/contas` | sim (`ADMIN_EMAIL`) | Lista e cria contas |
| PATCH, DELETE | `/admin/contas/{id}` | sim (`ADMIN_EMAIL`) | Bloqueia, desbloqueia ou exclui uma conta |
| PUT    | `/admin/contas/{id}/senha` | sim (`ADMIN_EMAIL`) | Redefine a senha e encerra as sessões |
| DELETE | `/admin/contas/{id}/sessoes` | sim (`ADMIN_EMAIL`) | Encerra as sessões de uma conta |
| GET, PATCH | `/admin/links` | sim (`ADMIN_EMAIL`) | Lista os links de todos; `PATCH /admin/links/{codigo}` desativa ou reativa |
| GET    | `/admin/resumo`, `/admin/historico` | sim (`ADMIN_EMAIL`) | Números do site e ações do administrador |
| GET    | `/stats/{codigo}`  | sim          | Estatísticas de um link seu         |
| GET    | `/{codigo}`        | não          | Redireciona e conta o clique        |

## Limites contra abuso

Senha errada: 5 vezes em 15 minutos por conta (30 somando todas), por IP. Cadastros: 20 por IP
por dia. Links: 200 por conta por dia. Cliques contados: 10.000 por link por dia.

Rotas protegidas exigem o header `Authorization: Bearer <token>`, obtido em
`/auth/login`.
