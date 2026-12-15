"""Sofia — FastAPI application

Monta o webhook do WhatsApp, a API interna e o painel web da Thainá.
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.config import settings
from app.logging_config import configurar_logging
from app.routers import (
    api,
    auth,
    health,
    links,
    notificacoes,
    pagamentos,
    painel,
    painel_config_sofia2,
    painel_sofia2,
    privacidade,
    tasks,
    webhook,
)

configurar_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup e shutdown da aplicação"""
    logger.info(f"Sofia iniciando em {settings.environment} environment")
    # Carrega os valores de negócio e os prompts da Sofia-2 editados no painel
    # pro cache em memória.
    # Falha aqui (ex.: tabela ainda não migrada) não derruba o app: usa os padrões.
    try:
        from app.database import async_session
        from app.services import config_negocio, config_prompt
        from app.sofia2 import edicao

        async with async_session() as db:
            await config_negocio.carregar_do_banco(db)
            await config_prompt.avisar_textos_orfaos(db)
            await edicao.carregar_do_banco(db)
    except Exception:
        logger.exception("Não carreguei a config (valores/prompts); seguindo com os padrões")
    # Migra o login do PAINEL_USER/PAINEL_PASSWORD do .env pra tabela usuario,
    # uma vez só (usuarios.migrar_usuario_do_env não faz nada se já existir
    # algum usuário) — sem isso, quem só tinha o login antigo fica trancado
    # fora do painel no dia em que essa tabela nasceu.
    try:
        from app.database import async_session
        from app.services import usuarios

        async with async_session() as db:
            await usuarios.migrar_usuario_do_env(db)
    except Exception:
        logger.exception("Não migrei o usuário do .env; login pode não funcionar")
    # Conta da OpenAI sem crédito/chave inválida: a equipe recebe um alerta no
    # WhatsApp (no máximo 1 por hora) em vez de o erro morar só no log.
    from app.services import escalation, llm_client

    llm_client.ao_bloquear_conta = escalation.avisar_conta_bloqueada
    llm_client.ao_recuperar_conta = escalation.avisar_conta_recuperada
    from app.sofia2 import relogio_interno

    relogio = relogio_interno.iniciar()
    yield
    relogio.cancel()
    logger.info("Sofia encerrada")


# Em produção, não expõe a documentação interativa da API (/docs, /redoc).
_producao = settings.environment == "production"

# Criar aplicação
app = FastAPI(
    title="Sofia",
    description="Bot de WhatsApp para Allos - Clínica-escola de Psicologia",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None if _producao else "/docs",
    redoc_url=None if _producao else "/redoc",
    openapi_url=None if _producao else "/openapi.json",
)

# CORS: o painel é same-origin (server-rendered) e o webhook é server-to-server
# (Meta), então não há cliente browser cross-origin. Mantemos fechado para evitar
# requisições credenciadas de outras origens. `*` + credentials seria inseguro.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Sessão do painel (cookie assinado). https_only só em produção (dev é http).
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    https_only=_producao,
    same_site="lax",
)

# Arquivos estáticos do painel (css)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
    name="static",
)

# Rotas
app.include_router(health.router)
app.include_router(webhook.router)
app.include_router(auth.router)
app.include_router(api.router)
app.include_router(painel.router)
app.include_router(notificacoes.router)
app.include_router(pagamentos.router)
app.include_router(pagamentos.publico)
app.include_router(painel_sofia2.router)
app.include_router(painel_config_sofia2.router)
app.include_router(
    links.router
)  # /l/{slug} e /api/links/{slug} — públicas (quem abre é o paciente)
app.include_router(tasks.router)
app.include_router(privacidade.router)  # /privacidade — pública (link no aviso de IA)


_STATIC = Path(__file__).resolve().parent / "static"


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    """Service worker servido da RAIZ (não de /static).

    Um SW só controla páginas dentro do seu próprio caminho: servido de
    `/static/sw.js`, o escopo seria `/static/` e o `/painel/` ficaria de fora —
    o navegador não ofereceria "instalar app". Sem auth de propósito: o SW é
    público e não expõe dado nenhum.
    """
    return FileResponse(
        _STATIC / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest():
    return FileResponse(_STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse(_STATIC / "icons" / "favicon.ico")


@app.get("/")
async def root():
    """Raiz: leva ao painel da Thainá."""
    return RedirectResponse("/painel/")


@app.exception_handler(Exception)
async def erro_nao_tratado(request: Request, exc: Exception):
    """Loga qualquer erro não tratado com stack trace e responde 500 genérico."""
    logger.exception(f"Erro não tratado em {request.method} {request.url.path}")
    return JSONResponse({"error": "internal_server_error"}, status_code=500)
