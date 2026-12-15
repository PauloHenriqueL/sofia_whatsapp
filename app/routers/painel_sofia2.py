"""Telas da Sofia-2 no painel (guia do Alan, Fase 7; núcleo e terapia, Painel): o funil por
etapa de cada fluxo, as pendências da equipe com o nível em que estão, o estado da conversa
no card "Dados coletados", o registro de todo acesso às conversas, a devolução registrada
pela coordenadora e o gerador manual da mensalidade, que chama o Hamilton (A21).

Nada de CPF nem de texto clínico sai daqui: o card mostra só os campos de `_CAMPOS`, e o CPF
digitado no gerador vai só ao Hamilton (não volta para a tela).
"""

import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import String, cast, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_db, requer_login_pagina, verificar_origem
from app.models import Conversa
from app.routers.painel import templates
from app.services import painel
from app.services.hamilton_client import HamiltonError, get_hamilton_client
from app.sofia2 import cobranca_hamilton, mensalidades, turno
from app.sofia2.confirmacao import ORDEM as NIVEIS
from app.sofia2.modelos import AcessoConversa, EstadoConversa, EventoFunil
from app.sofia2.modo_equipe import TIPOS
from app.sofia2.pagamento_dados import CLINICAS, FORMAS

router = APIRouter(
    prefix="/painel/sofia2",
    tags=["painel"],
    dependencies=[Depends(requer_login_pagina), Depends(verificar_origem)],
)

ROTULO_DEVOLUCAO = {
    "terapeuta": "O terapeuta",
    "valor": "O valor",
    "horario": "O horário",
    "ja_estava_melhor": "Já estava melhor",
    "outro": "Outro motivo",
    "nao_disse": "Não disse",
}
# O que o card mostra do estado; o resto (descoberta, notas, objeções) é clínico ou de controle.
_CAMPOS = (
    ("clinica", "Clínica"),
    ("faixa", "Faixa"),
    ("valor", "Mensalidade"),
    ("forma_pagamento", "Forma de pagar"),
    ("pagamento", "Pagamento"),
    ("dados_confirmados", "Dados confirmados"),
    ("quem_chama", "Quem o terapeuta chama"),
    ("parceiro", "Parceiro"),
    ("sessao_confirmada", "Primeira sessão confirmada"),
    ("confirmada_por", "Confirmada por"),
    ("nova_data", "Nova data da primeira sessão"),
    ("venda_encerrada_por", "Venda encerrada por"),
    ("motivo_saida_categoria", "Motivo da saída"),
    ("paciente_hamilton_id", "Paciente no Hamilton"),
)
_ROTULO_VALOR = {
    **{v: k for k, v in {**FORMAS, **CLINICAS}.items()},
    **ROTULO_DEVOLUCAO,
    "devolucao": "devolução",
    True: "sim",
    False: "não",
}
# "clinica_escola:200" -> ("clinica_escola", 200); a faixa cheia é "cheia".
_OPCOES_MENSALIDADE = {
    f"{clinica}:{faixa or 'cheia'}": (clinica, faixa)
    for clinica, faixa in cobranca_hamilton.VALORES
}


def _etapas_declaradas() -> dict[str, list[str]]:
    return {
        "terapia": list(turno.DA_TERAPIA),
        **{fluxo: list(modulo.ETAPAS) for fluxo, modulo in turno.OUTROS_FLUXOS.items()},
    }


async def _estado(db: AsyncSession, conversa_id: int) -> EstadoConversa | None:
    return (
        await db.execute(
            select(EstadoConversa).where(EstadoConversa.conversa_id == conversa_id)
        )
    ).scalar_one_or_none()


def _nivel(pendencia: dict) -> str:
    return max(
        pendencia["com"], key=lambda c: NIVEIS.index(c[0]) if c[0] in NIVEIS else -1
    )[0]


def _rotulo_pendencia(item: dict) -> str:
    return TIPOS.get(item.get("tipo"), (None, item.get("tipo")))[1]


# --------------------------------------------------------------------------- #
# Usados pela página da conversa (`painel.pagina_conversa`)


async def registrar_acesso(
    db: AsyncSession, conversa_id: int, usuario: str, sem_repetir: timedelta | None = None
) -> None:
    """Grava o acesso; com `sem_repetir`, só se o mesmo usuário não abriu a mesma conversa
    nesse intervalo (a atualização das mensagens a cada 5 s não enche a tabela)."""
    if sem_repetir:
        recente = await db.scalar(
            select(AcessoConversa.id)
            .where(
                AcessoConversa.conversa_id == conversa_id,
                AcessoConversa.usuario == usuario,
                AcessoConversa.em >= datetime.now(timezone.utc) - sem_repetir,
            )
            .limit(1)
        )
        if recente:
            return
    db.add(AcessoConversa(conversa_id=conversa_id, usuario=usuario))
    await db.commit()


async def estado_na_tela(db: AsyncSession, conversa_id: int) -> dict | None:
    """O estado da conversa Sofia-2 para o card "Dados coletados"; None sem estado."""
    estado = await _estado(db, conversa_id)
    if estado is None:
        return None
    campos = estado.campos_fluxo
    linhas = [
        (rotulo, _ROTULO_VALOR.get(campos[chave], campos[chave]))
        for chave, rotulo in _CAMPOS
        if campos.get(chave) not in (None, "") and chave not in estado.campos_apagados
    ]
    if (campos.get("fila") or {}).get("faixa"):
        linhas.append(("Na fila", f"faixa {campos['fila']['faixa']}"))
    marcacao = campos.get("marcacao") or {}
    if marcacao.get("dat_primeira_sessao"):
        linhas.append(
            (
                "Primeira sessão marcada",
                f"{datetime.fromisoformat(marcacao['dat_primeira_sessao']):%d/%m/%Y} "
                f"{str(marcacao.get('hora_inicio') or '')[:5]}".strip(),
            )
        )
    return {
        "estado": estado,
        "campos": linhas,
        "pendencias": [
            {**p, "rotulo": _rotulo_pendencia(p)} for p in estado.pendencias
        ],
        "categorias": ROTULO_DEVOLUCAO,
    }


# --------------------------------------------------------------------------- #
# Funil por etapa


@router.get("/funil")
async def pagina_funil(
    request: Request,
    dias: int = 30,
    fluxo: str = "",
    etapa: str = "",
    db: AsyncSession = Depends(get_db),
):
    """Por etapa: quantas conversas estão nela agora e quantas passaram por ela em `dias`
    (algum evento do funil gravado na etapa). `fluxo`/`etapa` listam as que estão nela."""
    desde = datetime.now(timezone.utc) - timedelta(days=dias)
    agora = {
        (f, e): n
        for f, e, n in await db.execute(
            select(EstadoConversa.fluxo, EstadoConversa.etapa, func.count())
            .where(EstadoConversa.modo != "equipe")
            .group_by(EstadoConversa.fluxo, EstadoConversa.etapa)
        )
    }
    passaram = {
        (f, e): n
        for f, e, n in await db.execute(
            select(
                EventoFunil.fluxo,
                EventoFunil.etapa,
                func.count(distinct(EventoFunil.conversa_id)),
            )
            .where(EventoFunil.em >= desde)
            .group_by(EventoFunil.fluxo, EventoFunil.etapa)
        )
    }
    declaradas = _etapas_declaradas()
    vistas = {*agora, *passaram}
    fluxos = {}
    for nome in [
        *declaradas,
        *sorted({f for f, _ in vistas if f and f not in declaradas}),
    ]:
        etapas = declaradas.get(nome, [])
        extras = sorted({e or "" for f, e in vistas if f == nome and e not in etapas})
        fluxos[nome] = [
            (e, agora.get((nome, e or None), 0), passaram.get((nome, e or None), 0))
            for e in [*etapas, *extras]
        ]
    conversas = []
    if fluxo:
        conversas = (
            await db.execute(
                select(EstadoConversa, Conversa)
                .join(Conversa, Conversa.id == EstadoConversa.conversa_id)
                .where(
                    EstadoConversa.fluxo == fluxo,
                    EstadoConversa.etapa == (etapa or None),
                    EstadoConversa.modo != "equipe",
                )
                .order_by(EstadoConversa.ultima_mensagem_em.desc())
                .limit(200)
            )
        ).all()
    return templates.TemplateResponse(
        "painel_sofia2_funil.html",
        {
            "request": request,
            "aba_ativa": "sofia2",
            "sub": "funil",
            "dias": dias,
            "fluxos": fluxos,
            "identificacao": (
                agora.get((None, None), 0),
                passaram.get((None, None), 0),
            ),
            "fluxo": fluxo,
            "etapa": etapa,
            "conversas": conversas,
        },
    )


# --------------------------------------------------------------------------- #
# Pendências da equipe


@router.get("/pendencias")
async def pagina_pendencias(request: Request, db: AsyncSession = Depends(get_db)):
    """Cada pendência aberta uma vez, com quem a tem (terapeuta, supervisor, coordenação) e o
    nível mais alto a que chegou. A mesma pendência fica no estado de cada destinatário."""
    estados = (
        await db.execute(
            select(EstadoConversa).where(
                cast(EstadoConversa.pendencias, String) != "[]"
            )
        )
    ).scalars()
    abertas: dict = {}
    for estado in estados:
        for p in estado.pendencias:
            item = abertas.setdefault(
                p["id"], {**p, "rotulo": _rotulo_pendencia(p), "com": []}
            )
            item["com"].append((p.get("quem"), estado.conversa_id))
    for item in abertas.values():
        item["nivel"] = _nivel(item)
    lista = sorted(
        abertas.values(),
        key=lambda i: (
            -(NIVEIS.index(i["nivel"]) if i["nivel"] in NIVEIS else -1),
            i["id"],
        ),
    )
    return templates.TemplateResponse(
        "painel_sofia2_pendencias.html",
        {
            "request": request,
            "aba_ativa": "sofia2",
            "sub": "pendencias",
            "pendencias": lista,
        },
    )


# --------------------------------------------------------------------------- #
# Registro de acesso


@router.get("/acessos")
async def pagina_acessos(
    request: Request,
    conversa_id: int | None = None,
    usuario: str = "",
    db: AsyncSession = Depends(get_db),
):
    consulta = (
        select(AcessoConversa, Conversa)
        .outerjoin(Conversa, Conversa.id == AcessoConversa.conversa_id)
        .order_by(AcessoConversa.em.desc())
        .limit(300)
    )
    if conversa_id:
        consulta = consulta.where(AcessoConversa.conversa_id == conversa_id)
    if usuario:
        consulta = consulta.where(AcessoConversa.usuario == usuario)
    return templates.TemplateResponse(
        "painel_sofia2_acessos.html",
        {
            "request": request,
            "aba_ativa": "sofia2",
            "sub": "acessos",
            "acessos": (await db.execute(consulta)).all(),
            "conversa_id": conversa_id,
            "usuario": usuario,
        },
    )


# --------------------------------------------------------------------------- #
# Devolução (passo 4 do protocolo)


@router.post("/conversas/{conversa_id}/devolucao")
async def registrar_devolucao(
    conversa_id: int,
    categoria: Literal[mensalidades.CATEGORIAS_DEVOLUCAO] = Form(...),
    db: AsyncSession = Depends(get_db),
):
    estado = await _estado(db, conversa_id)
    if estado is None:
        raise HTTPException(status_code=404, detail="Conversa sem estado da Sofia-2")
    await mensalidades.registrar_devolucao(db, estado, categoria)
    await db.commit()
    return RedirectResponse(f"/painel/conversas/{conversa_id}/", status_code=303)


# --------------------------------------------------------------------------- #
# Gerador manual da mensalidade (Hamilton/Asaas, no lugar do Stripe)


async def _pagina_mensalidade(request, db, form: dict, **extras):
    return templates.TemplateResponse(
        "painel_sofia2_mensalidade.html",
        {
            "request": request,
            "aba_ativa": "sofia2",
            "sub": "mensalidade",
            "pacientes": await painel.opcoes_de_pacientes(db),
            "opcoes": {
                chave: f"{_ROTULO_VALOR[clinica]}"
                f"{f' · faixa {faixa}' if faixa else ''} · R$ {cobranca_hamilton.VALORES[clinica, faixa]}/mês"
                for chave, (clinica, faixa) in _OPCOES_MENSALIDADE.items()
            },
            "formas": FORMAS,
            "form": form,
            "erro": None,
            "entrega": None,
            **extras,
        },
        status_code=400 if extras.get("erro") else 200,
    )


@router.get("/mensalidade")
async def pagina_mensalidade(
    request: Request, conversa_id: int | None = None, db: AsyncSession = Depends(get_db)
):
    return await _pagina_mensalidade(request, db, {"conversa_id": conversa_id})


@router.post("/mensalidade")
async def gerar_mensalidade(
    request: Request,
    conversa_id: int = Form(...),
    opcao: str = Form(...),
    forma: Literal[tuple(FORMAS.values())] = Form(...),
    nome: str = Form(...),
    cpf: str = Form(...),
    cep: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    """Abre (ou devolve a aberta igual) a mensalidade no Hamilton e mostra o link ou o Pix."""
    form = {
        "conversa_id": conversa_id,
        "opcao": opcao,
        "forma": forma,
        "nome": nome,
        "cep": cep,
    }
    conversa = await painel.obter_conversa(db, conversa_id)
    if conversa is None or opcao not in _OPCOES_MENSALIDADE:
        return await _pagina_mensalidade(
            request, db, form, erro="Escolha a conversa e o valor."
        )
    clinica, faixa = _OPCOES_MENSALIDADE[opcao]
    pagador = {
        "nome": nome.strip(),
        "cpf": re.sub(r"\D", "", cpf),
        "cep": re.sub(r"\D", "", cep),
    }
    try:
        entrega = await cobranca_hamilton.criar_mensalidade(
            get_hamilton_client(),
            str(conversa_id),
            pagador,
            forma,
            clinica,
            faixa,
            paciente=conversa.paciente_hamilton_id,
        )
    except cobranca_hamilton.DadosRecusados as erro:
        return await _pagina_mensalidade(
            request, db, form, erro=f"O Hamilton recusou: {', '.join(erro.campos)}."
        )
    except HamiltonError:
        return await _pagina_mensalidade(
            request, db, form, erro="Não consegui falar com o Hamilton. Tente de novo."
        )
    return await _pagina_mensalidade(request, db, form, entrega=entrega)
