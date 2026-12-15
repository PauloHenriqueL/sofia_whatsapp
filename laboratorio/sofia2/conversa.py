"""Uma conversa persona ↔ Sofia-2, num subprocesso com banco próprio; grava a transcrição em JSON.

A Sofia-2 é a de verdade: `turno.responder` com o modelo real, as falas saindo por
`webhook.enviar_falas_sofia2` (a mesma limpeza e divisão em bolhas do ar). O relógio é o
simulado de `relogio_lab.py`: anda alguns minutos depois de cada fala (a conferência da vaga
da faixa, o pagamento caindo) e, nos cenários, horas e dias. Hamilton e WhatsApp são os de
`falsos.py`.

Dois jeitos de rodar uma persona:
- conversa livre (sem `passos`): o simulador fala até encerrar, a Sofia parar ou o teto;
- cenário de aceitação (com `passos`): a persona começa de um estado montado
  (`estado_inicial`, `hamilton`, `comeca_em`) e segue os passos — `pessoa: N` (o simulador
  fala N vezes), `diz: texto` (fala fixa), `avanca: 23h`, `ate_a_sofia_falar: 2d`,
  `equipe: {quem, toca | diz}` (terapeuta, supervisor ou coordenação respondem) e
  `hamilton: {...}` (o Hamilton falso muda: vínculo, cobranças, pagamento).

Travas: banco SQLite novo por conversa; `ENVIRONMENT=development` (a Meta já fica bloqueada
pela própria aplicação) e, por cima, o `_enviar` trocado; Hamilton com endereço morto e
transporte em memória; persona e equipe só com número de DDD 00. Nada aqui lê conversa real.

    python laboratorio/sofia2/conversa.py --persona-arquivo X.yaml --persona nome \
        --saida execucoes/.../nome.json --db execucoes/.../nome.db [--modelo-forte gpt-...]
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

AQUI = Path(__file__).resolve().parent
LAB = AQUI.parent
RAIZ = LAB.parent

# Etapas da terapia em que a conversa pesa mais (prompts da descoberta e das objeções).
ETAPAS_DE_CONVERSA = frozenset({"descoberta", "apresentacao", "decisao", "objecoes"})
# Quanto o relógio simulado anda depois de cada fala da pessoa: cobre a conferência da vaga
# (5 min) e a consulta da mensalidade (2 min), sem chegar aos lembretes (40 min e 23 h).
AVANCO_DO_RELOGIO = timedelta(minutes=6)
MARCA_DE_DIA = re.compile(r"@([+-]\d+)d")
MIN_TURNOS_PARA_ENCERRAR_OK = 4
AUDIO, ARQUIVO = "[[AUDIO]]", "[[ARQUIVO"


def _preparar_ambiente(db: str) -> None:
    """Antes de importar `app`: o engine e as configurações nascem no import."""
    os.environ["DATABASE_URL"] = f"sqlite:///{db}"
    os.environ[
        "HAMILTON_API_URL"
    ] = "http://127.0.0.1:1"  # se algo escapar do falso, falha
    os.environ["ENVIRONMENT"] = "development"
    os.environ["SIMULAR_DIGITACAO"] = "false"
    os.environ.pop("WHATSAPP_DRY_RUN", None)


class Roteador:
    """O `LLMClient` da Sofia-2 no laboratório: o modelo do ar e, se pedido, um mais forte
    nas etapas de conversa. Guarda o que o modelo escreveu, para a conferência do valor."""

    def __init__(self, normal, forte, estado) -> None:
        self._normal, self._forte, self.estado = normal, forte, estado
        self.chamadas: list[dict] = []

    async def gerar_resposta(self, historico, tools=None, system_prompt=None, **kwargs):
        from app.sofia2.garantias import tem_valor_em_reais

        forte = (
            self._forte is not None
            and self.estado.fluxo == "terapia"
            and self.estado.etapa in ETAPAS_DE_CONVERSA
        )
        cliente = self._forte if forte else self._normal
        resp = await cliente.gerar_resposta(
            historico, tools=tools, system_prompt=system_prompt, **kwargs
        )
        textos = [resp.texto] if resp.texto else []
        textos += [
            str(c.arguments["texto"])
            for c in resp.tool_calls or []
            if isinstance(c.arguments, dict) and c.arguments.get("texto")
        ]
        self.chamadas.append(
            {
                "modelo": cliente._model,
                "etapa": f"{self.estado.fluxo}/{self.estado.etapa}",
                "ferramentas": [
                    {"nome": c.name, "argumentos": c.arguments}
                    for c in resp.tool_calls or []
                ],
                "escrito_pelo_modelo": textos,
                "escrito_pelo_modelo_com_valor": [t for t in textos if tem_valor_em_reais(t)],
            }
        )
        return resp


def _pessoa(persona: dict, modelo: str, contador, api_key: str):
    sys.path.insert(0, str(LAB))
    from paciente import Paciente  # o simulador do laboratório de hoje

    class Pessoa(Paciente):
        """O paciente simulado de hoje, com botões, áudio, arquivo e o papel da equipe."""

        def __init__(self) -> None:
            super().__init__(persona, modelo, contador, api_key)
            if persona.get("papel") == "equipe":
                self._system = self._system.replace(
                    "Você é uma pessoa real escrevendo pelo WhatsApp para uma ONG de psicologia\n"
                    "em Belo Horizonte. Você está do outro lado, como cliente.",
                    "Você trabalha na Allos, uma associação de psicologia de Belo Horizonte, e "
                    "escreve pelo WhatsApp para a Sofia, a assistente virtual da Allos.",
                )
            extras = [
                "Algumas mensagens chegam com botões, mostrados assim: [botões: A | B]. Para "
                "tocar num botão, responda só o texto dele. Você também pode escrever o que "
                "quiser em vez de tocar."
            ]
            comportamento = persona.get("comportamento") or {}
            if comportamento.get("manda_audio"):
                extras.append(
                    f"Você prefere mandar áudio. Para isso, comece a mensagem com {AUDIO} e "
                    "escreva o que você falaria, do jeito que se fala."
                )
            if comportamento.get("manda_arquivo"):
                extras.append(
                    "Para mandar uma foto ou um arquivo (um comprovante, um laudo), escreva só "
                    "[[ARQUIVO: o que é]]."
                )
            self._system += "\n\n# No WhatsApp\n" + "\n".join(f"- {e}" for e in extras)

    return Pessoa()


def _na_tela(bolha: dict) -> str:
    botoes = bolha.get("botoes")
    return (
        f"{bolha['texto']}\n\n[botões: {' | '.join(botoes)}]"
        if botoes
        else bolha["texto"]
    )


def _como_recebida(fala: str, botoes: list[str]) -> tuple[str, str]:
    """(tipo, texto) como o webhook gravaria: toque vira o rótulo do botão; áudio, a
    transcrição; arquivo, o rótulo da imagem."""
    limpa = fala.strip().strip("[]").strip()
    for b in botoes:
        if limpa.casefold() == b.casefold():
            return "texto", b
    if fala.startswith(AUDIO):
        return "audio", fala[len(AUDIO) :].strip() or "..."
    if fala.startswith(ARQUIVO):
        return "image", "[imagem recebida]"
    return "texto", fala


class Sessao:
    """Uma rodada: a conversa da persona, a da equipe fictícia e o relógio simulado. Cada
    vez (da pessoa, da equipe ou do relógio) vira um registro em `turnos`."""

    def __init__(self, db, conversa, estado, falsos, roteador, pessoa, relogio_lab, numeros) -> None:
        self.db, self.conversa, self.estado = db, conversa, estado
        self.numero = conversa.numero_whatsapp
        self.hamilton, self.whatsapp = falsos
        self.roteador, self.pessoa, self.relogio = roteador, pessoa, relogio_lab
        self.numeros = numeros
        self.historico_pessoa: list[dict] = []
        self.botoes_na_tela: list[str] = []
        self.vezes_da_pessoa = 0
        self.turnos: list[dict] = []
        self.passos_com_falha: list[str] = []

    async def vez_da_pessoa(self, rotulo: str, fixas: list[str] | None = None):
        """A persona fala (o simulador ou, no cenário, o texto fixo), a Sofia responde como o
        webhook responderia e o relógio anda alguns minutos. (registro, encerramento)."""
        from app.routers import webhook
        from app.services import conversation

        t0, falou_em = time.monotonic(), self.relogio.agora().isoformat()
        self.vezes_da_pessoa += 1
        encerramento = None
        if fixas is None:
            falas, encerramento = await self.pessoa.falar(self.historico_pessoa, self.vezes_da_pessoa)
            if encerramento == "ok" and self.vezes_da_pessoa < MIN_TURNOS_PARA_ENCERRAR_OK:
                encerramento = None  # educação do simulador, não conversa resolvida
        else:
            falas = fixas
        if encerramento and not falas:
            return None, encerramento

        self.hamilton.turno = self.vezes_da_pessoa
        antes, antes_chamadas = len(self.whatsapp.enviados), len(self.roteador.chamadas)
        etapa_antes = self._etapa()
        recebidas, textos_sem_resposta = [], False
        # Na ordem do webhook: o texto espera a próxima fala; o arquivo vai a
        # `_anexo_sofia2` (o texto antes dele é respondido antes).
        for i, fala in enumerate(falas):
            tipo, texto = _como_recebida(fala, self.botoes_na_tela)
            recebidas.append({"tipo": tipo, "texto": texto})
            self.historico_pessoa.append({"role": "assistant", "content": fala})
            if tipo == "image" and textos_sem_resposta:
                await self._responder(recebidas[:-1])
                textos_sem_resposta = False
            await conversation.registrar_mensagem_recebida(
                self.db, self.conversa, tipo=tipo, texto=texto,
                whatsapp_message_id=f"laboratorio.{self.numero}.{len(self.turnos) + 1}.{i}",
            )
            await self.db.commit()
            if tipo == "image":
                await webhook._anexo_sofia2(self.db, self.conversa, self.numero)
                await self.db.commit()
            else:
                textos_sem_resposta = True
        if textos_sem_resposta:
            await self._responder(recebidas)
        crise = any(webhook._contem_sinal_de_crise(r["texto"]) for r in recebidas)
        fim_do_turno = len(self.whatsapp.enviados)
        await self._andar(AVANCO_DO_RELOGIO)
        registro = await self._registrar(
            rotulo, t0, antes, fim_do_turno, etapa_antes,
            pessoa=recebidas, crise=crise, chamadas=self.roteador.chamadas[antes_chamadas:],
            falou_em=falou_em,
        )
        return registro, encerramento

    async def _responder(self, recebidas: list[dict]) -> None:
        from app.routers import webhook
        from app.sofia2 import turno
        from app.sofia2.efeito import Contexto

        crise = any(webhook._contem_sinal_de_crise(r["texto"]) for r in recebidas)
        ctx = Contexto(self.db, self.conversa, self.estado, self.hamilton.cliente)
        falas = await turno.responder(ctx, self.roteador, crise)
        await self.db.commit()
        await webhook.enviar_falas_sofia2(self.db, self.conversa, self.numero, falas)
        await self.db.commit()

    async def vez_do_relogio(self, rotulo: str, quanto: timedelta, ate_falar: bool = False) -> dict:
        """O tempo passa sem ninguém escrever. `ate_falar`: para na primeira mensagem à
        persona; sem nenhuma até o fim do prazo, o passo falha."""
        t0, antes, etapa_antes = time.monotonic(), len(self.whatsapp.enviados), self._etapa()
        falou = await self._andar(quanto, ate_falar)
        if ate_falar and not falou:
            self.passos_com_falha.append(f"{rotulo}: a Sofia não escreveu à pessoa nesse prazo")
        return await self._registrar(rotulo, t0, antes, antes, etapa_antes)

    async def vez_da_equipe(self, rotulo: str, quem: str, toca: str | None, diz: str | None) -> dict:
        """Alguém da equipe fictícia toca num botão da mensagem que recebeu (o caminho do
        webhook para `pend:<id>:<botão>`) ou escreve (o turno da Sofia-2 no modo equipe)."""
        from app.routers import webhook
        from app.services import conversation
        from app.sofia2 import estado as est

        t0, etapa_antes = time.monotonic(), self._etapa()
        numero = self.numeros[quem]
        conversa = await conversation.obter_ou_criar_conversa(self.db, numero)
        await self.db.flush()
        await self.db.refresh(conversa)
        await self.db.refresh(await est.obter_ou_criar(self.db, conversa.id))
        texto = toca or diz
        await conversation.registrar_mensagem_recebida(
            self.db, conversa, tipo="texto", texto=texto,
            whatsapp_message_id=f"laboratorio.{numero}.{len(self.turnos) + 1}",
        )
        await self.db.commit()
        antes = len(self.whatsapp.enviados)
        codigo = toca and self._codigo_do_botao(numero, toca)
        if toca and not codigo:
            self.passos_com_falha.append(f"{rotulo}: nenhum botão [{toca}] chegou a {quem}")
        if not (codigo and await webhook._toque_da_equipe_sofia2(self.db, conversa, numero, codigo)):
            await webhook._responder_sofia2(
                self.db, conversa, numero, webhook._contem_sinal_de_crise(texto)
            )
        await self.db.commit()
        await self.db.refresh(self.estado)  # a resposta da equipe muda a conversa da persona
        await self.db.refresh(self.conversa)
        return await self._registrar(
            rotulo, t0, antes, antes, etapa_antes, equipe={"quem": quem, "texto": texto}
        )

    def _codigo_do_botao(self, numero: str, botao: str) -> str | None:
        """O id do botão na última mensagem a `numero` que o tinha: título igual (texto com
        botões) ou payload terminado nele (modelo da Meta, `pend:<id>:<botão>`)."""
        for envio in reversed(self.whatsapp.enviados):
            if envio["para"] != numero or not envio.get("ids"):
                continue
            for i, codigo in enumerate(envio["ids"]):
                titulo = (envio.get("botoes") or [])[i] if envio["tipo"] == "botoes" else None
                if botao in (titulo, codigo) or codigo.endswith(f":{botao}"):
                    return codigo
        return None

    async def _andar(self, quanto: timedelta, ate_falar: bool = False) -> bool:
        antes = len(self.whatsapp.enviados)
        parar = (
            (lambda: any(e["para"] == self.numero for e in self.whatsapp.enviados[antes:]))
            if ate_falar
            else None
        )
        falou = await self.relogio.avancar(quanto, self.hamilton.cliente, parar)
        await self.db.refresh(self.estado)
        await self.db.refresh(self.conversa)
        return falou

    def _etapa(self) -> str:
        return f"{self.estado.fluxo}/{self.estado.etapa}"

    async def _completar_modelos(self, envios: list[dict]) -> None:
        """Modelo da Meta: o texto que a pessoa leu (o que a Sofia gravou com o id do envio),
        os botões (o fim do payload) e se saiu fora do horário de envio."""
        from sqlalchemy import select

        from app.models import Mensagem
        from app.sofia2 import relogio

        for e in envios:
            if e["tipo"] != "modelo" or "fora_da_janela" in e:
                continue
            e["fora_da_janela"] = not relogio.pode_enviar(quando=datetime.fromisoformat(e["em"]))
            e["botoes"] = [i.rsplit(":", 1)[-1] for i in e.get("ids") or []]
            e["texto"] = (
                await self.db.execute(
                    select(Mensagem.texto).where(Mensagem.whatsapp_message_id == e["wamid"])
                )
            ).scalar() or ""

    async def _registrar(
        self, rotulo, t0, antes, fim_do_turno, etapa_antes,
        pessoa=(), crise=False, chamadas=(), equipe=None, falou_em=None,
    ) -> dict:
        novos = self.whatsapp.enviados[antes:]
        await self._completar_modelos(novos)
        sofia = [
            {**e, "origem": "turno" if i < fim_do_turno - antes else "relogio"}
            for i, e in enumerate(novos)
            if e["para"] == self.numero
        ]
        if sofia:
            self.botoes_na_tela = next((b["botoes"] for b in reversed(sofia) if b.get("botoes")), [])
        for bolha in sofia:
            if bolha.get("texto"):
                self.historico_pessoa.append({"role": "user", "content": _na_tela(bolha)})
        registro = {
            "n": len(self.turnos) + 1,
            "passo": rotulo,
            "em": self.relogio.agora().isoformat(),
            "pessoa": list(pessoa),
            **({"falou_em": falou_em} if falou_em else {}),
            **({"equipe": equipe} if equipe else {}),
            "crise_pela_lista": crise,
            "sofia": sofia,
            "outros_envios": [e for e in novos if e["para"] != self.numero],
            "chamadas_ao_modelo": list(chamadas),
            "etapa_antes": etapa_antes,
            "etapa_depois": self._etapa(),
            "segundos": round(time.monotonic() - t0, 1),
        }
        self.turnos.append(registro)
        return registro

    def motivo_de_parada(self, registro: dict | None, encerramento: str | None) -> str | None:
        if encerramento:
            return "pessoa_encerrou_" + encerramento
        if self.estado.na_coordenadora_desde or self.conversa.modo == "humano":
            return "coordenadora"
        if (self.estado.fluxo, self.estado.etapa) == ("terapia", "marcado"):
            return "marcado"
        if not registro["sofia"]:
            return "sofia_calou"
        return None


async def _conversa_livre(sessao: Sessao, turnos_max: int) -> str:
    for n in range(1, turnos_max + 1):
        registro, encerramento = await sessao.vez_da_pessoa(f"turno {n}")
        if motivo := sessao.motivo_de_parada(registro, encerramento):
            return motivo
    return "teto_turnos"


async def _cenario(sessao: Sessao, passos: list[dict], resolver) -> str:
    """Os passos da persona, na ordem; cada um é um dicionário de uma chave só."""
    from relogio_lab import duracao

    for passo in passos:
        ((chave, valor),) = passo.items()
        rotulo = f"{chave}: {valor}"
        if chave == "pessoa":
            for _ in range(int(valor)):
                registro, encerramento = await sessao.vez_da_pessoa(rotulo)
                if sessao.motivo_de_parada(registro, encerramento):
                    break
        elif chave == "diz":
            await sessao.vez_da_pessoa(rotulo, [valor] if isinstance(valor, str) else list(valor))
        elif chave == "avanca":
            await sessao.vez_do_relogio(rotulo, duracao(valor))
        elif chave == "ate_a_sofia_falar":
            await sessao.vez_do_relogio(rotulo, duracao(valor), ate_falar=True)
        elif chave == "equipe":
            await sessao.vez_da_equipe(rotulo, valor["quem"], valor.get("toca"), valor.get("diz"))
        elif chave == "hamilton":
            sessao.hamilton.ajustar(resolver(valor))
        else:
            raise ValueError(f"passo desconhecido: {chave}")
    return "fim_do_cenario"


def resolver_marcas(valor, inicio: datetime, conversa_id: int):
    """No estado montado e no Hamilton do cenário: "@-60d" vira a data (ISO) 60 dias antes do
    começo; "@conversa", o id da conversa da persona."""
    if isinstance(valor, dict):
        return {k: resolver_marcas(v, inicio, conversa_id) for k, v in valor.items()}
    if isinstance(valor, list):
        return [resolver_marcas(v, inicio, conversa_id) for v in valor]
    if valor == "@conversa":
        return str(conversa_id)
    if isinstance(valor, str) and (m := MARCA_DE_DIA.fullmatch(valor)):
        return (inicio.date() + timedelta(days=int(m[1]))).isoformat()
    return valor


def montar_estado(estado, montado: dict) -> None:
    """Põe o estado anterior (já com as marcas resolvidas) na conversa da persona."""
    from app.sofia2.modelos import EstadoConversa

    colunas = set(EstadoConversa.__table__.columns.keys()) - {"id", "conversa_id"}
    for chave, valor in montado.items():
        if chave not in colunas:
            raise ValueError(f"estado_inicial: {chave} não é campo do estado")
        setattr(estado, chave, valor)


def _numeros(persona: dict, equipe: dict, numero: str) -> dict:
    """Quem é quem no cenário: a persona e a equipe do terapeuta dela."""
    from app.services.hamilton_client import para_wa_id

    marcacao = ((persona.get("estado_inicial") or {}).get("campos_fluxo") or {}).get("marcacao") or {}
    terapeuta = persona.get("terapeuta_id") or marcacao.get("terapeuta_id") or 701
    return {
        "pessoa": numero,
        "terapeuta": para_wa_id(equipe["terapeutas_whatsapp"][terapeuta]),
        "supervisor": para_wa_id(equipe["supervisor"]["whatsapp"]),
        "coordenacao": para_wa_id(equipe["coordenacao"][0]["whatsapp"]),
    }


def _comeco(persona: dict) -> datetime:
    from app.sofia2.relogio import FUSO

    if not persona.get("comeca_em"):
        return datetime.now(FUSO)
    momento = datetime.fromisoformat(str(persona["comeca_em"]))
    return momento if momento.tzinfo else momento.replace(tzinfo=FUSO)


async def _rodar(persona: dict, saida: Path, turnos_max: int, args) -> dict:
    from sqlalchemy import select

    from app.config import settings
    from app.database import Base, async_session, engine
    from app.models import Escalada
    from app.routers import webhook  # noqa: F401 — carrega a Sofia-2 inteira antes do relógio
    from app.services import config_negocio, conversation, hamilton_client, llm_client
    from app.services import saida as saida_mod
    from app.sofia2 import estado as est
    from app.sofia2.modelos import EventoFunil

    sys.path.insert(0, str(AQUI))
    sys.path.insert(0, str(LAB))
    from contador import Contador, envolver_openai
    import conferencias
    import juiz
    from falsos import HamiltonLab, WhatsAppLab, numero_do_laboratorio
    from relogio_lab import RelogioLab

    numero = str(persona["numero"])
    if not numero_do_laboratorio(numero):
        raise SystemExit(f"ABORTADO: {numero} não é número do laboratório (DDD 00).")
    if not settings.envio_whatsapp_bloqueado:
        raise SystemExit("ABORTADO: o envio real de WhatsApp está ligado.")

    inicio = _comeco(persona)
    relogio_lab = RelogioLab(inicio)
    relogio_lab.instalar()
    whatsapp = WhatsAppLab(relogio_lab.agora)
    whatsapp.instalar()
    hamilton = HamiltonLab(persona)
    hamilton_client.get_hamilton_client.cache_clear()
    hamilton_client.get_hamilton_client = lambda: hamilton.cliente  # type: ignore[assignment]

    contador = Contador()

    def cliente(modelo: str | None):
        return llm_client.OpenAIClient(
            model=modelo,
            temperature=settings.openai_temperature,
            # Sem o esforço do ar, o modelo com ferramentas recusa a chamada e todo turno
            # cai no texto de falha (laboratorio/conversa.py, 17/08).
            esforco=settings.openai_reasoning_effort,
            client=envolver_openai(settings.openai_api_key, contador),
        )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    numeros = _numeros(persona, hamilton._equipe, numero)
    resultado: dict = {
        "persona": persona["nome"],
        "titulo": persona.get("titulo", ""),
        "fluxo_da_persona": persona.get("fluxo"),
        "modelo_sofia": settings.openai_model,
        "modelo_forte": args.modelo_forte,
        "comeca_em": inicio.isoformat(),
        "numeros": numeros,
        "turnos": [],
        "motivo_parada": "teto_turnos",
        "erro": None,
    }

    async with async_session() as db:
        # Os celulares do laboratório (a persona e a equipe fictícia) são os da Sofia-2.
        await config_negocio.salvar(
            db, {"numeros_sofia2": ",".join([numero, *_numeros_da_equipe(hamilton)])}
        )
        conversa = await conversation.obter_ou_criar_conversa(db, numero)
        conversa.eh_terapeuta = persona.get("papel") == "equipe"
        estado = await est.obter_ou_criar(db, conversa.id)
        await db.flush()

        def resolver(valor):
            return resolver_marcas(valor, inicio, conversa.id)

        montar_estado(estado, resolver(persona.get("estado_inicial") or {}))
        hamilton.ajustar(resolver(persona.get("hamilton") or {}))
        await db.commit()
        normal = cliente(None)
        roteador = Roteador(
            normal, cliente(args.modelo_forte) if args.modelo_forte else None, estado
        )
        # Quem pede o cliente pelo singleton (fora do turno) também fala com o contado.
        llm_client.get_llm_client.cache_clear()
        llm_client.get_llm_client = lambda: normal  # type: ignore[assignment]
        pessoa = _pessoa(
            persona, args.modelo_paciente, contador, settings.openai_api_key
        )
        sessao = Sessao(
            db, conversa, estado, (hamilton, whatsapp), roteador, pessoa,
            relogio_lab, numeros,
        )
        if persona.get("passos"):
            resultado["motivo_parada"] = await _cenario(sessao, persona["passos"], resolver)
        else:
            resultado["motivo_parada"] = await _conversa_livre(sessao, turnos_max)
        resultado["turnos"] = sessao.turnos
        resultado["passos_com_falha"] = sessao.passos_com_falha
        resultado["erros_do_relogio"] = relogio_lab.erros
        resultado["termina_em"] = relogio_lab.agora().isoformat()

        eventos = (
            await db.execute(
                select(EventoFunil)
                .where(EventoFunil.conversa_id == conversa.id)
                .order_by(EventoFunil.id)
            )
        ).scalars()
        escaladas = (
            await db.execute(
                select(Escalada).where(Escalada.conversa_id == conversa.id)
            )
        ).scalars()
        resultado["estado_final"] = {
            "fluxo": estado.fluxo,
            "etapa": estado.etapa,
            "modo": estado.modo,
            "para_quem": estado.para_quem,
            "idade": estado.idade,
            "na_coordenadora": bool(estado.na_coordenadora_desde),
            "campos_fluxo": estado.campos_fluxo,
        }
        resultado["eventos"] = [
            {"origem": e.origem, "fluxo": e.fluxo, "etapa": e.etapa, "dados": e.dados}
            for e in eventos
        ]
        resultado["escaladas"] = [
            {"motivo": e.motivo, "contexto": e.contexto} for e in escaladas
        ]

    resultado["hamilton"] = hamilton.diario
    resultado["saida_bloqueios"] = saida_mod.bloqueios()
    resultado["conferencias"] = conferencias.conferir(resultado, persona)
    if args.modelo_juiz:
        modelo_juiz = settings.openai_model if args.modelo_juiz == "o-da-sofia" else args.modelo_juiz
        resultado["juiz"] = await juiz.julgar(
            resultado, persona, modelo_juiz, envolver_openai(settings.openai_api_key, contador)
        )
    resultado["uso"] = contador.resumo()
    saida.write_text(
        json.dumps(resultado, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return resultado


def _numeros_da_equipe(hamilton) -> list[str]:
    from app.services.hamilton_client import para_wa_id

    equipe = hamilton._equipe
    return [
        para_wa_id(c["whatsapp"])
        for c in [*equipe["coordenacao"], equipe["supervisor"]]
    ] + [para_wa_id(w) for w in equipe["terapeutas_whatsapp"].values()]


def main() -> None:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--persona-arquivo", required=True)
    p.add_argument("--persona", required=True, help="nome da persona dentro do arquivo")
    p.add_argument("--saida", required=True)
    p.add_argument("--db", required=True)
    p.add_argument("--turnos-max", type=int, default=20)
    p.add_argument(
        "--modelo-paciente", default=os.getenv("LAB_MODELO_PACIENTE", "gpt-5.4-mini")
    )
    p.add_argument("--modelo-forte", default=None)
    p.add_argument("--modelo-juiz", default=None, help="sem ele, a conversa não é julgada")
    args = p.parse_args()

    _preparar_ambiente(args.db)
    sys.path.insert(0, str(RAIZ))

    import yaml

    personas = yaml.safe_load(Path(args.persona_arquivo).read_text(encoding="utf-8"))
    persona = next(x for x in personas if x["nome"] == args.persona)
    saida = Path(args.saida)
    try:
        asyncio.run(_rodar(persona, saida, args.turnos_max, args))
    except Exception as exc:  # a conversa que morre vira registro; a rodada segue
        saida.write_text(
            json.dumps(
                {
                    "persona": persona["nome"],
                    "titulo": persona.get("titulo", ""),
                    "fluxo_da_persona": persona.get("fluxo"),
                    "turnos": [],
                    "motivo_parada": "erro",
                    "erro": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc()[-2500:],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        raise


if __name__ == "__main__":
    main()
