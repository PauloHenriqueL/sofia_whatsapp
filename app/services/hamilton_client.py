"""Cliente HTTP do Hamilton (sistema clínico). Autenticação JWT (SimpleJWT).

Endpoints consumidos (criados no Hamilton para a Sofia):
- POST {url}/authentication/token/            -> {access, refresh}
- GET  {url}/api/v1/pacientes/buscar/?telefone=  -> lista de pacientes
- POST {url}/api/v1/pacientes/                -> cria lead (terapeuta nulo, defaults)

Falha de integração vira HamiltonError; o orquestrador degrada para
`cadastro_pendente` (a Thainá cadastra manualmente). Usa httpx async.
"""

import asyncio
import logging
import re
from datetime import datetime
from functools import lru_cache
from typing import Any

import httpx

from app.config import settings
from app.services import config_negocio

logger = logging.getLogger(__name__)


class HamiltonError(Exception):
    """Falha ao falar com a API do Hamilton."""


# Formato do telefone no Hamilton (desde 11/2026, ver principais/telefones.py lá):
# brasileiro sem DDI ("31988553344"), de fora do Brasil com + e DDI
# ("+351912345678"). É o "+" que separa: sem ele, um celular dos EUA (11 dígitos)
# seria indistinguível de um brasileiro.
TELEFONE_BR = re.compile(r"\d{10,11}")
TELEFONE_INTERNACIONAL = re.compile(r"\+(?!55)[1-9]\d{7,14}")


def normalizar_telefone(numero: str | None) -> str:
    """Telefone DIGITADO (ou vindo do Hamilton) na forma do Hamilton.

    "5531..." / "+55 31 ..." / "(31) 9..." -> "31..."; "+351 912..." / "00351..."
    -> "+351912...". Só vira estrangeiro com "+" ou "00" explícito: um número
    brasileiro com um dígito a mais não pode virar, em silêncio, um telefone da
    Holanda. O que não se encaixa sai como dígitos, e quem chama decide.

    Número do WhatsApp (que sempre tem DDI, sem "+") usa `telefone_do_whatsapp`.
    """
    bruto = (numero or "").strip()
    digits = re.sub(r"\D", "", bruto)
    if not digits:
        return ""
    com_ddi = bruto.startswith("+") or bruto.startswith("00")
    if bruto.startswith("00"):
        digits = digits[2:]
    if digits.startswith("55") and len(digits) in (12, 13):
        return digits[2:]
    return f"+{digits}" if com_ddi else digits


def telefone_do_whatsapp(wa_id: str | None) -> str:
    """O número de uma conversa (wa_id: DDI + número, sem "+") na forma do Hamilton.

    "5531988553344" -> "31988553344"; "351912345678" -> "+351912345678". Aqui
    não há ambiguidade: o WhatsApp sempre manda o DDI.
    """
    digits = re.sub(r"\D", "", wa_id or "")
    if not digits:
        return ""
    if digits.startswith("55") and len(digits) in (12, 13):
        return digits[2:]
    return f"+{digits}"


def telefone_valido(telefone: str | None) -> bool:
    """Está numa das duas formas que o Hamilton aceita?"""
    t = telefone or ""
    return bool(TELEFONE_BR.fullmatch(t) or TELEFONE_INTERNACIONAL.fullmatch(t))


def para_wa_id(telefone: str | None) -> str | None:
    """Telefone do Hamilton -> número de envio do WhatsApp (DDI, sem "+").

    "31988553344" -> "5531988553344"; "+351912345678" -> "351912345678".
    Inválido -> None.
    """
    t = normalizar_telefone(telefone)
    if TELEFONE_BR.fullmatch(t):
        return f"55{t}"
    if TELEFONE_INTERNACIONAL.fullmatch(t):
        return t[1:]
    return None


def _itens_intake(dados: dict[str, Any]) -> list[str]:
    """Itens que a Sofia coleta e que o Hamilton guarda na observação (texto livre)."""
    itens = []
    if dados.get("motivo_busca"):
        itens.append(f"Motivo: {dados['motivo_busca']}")
    if dados.get("nome_responsavel"):
        itens.append(f"Responsável: {dados['nome_responsavel']}")
    if dados.get("preferencia_terapeuta"):
        itens.append(f"Preferência: {dados['preferencia_terapeuta']}")
    if dados.get("clinica_allos"):
        # Primeira coisa que quem faz o encaixe precisa saber: aqui só serve
        # psicólogo formado da Clínica Allos.
        itens.insert(0, "CLÍNICA ALLOS: a pessoa escolheu ser atendida só por psicólogo formado")
    if dados.get("horarios_disponiveis"):
        itens.append(f"Horários: {dados['horarios_disponiveis']}")
    if dados.get("cep"):
        itens.append(f"CEP: {dados['cep']}")
    if dados.get("como_conheceu"):
        # Mantido mesmo com a captação estruturada: guarda o que a pessoa disse
        # com as palavras dela, que é o que permite corrigir uma captação errada.
        itens.append(f"Origem: {dados['como_conheceu']}")
    if dados.get("vinculo_parceria"):
        # Elegibilidade de convênio é auto-declarada; esta linha é a única
        # evidência disso se o parceiro questionar uma consulta na prestação
        # de contas.
        itens.append(f"Parceria: {dados['vinculo_parceria']}")
    if dados.get("observacoes"):
        itens.append(f"Obs: {dados['observacoes']}")
    return itens


CHAVE_VALOR_COMBINADO = "valor_combinado"


def mapear_dados_update(dados: dict[str, Any], existente: dict) -> dict[str, Any]:
    """Payload de atualização (PATCH) quando a MESMA pessoa volta (mesmo nome).

    Atualiza os campos factuais que a Sofia coletou (nascimento, contato de apoio,
    endereço, email) e **anexa** um resumo datado às observações, preservando o que
    já estava lá. NÃO mexe no nome (evita sobrescrever uma correção da coordenação).
    """
    payload: dict[str, Any] = {}
    if dados.get("data_nascimento"):
        payload["dat_nascimento"] = dados["data_nascimento"]
    if dados.get("telefone_apoio"):
        payload["contato_apoio"] = normalizar_telefone(dados["telefone_apoio"])
    if dados.get("endereco"):
        payload["endereco"] = dados["endereco"]
    if dados.get("email"):
        payload["email"] = dados["email"]
    # Quem volta e combinou valor menor nesta conversa: a ficha passa a dizer o
    # valor de agora (é o que vai no aviso ao terapeuta e na cobrança).
    if dados.get(CHAVE_VALOR_COMBINADO) and not dados.get("is_parceria"):
        payload["vlr_sessao"] = f"{int(dados[CHAVE_VALOR_COMBINADO])}.00"
    resumo = " | ".join(_itens_intake(dados))
    if resumo:
        anterior = (existente.get("observacao") or "").strip()
        nota = f"[Atualização Sofia {datetime.now().strftime('%d/%m/%Y')}] {resumo}"
        payload["observacao"] = f"{anterior}\n{nota}" if anterior else nota
    return payload


def mapear_dados(dados: dict[str, Any]) -> dict[str, Any]:
    """Converte `dados_coletados` da Sofia no payload de intake do Hamilton.

    A origem do paciente vai em `fk_captacao` (ID real do Hamilton) e a
    mensalidade acordada em `vlr_sessao` — antes os dois eram decididos lá
    dentro, com a captação fixa "WhatsApp (Sofia)" (que é o canal, não a origem)
    e um valor default desatualizado.

    Paciente de parceria vai com valor zero: quem custeia é o parceiro. O
    Hamilton também zera por conta própria ao ver uma captação de parceria — a
    checagem dupla é de propósito, porque o dado que decide isso veio de uma
    conversa.

    O que o Hamilton não tem como campo nativo (CEP, o texto literal da origem,
    o vínculo declarado com a parceria) continua indo pela `observacao`.
    """
    observacao = _itens_intake(dados)
    parceria = bool(dados.get("is_parceria"))
    # Preço fechado da origem (Rede Cidadã etc.), carimbado na validação da
    # captação a partir do cadastro do Hamilton. Parceria continua zerando tudo.
    valor_origem = None if parceria else dados.get("vlr_sessao_origem")
    # Clínica Allos (só psicólogos formados): escolha explícita da pessoa, com
    # mensalidade própria. Vence o preço da origem; parceria vence tudo.
    clinica_allos = not parceria and bool(dados.get("clinica_allos"))
    if clinica_allos:
        valor_origem = f"{int(config_negocio.valor('preco_clinica_allos'))}.00"
    # Valor menor que a Sofia combinou na conversa (`CHAVE_VALOR_COMBINADO`,
    # posto por `cadastro`). Mesma ordem de `cobranca.valor_mensal`: sem isto a
    # ficha nascia com o preço de tabela e o aviso de encaminhamento dizia ao
    # terapeuta um valor que não foi o combinado (Thainá, 04/12/2026).
    combinado = dados.get(CHAVE_VALOR_COMBINADO)
    if combinado and not parceria and not clinica_allos:
        valor_origem = f"{int(combinado)}.00"
    # Mensalidade só faz sentido pra terapia paga (neuro é orçamento à parte, e
    # parceria não tem mensalidade nenhuma).
    if not parceria and "neuro" not in (dados.get("motivo_busca") or "").lower():
        if clinica_allos:
            preco = int(config_negocio.valor("preco_clinica_allos"))
            observacao.append(
                f"Mensalidade: R$ {preco:,} (Clínica Allos)".replace(",", ".")
            )
        elif valor_origem:
            de_onde = "valor combinado" if combinado else "valor da origem"
            observacao.append(
                f"Mensalidade: R$ {float(valor_origem):,.2f} ({de_onde})"
                .replace(",", "X").replace(".", ",").replace("X", ".")
            )
        else:
            preco = config_negocio.valor("preco_terapia_mensal")
            observacao.append(f"Mensalidade: R$ {preco:,}".replace(",", "."))

    payload: dict[str, Any] = {
        "nome": dados.get("nome_completo"),
        "telefone": normalizar_telefone(dados.get("telefone_contato")),
        "vlr_sessao": (
            "0.00" if parceria
            else valor_origem or f"{config_negocio.valor('preco_terapia_mensal')}.00"
        ),
        # `parceria` tira o paciente do dropdown de cobrança manual do Hamilton.
        # Sem isso ele entra como 'manual' e reaparece na fila de quem deve
        # mensalidade — justamente quem não deve nada.
        "tipo_pagamento": "parceria" if parceria else "manual",
    }
    captacao_id = dados.get("captacao_id")
    if captacao_id:
        payload["fk_captacao"] = captacao_id
    if dados.get("data_nascimento"):
        payload["dat_nascimento"] = dados["data_nascimento"]
    if dados.get("telefone_apoio"):
        payload["contato_apoio"] = normalizar_telefone(dados["telefone_apoio"])
    if dados.get("endereco"):
        payload["endereco"] = dados["endereco"]
    if dados.get("email"):
        payload["email"] = dados["email"]
    if observacao:
        payload["observacao"] = " | ".join(observacao)
    return payload


class HamiltonClient:
    """Wrapper fino sobre a API do Hamilton, com token JWT cacheado."""

    def __init__(
        self,
        base_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = (base_url or settings.hamilton_api_url).rstrip("/")
        self._user = username or settings.hamilton_username
        self._pwd = password or settings.hamilton_password
        self._client = client  # injeção em teste; se None, cria por request
        self._token: str | None = None
        # Cliente é singleton (get_hamilton_client): sem lock, duas chamadas
        # concorrentes (webhook + cron, ou dois pacientes ao mesmo tempo) que
        # veem `_token is None` ao mesmo tempo autenticam em dobro.
        self._auth_lock = asyncio.Lock()

    async def _autenticar(self, client: httpx.AsyncClient) -> str:
        resp = await client.post(
            f"{self._base}/authentication/token/",
            json={"username": self._user, "password": self._pwd},
        )
        if resp.status_code != 200:
            raise HamiltonError(f"Auth Hamilton falhou ({resp.status_code})")
        token = resp.json().get("access")
        if not token:
            raise HamiltonError("Auth Hamilton não retornou token de acesso")
        return token

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        owns = self._client is None
        client = self._client or httpx.AsyncClient(timeout=10.0)
        try:
            if not self._token:
                async with self._auth_lock:
                    if not self._token:  # outra chamada pode ter autenticado enquanto esperávamos
                        self._token = await self._autenticar(client)
            headers = {"Authorization": f"Bearer {self._token}"}
            resp = await client.request(method, f"{self._base}{path}", headers=headers, **kwargs)
            if resp.status_code == 401:
                # Token expirado: re-autentica uma vez e repete.
                self._token = await self._autenticar(client)
                headers = {"Authorization": f"Bearer {self._token}"}
                resp = await client.request(
                    method, f"{self._base}{path}", headers=headers, **kwargs
                )
            return resp
        except httpx.HTTPError as exc:
            raise HamiltonError(f"Falha de rede com Hamilton: {exc}") from exc
        finally:
            if owns:
                await client.aclose()

    async def buscar_paciente_por_telefone(self, telefone: str | None) -> list[dict]:
        """Retorna a lista de pacientes com aquele telefone (vazia se nenhum)."""
        tel = normalizar_telefone(telefone)
        if not tel:
            return []
        # `params` codifica o "+" do número estrangeiro (%2B); na URL crua ele
        # chegaria ao Hamilton como espaço.
        resp = await self._request("GET", "/api/v1/pacientes/buscar/", params={"telefone": tel})
        if resp.status_code != 200:
            raise HamiltonError(f"Busca de paciente falhou ({resp.status_code})")
        data = resp.json()
        if isinstance(data, dict) and "results" in data:  # caso paginado
            return data["results"]
        return data if isinstance(data, list) else []

    async def listar_captacoes(self) -> list[dict]:
        """Captações ativas do Hamilton (origem do paciente: Instagram, indicação...).

        É a lista que a Sofia oferece ao modelo pra ele casar o que a pessoa
        contou com uma origem real — e é contra ela que o ID escolhido é
        validado antes de virar cadastro.
        """
        resp = await self._request("GET", "/api/v1/captacoes/")
        if resp.status_code != 200:
            raise HamiltonError(f"Listagem de captações falhou ({resp.status_code})")
        data = resp.json()
        if isinstance(data, dict) and "results" in data:  # caso paginado
            data = data["results"]
        if not isinstance(data, list):
            return []
        return [c for c in data if c.get("is_active", True)]

    async def avaliacoes_pendentes(
        self, incluir_enviadas: bool = False, pacientes: list[int] | None = None
    ) -> list[dict]:
        """Pesquisas de satisfação a conduzir (fila criada pelos gatilhos do Hamilton).

        Sem `incluir_enviadas`, só as que ainda não foram abordadas. Com, também
        as já enviadas — é assim que se acha quem precisa de lembrete ou de
        encerramento por prazo.

        `pacientes`: só as pesquisas desses ids, com o teto do Hamilton contado
        depois do recorte (vai por POST, a lista não cabe na URL).
        """
        rota = "/api/v1/avaliacoes/pendentes/"
        if incluir_enviadas:
            rota += "?enviadas=1"
        if pacientes is not None:
            resp = await self._request("POST", rota, json={"pacientes": pacientes})
        else:
            resp = await self._request("GET", rota)
        if resp.status_code != 200:
            raise HamiltonError(f"Busca de avaliações pendentes falhou ({resp.status_code})")
        data = resp.json()
        if isinstance(data, dict) and "results" in data:  # caso paginado
            data = data["results"]
        return data if isinstance(data, list) else []

    async def criar_avaliacao_entrada(self, paciente_id: int) -> dict | None:
        """Cria a avaliação de LINHA DE BASE do paciente (a única que a Sofia cria).

        As outras três nascem de gatilho interno do Hamilton. Esta não pode:
        um signal no `Paciente` dispararia pra todo mundo cadastrado lá, inclusive
        quem nunca falou com a Sofia. **Quem sabe que houve encaminhamento pela
        Sofia é a Sofia.**

        O endpoint é idempotente do lado do Hamilton: repetir devolve a que já
        existe (200) em vez de criar uma segunda (201). Por isso aqui não há
        controle de "já criei" — chamar de novo é barato e seguro.
        """
        if not paciente_id:
            return None
        resp = await self._request("POST", "/api/v1/avaliacoes/", json={"fk_paciente": paciente_id})
        if resp.status_code not in (200, 201):
            raise HamiltonError(
                f"Criação da avaliação de entrada falhou ({resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    async def obter_avaliacao(self, pk: int) -> dict | None:
        """Uma avaliação pelo id. Mesmo shape dos itens de `avaliacoes_pendentes`.

        `None` quer dizer **o Hamilton respondeu e ela não existe** (404). Falha
        de rede ou erro do servidor levanta `HamiltonError` — quem chama TEM que
        distinguir os dois casos.

        Existe porque a alternativa era baixar a fila inteira (`?enviadas=1`, o
        acumulado histórico de anos) pra achar um pk já conhecido: payload que
        estourava o timeout, e o timeout era lido como "a avaliação sumiu".
        """
        if not pk:
            return None
        resp = await self._request("GET", f"/api/v1/avaliacoes/{pk}/")
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise HamiltonError(f"Leitura da avaliação {pk} falhou ({resp.status_code})")
        data = resp.json()
        return data if isinstance(data, dict) else None

    async def atualizar_avaliacao(self, pk: int, payload: dict) -> dict:
        """PATCH parcial de uma avaliação (respostas, marcação de envio, status)."""
        if not pk or not payload:
            return {}
        resp = await self._request("PATCH", f"/api/v1/avaliacoes/{pk}/", json=payload)
        if resp.status_code not in (200, 201):
            raise HamiltonError(
                f"Atualização de avaliação falhou ({resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    async def status_primeira_consulta(self, ids: list[int]) -> dict[int, dict]:
        """Status da 1ª consulta de cada paciente (por pk_paciente).

        Retorna um dict {pk_paciente: {nome, created_at, primeira_consulta_realizada,
        dat_primeira_consulta}}. Usado no acompanhamento (Demandas 3 e 4).
        """
        ids = [i for i in ids if i]
        if not ids:
            return {}
        param = ",".join(str(i) for i in ids)
        resp = await self._request(
            "GET", f"/api/v1/pacientes/status-primeira-consulta/?ids={param}"
        )
        if resp.status_code != 200:
            raise HamiltonError(f"Status da 1ª consulta falhou ({resp.status_code})")
        data = resp.json()
        return {item["pk_paciente"]: item for item in data if item.get("pk_paciente")}

    async def atualizar_paciente(self, pid: int, payload: dict) -> dict:
        """PATCH parcial da ficha de um paciente que já existe (reencontro).

        `payload` já vem pronto (ver `mapear_dados_update`). Payload vazio = no-op.
        """
        if not pid or not payload:
            return {}
        resp = await self._request("PATCH", f"/api/v1/pacientes/{pid}/atualizar/", json=payload)
        if resp.status_code not in (200, 201):
            raise HamiltonError(
                f"Atualização de paciente falhou ({resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    async def gerar_contrato(self, paciente_id: int, valor_mensal: int, texto: str) -> dict:
        """Pede ao Hamilton o contrato do paciente e devolve `{link, status, ...}`.

        **O texto vai no corpo.** Ele é editado em `/painel/prompts` e essa é a
        única fonte: guardar uma cópia no Hamilton faria as duas divergirem no
        primeiro ajuste, e ninguém saberia qual o paciente assinou.

        Idempotente do outro lado: chamar de novo com o mesmo valor devolve o
        MESMO contrato (a Sofia remonta o link a cada turno da cobrança). Um 422
        é a guarda de lá dizendo "não é caso de contrato" — não adianta repetir,
        então vira `HamiltonError` com `recusado=True` no texto pra quem loga.
        """
        resp = await self._request(
            "POST",
            "/api/v1/contratos/",
            json={
                "paciente_id": paciente_id,
                "valor_mensal": valor_mensal,
                "texto": texto,
            },
        )
        if resp.status_code in (200, 201):
            return resp.json()
        if resp.status_code == 422:
            raise HamiltonError(f"contrato recusado: {resp.text[:200]}")
        raise HamiltonError(f"Geração de contrato falhou ({resp.status_code}): {resp.text[:200]}")

    async def previa_contrato(self, texto: str) -> bytes:
        """Renderiza o contrato com dados fictícios e devolve o `.docx`.

        Não toca na Autentique. É o que sustenta o botão "prévia" do painel:
        quem edita vê o resultado antes de valer, e quem revisa o texto (o Paulo)
        lê no formato de sempre em vez de num campo de texto.
        """
        resp = await self._request("POST", "/api/v1/contratos/previa/", json={"texto": texto})
        if resp.status_code != 200:
            raise HamiltonError(
                f"Prévia do contrato falhou ({resp.status_code}): {resp.text[:200]}"
            )
        return resp.content

    async def contratos_pendentes(self) -> list[dict]:
        """Todos os contratos ainda não assinados, numa chamada só.

        É pra tela Hoje: uma requisição por conversa faria o painel disparar
        dezenas de chamadas a cada polling.
        """
        resp = await self._request("GET", "/api/v1/contratos/pendentes/")
        if resp.status_code != 200:
            raise HamiltonError(f"Contratos pendentes falhou ({resp.status_code})")
        return resp.json() or []

    async def status_contrato(self, paciente_id: int) -> dict:
        """Estado do contrato do paciente. `{}` quando não há nenhum."""
        if not paciente_id:
            return {}
        resp = await self._request("GET", f"/api/v1/contratos/?paciente_id={paciente_id}")
        if resp.status_code != 200:
            raise HamiltonError(f"Status do contrato falhou ({resp.status_code})")
        return resp.json() or {}

    async def criar_paciente(self, dados: dict) -> dict:
        """Cria o paciente no Hamilton e devolve o registro criado."""
        payload = mapear_dados(dados)
        if not payload.get("nome") or not payload.get("telefone"):
            raise HamiltonError("Dados insuficientes para cadastro (nome/telefone)")
        resp = await self._request("POST", "/api/v1/pacientes/", json=payload)
        if resp.status_code not in (200, 201):
            raise HamiltonError(
                f"Cadastro de paciente falhou ({resp.status_code}): {resp.text[:200]}"
            )
        return resp.json()

    # --- Lembretes dos terapeutas (ver services/lembretes_terapeutas.py) ---

    async def fila_lembretes(self, tipo: str) -> dict:
        """Quem recebe AGORA: `tipo` é 'agenda' ou 'semanal'.

        O Hamilton decide tudo (horário de cada terapeuta, dia vazio, trava
        geral) e devolve `{ativo, template, data, envios: [{terapeuta_id,
        telefone, variaveis}]}`.
        """
        rota = {
            "agenda": "/api/v1/lembretes/agenda-do-dia/",
            "semanal": "/api/v1/lembretes/pendencias-semana/",
        }[tipo]
        resp = await self._request("GET", rota)
        if resp.status_code != 200:
            raise HamiltonError(f"Fila de lembretes ({tipo}) falhou ({resp.status_code})")
        return resp.json()

    async def confirmar_lembrete(self, tipo: str, terapeuta_id: int, data: str) -> None:
        """Avisa o Hamilton que o lembrete saiu (ele não manda de novo no dia)."""
        resp = await self._request(
            "POST",
            "/api/v1/lembretes/enviados/",
            json={"tipo": tipo, "terapeuta_id": terapeuta_id, "data": data},
        )
        if resp.status_code != 200:
            raise HamiltonError(f"Confirmação de lembrete falhou ({resp.status_code})")

    async def terapeuta_por_telefone(self, telefone: str | None) -> dict | None:
        """O terapeuta ativo dono do número, ou None se não for de terapeuta."""
        digitos = re.sub(r"\D", "", telefone or "")
        if not digitos:
            return None
        resp = await self._request("GET", f"/api/v1/terapeutas/por-telefone/?telefone={digitos}")
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise HamiltonError(f"Busca de terapeuta falhou ({resp.status_code})")
        return resp.json()

    async def detalhe_lembrete(self, telefone: str | None, payload: str) -> tuple[int, dict]:
        """Os balões de um toque em botão de lembrete: `(status, corpo)`.

        POST, com o telefone no corpo: não fica nos logs de acesso. O Hamilton
        responde 200 `{mensagens}`; 409 `{mensagens, ambiguo}` quando o número é
        de mais de um terapeuta (aí as mensagens só pedem para falar com a
        coordenação, sem dado de paciente); 400 para botão desconhecido e 404
        para quem não é terapeuta ativo. Qualquer outra coisa é HamiltonError.
        """
        digitos = re.sub(r"\D", "", telefone or "")
        resp = await self._request(
            "POST", "/api/v1/lembretes/detalhe/", json={"telefone": digitos, "payload": payload}
        )
        if resp.status_code not in (200, 400, 404, 409):
            raise HamiltonError(f"Detalhe de lembrete falhou ({resp.status_code})")
        try:
            corpo = resp.json()
        except ValueError:
            corpo = {}
        return resp.status_code, corpo if isinstance(corpo, dict) else {}

    # --- Encaminhamento assistido (ver services/encaminhamento.py) ---
    # O estado e a reserva do horário moram no Hamilton; a Sofia desenha a tela,
    # dispara os templates e repassa as respostas.

    @staticmethod
    def _corpo(resp: httpx.Response) -> dict:
        try:
            corpo = resp.json()
        except ValueError:
            return {}
        return corpo if isinstance(corpo, dict) else {}

    async def _encaminhamento(self, method: str, rota: str, aceitos=(200,), **kwargs) -> tuple[int, dict]:
        """`(status, corpo)` para as rotas em que 4xx é resposta de negócio
        (horário tomado, transição repetida) e não falha."""
        resp = await self._request(method, f"/api/v1/encaminhamentos/{rota}", **kwargs)
        if resp.status_code not in aceitos:
            raise HamiltonError(f"Encaminhamento {rota} falhou ({resp.status_code}): {resp.text[:200]}")
        return resp.status_code, self._corpo(resp)

    async def _ler_sofia2(self, rota: str, params: dict | None = None) -> list[dict]:
        resp = await self._request("GET", f"/api/v1/sofia2/{rota}", params=params)
        if resp.status_code != 200:
            raise HamiltonError(f"Leitura sofia2/{rota} falhou ({resp.status_code})")
        return resp.json()

    async def horarios_livres(self, modalidade: str | None = None, clinica: str | None = None) -> list[dict]:
        """`[{terapeuta_id, primeiro_nome, horarios: [{dia_semana, hora_inicio}]}]` (Sofia-2, etapa 11)."""
        filtros = {"modalidade": modalidade, "clinica": clinica}
        return await self._ler_sofia2("horarios-livres/", {k: v for k, v in filtros.items() if v})

    async def perfis_terapeutas(self) -> list[dict]:
        """Perfil de cada terapeuta com as tags (Sofia-2: faixas e ordem da escolha)."""
        return await self._ler_sofia2("terapeutas/perfis/")

    async def listar_abordagens(self) -> list[dict]:
        """`[{pk_abordagem, abordagem}]` — o vocabulário da extração de critérios."""
        resp = await self._request("GET", "/api/v1/abordagens/")
        if resp.status_code != 200:
            raise HamiltonError(f"Listagem de abordagens falhou ({resp.status_code})")
        data = resp.json()
        if isinstance(data, dict) and "results" in data:
            data = data["results"]
        return data if isinstance(data, list) else []

    async def fila_encaminhamentos(self) -> dict:
        """`{ativo, itens: [{paciente, encaminhamento, criterios, ultima_recusa}]}`."""
        return (await self._encaminhamento("GET", "fila/"))[1]

    async def registrar_pedido_encaminhamento(self, paciente_id: int, criterios: dict) -> tuple[int, dict]:
        """Guarda o que o paciente pediu e põe ele na fila. Idempotente.
        404 = paciente não existe; 409 `tem_terapeuta` = paciente antigo voltando."""
        return await self._encaminhamento(
            "POST", "pedido/", aceitos=(200, 404, 409),
            json={"paciente_id": paciente_id, "criterios": criterios or {}})

    async def candidatos_encaminhamento(self, paciente_id: int, criterios: dict | None = None) -> dict:
        """`{ativo, candidatos}`. Sem `criterios`, usa os gravados no pedido."""
        corpo = {"paciente_id": paciente_id}
        if criterios is not None:
            corpo["criterios"] = criterios
        return (await self._encaminhamento("POST", "candidatos/", json=corpo))[1]

    async def reservar_encaminhamento(
        self, enc_id: int, terapeuta_id: int, dia_semana: int, hora_inicio: str,
        dat_primeira_sessao: str | None = None, alternativa: dict | None = None,
    ) -> tuple[int, dict]:
        """200 reservado; 400 dado inválido; 404 terapeuta não achado; 409
        horário tomado ou já escolhido. `alternativa` é a 2ª opção
        ({terapeuta_id, dia_semana, hora_inicio, dat_primeira_sessao})."""
        corpo = {"terapeuta_id": terapeuta_id, "dia_semana": dia_semana,
                 "hora_inicio": hora_inicio, "dat_primeira_sessao": dat_primeira_sessao}
        if alternativa:
            corpo["alternativa"] = alternativa
        return await self._encaminhamento(
            "POST", f"{enc_id}/reservar/", aceitos=(200, 400, 404, 409), json=corpo)

    async def responder_encaminhamento(
        self, enc_id: int, de: str, aceitou: bool, motivo: str = "", opcao: int | None = None,
    ) -> tuple[int, dict]:
        """`de` é 'paciente' ou 'terapeuta'. 409 = toque repetido, o horário
        foi ocupado entre a escolha e o aceite, ou (`codigo='opcao'`) aceite sem
        dizer qual de duas propostas. `opcao` (1 ou 2) só para o paciente."""
        corpo = {"de": de, "aceitou": aceitou, "motivo": motivo}
        if opcao is not None:
            corpo["opcao"] = opcao
        return await self._encaminhamento(
            "POST", f"{enc_id}/resposta/", aceitos=(200, 404, 409), json=corpo)

    async def motivo_encaminhamento(self, enc_id: int, motivo: str) -> tuple[int, dict]:
        """O porquê de uma recusa, escrito depois do toque."""
        return await self._encaminhamento(
            "POST", f"{enc_id}/motivo/", aceitos=(200, 400, 404, 409), json={"motivo": motivo})

    async def expirar_encaminhamentos(self) -> dict:
        """Solta as reservas sem resposta no prazo. `{ativo, expirados}`."""
        return (await self._encaminhamento("POST", "expirar/"))[1]


@lru_cache(maxsize=1)
def get_hamilton_client() -> HamiltonClient:
    """Retorna o cliente Hamilton padrão (singleton). Ponto único de mocking."""
    return HamiltonClient()
