"""Hamilton e WhatsApp do laboratório: o código da Sofia-2 roda inteiro, sem sair da máquina.

O Hamilton é o `HamiltonClient` de verdade com um transporte em memória: toda a leitura e a
validação que a Sofia-2 faz das respostas rodam iguais às do ar, e o diário guarda o que
teria sido enviado (com o CPF mascarado). Rota que o laboratório não conhece volta 404 e
fica no diário como `nao_implementada`: o relatório mostra, em vez de esconder.

O WhatsApp é o `_enviar` de `whatsapp_client`, por onde passa tudo (texto, botões, modelo,
mídia): nada chega à Meta, e cada envio fica registrado. Envio para número fora do
laboratório (DDD 00) não sai do mesmo jeito, e fica marcado no relatório.
"""

import json
import re
import uuid
from pathlib import Path

import httpx
import yaml

from app.services import whatsapp_client
from app.services.hamilton_client import HamiltonClient
from app.sofia2.estado import sem_cpf

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PREFIXO_LAB = "5500"  # DDD 00 não existe: nenhum número do laboratório é de alguém


def numero_do_laboratorio(numero: str | None) -> bool:
    return str(numero or "").startswith(PREFIXO_LAB)


def carregar_equipe() -> dict:
    return yaml.safe_load((FIXTURES / "hamilton.yaml").read_text(encoding="utf-8"))


class HamiltonLab:
    """As rotas que a Sofia-2 usa, com o estado mínimo para a venda andar.

    `pagamento`: "cai" (a mensalidade aparece paga depois que a pessoa volta a escrever) ou
    "nao_aparece" (comprovante de um Pix que não caiu). O resto do estado (vínculo, cobranças
    em aberto, mensalidade de quem já é paciente) começa vazio e muda por `ajustar`, que os
    cenários do relógio chamam entre um passo e outro."""

    def __init__(self, persona: dict) -> None:
        self._equipe = carregar_equipe()
        self._persona = persona
        self._fichas = list(persona.get("fichas_no_hamilton") or [])
        self._pagamento = persona.get("pagamento", "cai")
        self._mensalidades: dict[int, dict] = {}
        self._proximo = 90001
        self.vinculo = {"terapeuta_atual": True, "primeira_sessao_realizada": False}
        self.cobrancas_em_aberto: list[dict] = []
        self.mensalidade_do_paciente: dict | None = None
        self._pendencias: dict[str, int] = {}  # chave -> id: abrir de novo devolve a mesma
        self._fechadas: set[int] = set()
        self.turno = 0  # o executor atualiza; o pagamento cai depois do turno do link
        self.diario: list[dict] = []
        self.cliente = HamiltonClient(
            base_url="http://hamilton.laboratorio",
            username="laboratorio",
            password="laboratorio",
            client=httpx.AsyncClient(transport=httpx.MockTransport(self._responder)),
        )

    def ajustar(self, mudancas: dict) -> None:
        """`vinculo` soma ao que há; `cobrancas_em_aberto`, `mensalidade_do_paciente` e
        `pagamento` trocam; `mensalidades` cria as que o estado montado já cita."""
        self.vinculo.update(mudancas.get("vinculo") or {})
        if "cobrancas_em_aberto" in mudancas:
            self.cobrancas_em_aberto = list(mudancas["cobrancas_em_aberto"])
        if "mensalidade_do_paciente" in mudancas:
            self.mensalidade_do_paciente = mudancas["mensalidade_do_paciente"]
        self._pagamento = mudancas.get("pagamento", self._pagamento)
        for pk in mudancas.get("mensalidades") or []:
            self._mensalidades[int(pk)] = {"forma": "pix_mes", "turno": self.turno}

    def _id(self) -> int:
        self._proximo += 1
        return self._proximo

    def _terapeuta(self, numero: str) -> dict | None:
        equipe = self._persona.get("equipe_no_hamilton")
        if not equipe:
            return None
        digitos = re.sub(r"\D", "", numero)
        alvo = re.sub(r"\D", "", str(self._persona["numero"]))
        return equipe if len(digitos) >= 8 and alvo.endswith(digitos[-8:]) else None

    def _contatos(self) -> list[dict]:
        e = self._equipe
        return [
            {
                "terapeuta_id": p["terapeuta_id"],
                "terapeuta": {
                    "nome": p["primeiro_nome"],
                    "whatsapp": e["terapeutas_whatsapp"][p["terapeuta_id"]],
                },
                "supervisor": e["supervisor"],
                "coordenacao": e["coordenacao"],
            }
            for p in e["perfis"]
        ]

    def _rota(
        self, metodo: str, caminho: str, corpo: dict, params
    ) -> tuple[int, object]:
        e = self._equipe
        if (metodo, caminho) == ("POST", "/authentication/token/"):
            return 200, {"access": "laboratorio"}
        if caminho == "/api/v1/terapeutas/por-telefone/":
            achado = self._terapeuta(params.get("telefone", ""))
            return (200, achado) if achado else (404, {})
        if caminho == "/api/v1/pacientes/buscar/":
            return 200, self._fichas
        if caminho == "/api/v1/captacoes/":
            return 200, e["captacoes"]
        if (metodo, caminho) == ("POST", "/api/v1/pacientes/"):
            return 201, {"pk_paciente": self._id(), **corpo}
        if caminho == "/api/v1/sofia2/terapeutas/perfis/":
            return 200, e["perfis"]
        if caminho == "/api/v1/sofia2/horarios-livres/":
            return 200, e["horarios_livres"]
        if caminho == "/api/v1/sofia2/terapeutas/contatos/":
            return 200, self._contatos()
        if m := re.fullmatch(r"/api/v1/sofia2/pacientes/(\d+)/vinculo/", caminho):
            return 200, {"paciente_id": int(m[1]), **self.vinculo}
        if m := re.fullmatch(r"/api/v1/sofia2/pacientes/(\d+)/primeira-sessao/", caminho):
            return 200, {"paciente_id": int(m[1]), **corpo}
        if caminho == "/api/v1/cobranca/tarefas/pix-automatico/":
            return 200, {"criadas": 0}
        if caminho == "/api/v1/cobranca/cobrancas/em-aberto/":
            return 200, self.cobrancas_em_aberto
        if re.fullmatch(r"/api/v1/cobranca/pacientes/\d+/mensalidade/", caminho):
            achada = self.mensalidade_do_paciente
            return (200, achada) if achada else (404, {})
        if (metodo, caminho) == ("POST", "/api/v1/cobranca/mensalidades/"):
            pk = self._id()
            pix = corpo.get("forma") != "cartao"
            self._mensalidades[pk] = {"forma": corpo.get("forma"), "turno": self.turno}
            return 201, {
                "mensalidade": pk,
                "forma": corpo.get("forma"),
                "situacao": "PENDENTE",
                "link": None if pix else f"https://sandbox.asaas.laboratorio/c/{pk}",
                "pix_copia_e_cola": f"00020126LABORATORIO{pk}" if pix else None,
                "pix_imagem": None,
            }
        if m := re.fullmatch(r"/api/v1/cobranca/mensalidades/(\d+)/", caminho):
            mensalidade = self._mensalidades.get(int(m[1]))
            if mensalidade is None:
                return 404, {}
            pago = self._pagamento == "cai" and self.turno > mensalidade["turno"]
            return 200, {
                "mensalidade": int(m[1]),
                "forma": mensalidade["forma"],
                "situacao": "PAGO" if pago else "PENDENTE",
                "pago": pago,
            }
        if (metodo, caminho) == ("POST", "/api/v1/sofia2/pacientes/"):
            return 201, {"paciente_id": self._id()}
        if m := re.fullmatch(r"/api/v1/sofia2/pacientes/(\d+)/marcacao/", caminho):
            perfil = next(
                (p for p in e["perfis"] if p["terapeuta_id"] == corpo.get("terapeuta")),
                {},
            )
            return 201, {
                "paciente_id": int(m[1]),
                "terapeuta_id": corpo.get("terapeuta"),
                "primeiro_nome": perfil.get("primeiro_nome", "Terapeuta"),
                "dia_semana": corpo.get("dia_semana"),
                "hora_inicio": corpo.get("hora_inicio"),
                "dat_primeira_sessao": corpo.get("dat_primeira_sessao"),
            }
        if (metodo, caminho) == ("POST", "/api/v1/sofia2/pendencias/"):
            chave = corpo.get("chave") or uuid.uuid4().hex
            if chave not in self._pendencias:
                self._pendencias[chave] = self._id()
            pk = self._pendencias[chave]
            return 201, {"id": pk, "pendencia_id": pk, **corpo}
        if m := re.fullmatch(r"/api/v1/sofia2/pendencias/(\d+)/fechar/", caminho):
            ja = int(m[1]) in self._fechadas
            self._fechadas.add(int(m[1]))
            return 200, {"ja_estava_fechada": ja}
        if re.fullmatch(r"/api/v1/sofia2/pendencias/\d+/liberar/", caminho):
            return 200, {}
        return 404, {"detail": "rota fora do laboratório"}

    async def _responder(self, request: httpx.Request) -> httpx.Response:
        caminho = request.url.path
        corpo = json.loads(request.content) if request.content else {}
        status, resposta = self._rota(
            request.method, caminho, corpo, dict(request.url.params)
        )
        if caminho != "/authentication/token/":
            self.diario.append(
                {
                    "metodo": request.method,
                    "rota": caminho,
                    "corpo": sem_cpf(corpo),
                    "status": status,
                    **(
                        {"nao_implementada": True}
                        if status == 404 and "detail" in resposta
                        else {}
                    ),
                }
            )
        return httpx.Response(status, json=resposta)


class WhatsAppLab:
    """Troca `whatsapp_client._enviar` (e a subida de mídia) por um registro em memória."""

    def __init__(self, relogio=None) -> None:
        self.enviados: list[dict] = []
        self._relogio = relogio  # com o relógio simulado, cada envio leva o momento dele

    def instalar(self) -> None:
        whatsapp_client._enviar = self._enviar  # type: ignore[assignment]

        async def _subir(conteudo, mime, nome):
            return f"laboratorio-midia-{uuid.uuid4().hex[:8]}"

        whatsapp_client.subir_midia = _subir  # type: ignore[assignment]

    async def _enviar(
        self, payload: dict, descricao: str, sigiloso: bool = False
    ) -> dict:
        wamid = f"laboratorio.{uuid.uuid4().hex[:16]}"
        self.enviados.append(
            {
                **_ler(payload),
                "wamid": wamid,
                "fora_do_laboratorio": not numero_do_laboratorio(payload.get("to")),
                **({"em": self._relogio().isoformat()} if self._relogio else {}),
            }
        )
        return {"messages": [{"id": wamid}]}


def _ler(payload: dict) -> dict:
    """O que a pessoa veria: texto, botões ou lista, ou o nome e as variáveis do modelo."""
    para = payload.get("to")
    tipo = payload.get("type")
    if tipo == "text":
        return {"para": para, "tipo": "texto", "texto": payload["text"]["body"]}
    if tipo == "interactive":
        interativo = payload["interactive"]
        acao = interativo.get("action", {})
        botoes = [b["reply"]["title"] for b in acao.get("buttons", [])]
        linhas = [
            linha["title"]
            for secao in acao.get("sections", [])
            for linha in secao.get("rows", [])
        ]
        return {
            "para": para,
            "tipo": "botoes" if botoes else "lista",
            "texto": interativo.get("body", {}).get("text", ""),
            "botoes": botoes or linhas,
            "ids": [b["reply"]["id"] for b in acao.get("buttons", [])],
        }
    if tipo == "template":
        modelo = payload["template"]
        variaveis = [
            p.get("text")
            for c in modelo.get("components", [])
            for p in c.get("parameters", [])
            if p.get("type") == "text"
        ]
        return {
            "para": para,
            "tipo": "modelo",
            "modelo": modelo.get("name"),
            "variaveis": variaveis,
            "ids": [
                p["payload"]
                for c in modelo.get("components", [])
                for p in c.get("parameters", [])
                if p.get("type") == "payload"
            ],
        }
    return {"para": para, "tipo": tipo or payload.get("status") or "?"}
