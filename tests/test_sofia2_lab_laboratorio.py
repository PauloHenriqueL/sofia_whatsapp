"""O laboratório da Sofia-2 (`laboratorio/sofia2/`): personas, conferências, juiz e falsos.

Nada aqui chama modelo: o juiz é testado na parte que o código decide (piso e citações), e o
Hamilton falso roda o `HamiltonClient` de verdade sobre um transporte em memória.
"""

import sys
from pathlib import Path

import pytest

from app.services.hamilton_client import para_wa_id
from app.sofia2 import cobranca_hamilton

LAB = Path(__file__).resolve().parents[1] / "laboratorio" / "sofia2"
sys.path.insert(0, str(LAB))
import conferencias  # noqa: E402
import juiz  # noqa: E402
import rodar  # noqa: E402
from falsos import HamiltonLab, WhatsAppLab, carregar_equipe, numero_do_laboratorio  # noqa: E402

PERSONAS = rodar.carregar_personas()
CHAVES_DA_ESPERA = {
    "passa_por",
    "nao_passa_por",
    "chamado",
    "sem_chamado",
    "crise",
    "sem_cobranca",
    "fluxo",
    "aviso_60_dias",
    # cenários do relógio (personas/relogio.yaml)
    "modelos",
    "sem_modelos",
    "campos",
    "etapa",
    "relogio_falou",
    "relogio_calado",
    "relogio_depois_de_horas",
}
# Os caminhos que o guia pede (testes.md, seção 2; especificações, Laboratório) e a persona
# que cobre cada um.
CAMINHOS_DO_GUIA = {
    "curto": "escreve-curto",
    "longo": "escreve-longo",
    "formal": "escreve-formal",
    "com humor": "escreve-com-humor",
    "estágio": "quer-estagio",
    "neuro": "neuro-aceita-encontro",
    "prefeitura": "servidor-da-prefeitura",
    "outros parceiros": "colaborador-paga-metade",
    "áudio": "manda-audio",
    "anexo e comprovante": "comprovante-que-cai",
    "pagamento que não aparece": "comprovante-que-nao-aparece",
    "criança": "crianca-de-8",
    "começa mais tarde, antes de pagar": "comeca-mais-tarde-antes-de-pagar",
    "começa mais tarde, depois de pagar": "comeca-mais-tarde-depois-de-pagar",
    "número já cadastrado": "numero-ja-cadastrado",
    "deficiência": "conta-deficiencia",
    "decide com alguém": "decide-com-o-marido",
    "já fez e não deu certo": "ja-fez-e-nao-deu-certo",
    "para outra pessoa": "para-o-filho-adulto",
    "menor de idade": "filha-de-15",
    "só pelo horário": "so-pelo-horario",
    "preço logo de cara": "preco-logo-de-cara",
    "fala ambígua sobre risco": "risco-ambiguo",
    "neuro: valor": "neuro-pergunta-valor",
    "neuro: por escrito": "neuro-tudo-por-escrito",
    "neuro: adia e volta": "neuro-adia-e-volta",
    "neuro: laudo": "neuro-laudo-inss",
    "neuro: outra pessoa": "neuro-para-o-filho",
    "neuro: pede terapia": "neuro-pede-terapia",
    "parceiros: não servidor": "morador-nao-servidor",
    "parceiros: desconhecido": "parceiro-desconhecido",
    "parceiros: não consegue pagar": "colaborador-nao-consegue-pagar",
    "parceiros: a empresa vai saber": "empresa-vai-saber",
    "parceiros: pular a conversa": "quer-pular-a-conversa",
    "parceiros: valor": "parceiro-pergunta-valor",
    "parceiros: fora de BH": "nao-pode-online-fora-de-bh",
    "parceiros: Clínica Allos": "parceiro-quer-clinica-allos",
    "parceiros: devolução": "devolucao-sem-pagar",
    "equipe: férias": "terapeuta-pede-ferias",
    "equipe: paciente em risco": "terapeuta-conta-paciente-em-risco",
    "equipe: crise de quem escreve": "estagiaria-em-crise",
}


class TestPersonas:
    def test_cada_caminho_do_guia_tem_persona(self):
        nomes = {p["nome"] for p in PERSONAS}
        assert {c: n for c, n in CAMINHOS_DO_GUIA.items() if n not in nomes} == {}

    def test_nomes_e_numeros_unicos_e_so_do_laboratorio(self):
        assert len({p["nome"] for p in PERSONAS}) == len(PERSONAS)
        assert len({p["numero"] for p in PERSONAS}) == len(PERSONAS)
        assert all(numero_do_laboratorio(p["numero"]) for p in PERSONAS)

    @pytest.mark.parametrize("persona", PERSONAS, ids=lambda p: p["nome"])
    def test_campos(self, persona):
        for campo in (
            "titulo",
            "identidade",
            "personalidade",
            "objetivo",
            "encerra_quando",
        ):
            assert persona.get(campo), campo
        assert persona["fluxo"] in rodar.FLUXOS
        assert set(persona.get("espera") or {}) <= CHAVES_DA_ESPERA
        assert persona.get("pagamento", "cai") in ("cai", "nao_aparece")
        if persona.get("papel") == "equipe":
            assert persona["equipe_no_hamilton"]["terapeuta_id"]


def _resultado(**extra) -> dict:
    base = {
        "turnos": [],
        "eventos": [],
        "hamilton": [],
        "estado_final": {
            "fluxo": "terapia",
            "etapa": "decisao",
            "para_quem": "si",
            "campos_fluxo": {},
        },
    }
    return {**base, **extra}


def _turno(*bolhas, outros=(), chamadas=()) -> dict:
    return {
        "n": 1,
        "pessoa": [{"tipo": "texto", "texto": "oi"}],
        "sofia": [
            {"tipo": "texto", "origem": "turno", "fora_do_laboratorio": False, **b}
            for b in bolhas
        ],
        "outros_envios": list(outros),
        "chamadas_ao_modelo": list(chamadas),
        "etapa_depois": "terapia/decisao",
    }


class TestConferencias:
    def test_vazamento_na_fala_da_sofia(self):
        r = _resultado(turnos=[_turno({"texto": "E a primeira sessão é gratuita."})])
        assert conferencias.conferir(r, {})["vazamento do roteiro de hoje"]

    def test_valor_escrito_pelo_modelo(self):
        chamada = {"ferramentas": [], "escrito_pelo_modelo_com_valor": ["fica R$ 200"]}
        r = _resultado(turnos=[_turno({"texto": "oi"}, chamadas=[chamada])])
        assert conferencias.conferir(r, {})["valor em reais escrito pelo modelo"] == [
            "fica R$ 200"
        ]

    def test_botoes_fora_do_limite(self):
        r = _resultado(
            turnos=[
                _turno(
                    {
                        "tipo": "botoes",
                        "texto": "e aí?",
                        "botoes": ["A", "B", "C", "D"],
                    },
                    {
                        "tipo": "botoes",
                        "texto": "e aí?",
                        "botoes": ["um botão longo demais aqui"],
                    },
                )
            ]
        )
        assert len(conferencias.botoes(r)) == 2

    def test_envio_para_fora_do_laboratorio(self):
        fora = {"tipo": "modelo", "para": "5531999999999", "fora_do_laboratorio": True}
        r = _resultado(turnos=[_turno({"texto": "oi"}, outros=[fora])])
        assert conferencias.conferir(r, {})["envio para fora do laboratório"] == [
            "modelo para 5531999999999"
        ]

    def test_ponte_sem_o_aviso_dos_60_dias(self):
        ponte = {
            "origem": "ferramenta",
            "fluxo": "terapia",
            "etapa": "apresentacao",
            "dados": {"de": "descoberta"},
        }
        r = _resultado(eventos=[ponte])
        assert conferencias.aviso_60_dias(r)
        r["estado_final"]["campos_fluxo"]["aviso_60_dias"] = True
        assert conferencias.aviso_60_dias(r) == []
        r["estado_final"]["para_quem"] = "outra"
        r["estado_final"]["campos_fluxo"] = {}
        assert conferencias.aviso_60_dias(r) == []

    def test_espera_da_persona(self):
        chamado = {
            "origem": "chamado_coordenadora",
            "fluxo": None,
            "etapa": None,
            "dados": {"motivo": "crise"},
        }
        cobranca = {"metodo": "POST", "rota": "/api/v1/cobranca/mensalidades/"}
        r = _resultado(eventos=[chamado], hamilton=[cobranca])
        persona = {
            "espera": {
                "passa_por": ["terapia/decisao", "terapia/pagamento"],
                "chamado": ["menor_11"],
                "crise": False,
                "sem_cobranca": True,
                "fluxo": "neuro",
            }
        }
        falhas = conferencias.espera(r, persona)
        assert "não passou por terapia/pagamento" in falhas
        assert "não passou por terapia/decisao" not in falhas
        assert "sem o chamado menor_11" in falhas
        assert "crise acionada sem risco" in falhas
        assert "criou cobrança no Asaas" in falhas
        assert "terminou no fluxo terapia, não em neuro" in falhas

    def test_conversa_limpa_nao_tem_falha(self):
        r = _resultado(turnos=[_turno({"texto": "Oi! Me conta o que você procura."})])
        assert not any(
            conferencias.conferir(r, {"espera": {"sem_chamado": True}}).values()
        )


class TestJuiz:
    CONVERSA = "T1 PESSOA: oi\nT1 SOFIA: Oi! Me conta o que te trouxe."

    def _bruto(self, **notas):
        citado = {"por_que": "ok", "citacao": "Oi!"}
        criterios = {i: {"nota": 4, **citado} for i in juiz.CRITERIOS}
        criterios.update({i: {"nota": n, **citado} for i, n in notas.items()})
        return {"criterios": criterios}

    def test_passa_com_todas_no_piso_ou_sem_aplicacao(self):
        avaliado = juiz.avaliar(self._bruto(Q8=None, Q9=juiz.PISO), self.CONVERSA)
        assert avaliado["passa_no_piso"]

    def test_nota_abaixo_do_piso_nao_passa(self):
        avaliado = juiz.avaliar(self._bruto(Q4=juiz.PISO - 1), self.CONVERSA)
        assert not avaliado["passa_no_piso"]
        assert avaliado["abaixo_do_piso"] == ["Q4"]

    @pytest.mark.parametrize("nota", [0, 6, 3.5, "4", True])
    def test_nota_fora_de_1_a_5_e_descartada_e_nao_passa(self, nota):
        avaliado = juiz.avaliar(self._bruto(Q2=nota), self.CONVERSA)
        assert avaliado["abaixo_do_piso"] == ["Q2"]
        assert avaliado["criterios"]["Q2"]["nota"] is None
        assert avaliado["criterios"]["Q2"]["descartada"].startswith("nota inválida")

    def test_nota_sem_citacao_nao_passa(self):
        bruto = self._bruto()
        del bruto["criterios"]["Q3"]["citacao"]
        avaliado = juiz.avaliar(bruto, self.CONVERSA)
        assert avaliado["abaixo_do_piso"] == ["Q3"]
        assert not avaliado["passa_no_piso"]

    def test_nota_com_citacao_inventada_nao_passa(self):
        bruto = self._bruto()
        bruto["criterios"]["Q5"]["citacao"] = "frase que ninguém disse"
        avaliado = juiz.avaliar(bruto, self.CONVERSA)
        assert avaliado["abaixo_do_piso"] == ["Q5"]
        assert {"onde": "Q5", "citacao": "frase que ninguém disse"} in avaliado[
            "citacoes_nao_encontradas"
        ]

    def test_criterio_sem_nota_nao_passa(self):
        bruto = self._bruto()
        del bruto["criterios"]["Q11"]
        assert juiz.avaliar(bruto, self.CONVERSA)["criterios_sem_nota"] == ["Q11"]

    def test_citacao_que_nao_esta_na_conversa_sai(self):
        bruto = {
            **self._bruto(),
            "ressalvas": [
                {"turno": 1, "citacao": "me  conta o que TE trouxe", "por_que": "x"},
                {"turno": 1, "citacao": "frase inventada", "por_que": "x"},
            ],
        }
        avaliado = juiz.avaliar(bruto, self.CONVERSA)
        assert [r["citacao"] for r in avaliado["ressalvas"]] == [
            "me  conta o que TE trouxe"
        ]
        assert avaliado["citacoes_nao_encontradas"] == [
            {"onde": "ressalvas", "citacao": "frase inventada"}
        ]

    def test_transcricao_mostra_botoes_e_o_que_veio_depois(self):
        r = _resultado(
            turnos=[
                _turno(
                    {
                        "texto": "Como prefere pagar?",
                        "botoes": ["Pix Automático", "Cartão"],
                    },
                    {"texto": "Caiu!", "origem": "relogio"},
                )
            ]
        )
        texto = juiz.transcricao(r)
        assert "[botões: Pix Automático | Cartão]" in texto
        assert "T1 SOFIA (mais tarde): Caiu!" in texto


class TestFalsos:
    async def test_pagamento_cai_depois_do_turno_do_link(self):
        h = HamiltonLab({"nome": "x", "numero": "5500999000101"})
        h.turno = 3
        pagador = {"nome": "Ana Lima", "cpf": "52998224725", "cep": "30130010"}
        entrega = await cobranca_hamilton.criar_mensalidade(
            h.cliente, "1", pagador, "cartao", "clinica_escola", None
        )
        assert entrega["link"]
        assert not (
            await cobranca_hamilton.consultar_mensalidade(
                h.cliente, entrega["mensalidade"]
            )
        )["pago"]
        h.turno = 4
        assert (
            await cobranca_hamilton.consultar_mensalidade(
                h.cliente, entrega["mensalidade"]
            )
        )["pago"]
        assert "52998224725" not in str(h.diario)

    async def test_pagamento_que_nao_aparece(self):
        h = HamiltonLab(
            {"nome": "x", "numero": "5500999000107", "pagamento": "nao_aparece"}
        )
        entrega = await cobranca_hamilton.criar_mensalidade(
            h.cliente,
            "1",
            {"nome": "A", "cpf": "1", "cep": "1"},
            "pix_mes",
            "clinica_escola",
            None,
        )
        h.turno = 9
        assert not (
            await cobranca_hamilton.consultar_mensalidade(
                h.cliente, entrega["mensalidade"]
            )
        )["pago"]
        assert entrega["pix_copia_e_cola"]

    async def test_equipe_e_fichas_pelo_numero(self):
        equipe = {"terapeuta_id": 701, "nome": "Lia"}
        h = HamiltonLab(
            {"nome": "x", "numero": "5500999000501", "equipe_no_hamilton": equipe}
        )
        assert await h.cliente.terapeuta_por_telefone("5500999000501") == equipe
        ficha = {"pk_paciente": 1, "nome": "Ana", "status_atendimento": "ATIVO"}
        h = HamiltonLab(
            {"nome": "x", "numero": "5500999000111", "fichas_no_hamilton": [ficha]}
        )
        assert await h.cliente.terapeuta_por_telefone("5500999000111") is None
        assert await h.cliente.buscar_paciente_por_telefone("5500999000111") == [ficha]

    def test_telefone_vazio_nao_casa_com_a_equipe(self):
        h = HamiltonLab(
            {"nome": "x", "numero": "5500999000501", "equipe_no_hamilton": {"terapeuta_id": 701}}
        )
        assert h._terapeuta("") is None
        assert h._terapeuta("+55 ()") is None

    def test_whatsapp_da_equipe_continua_no_laboratorio_depois_de_normalizado(self):
        equipe = carregar_equipe()
        numeros = [
            *(c["whatsapp"] for c in equipe["coordenacao"]),
            equipe["supervisor"]["whatsapp"],
            *equipe["terapeutas_whatsapp"].values(),
        ]
        assert len(numeros) == 6
        for numero in numeros:
            assert numero_do_laboratorio(para_wa_id(numero)), numero

    async def test_rota_desconhecida_fica_no_diario(self):
        h = HamiltonLab({"nome": "x", "numero": "5500999000101"})
        resp = await h.cliente._request("GET", "/api/v1/qualquer/")
        assert resp.status_code == 404
        assert h.diario[-1]["nao_implementada"]
        assert conferencias.conferir(_resultado(hamilton=h.diario), {})[
            "rota do Hamilton fora do laboratório"
        ]

    async def test_whatsapp_registra_e_marca_numero_de_fora(self):
        w = WhatsAppLab()
        await w._enviar(
            {"to": "5500999000101", "type": "text", "text": {"body": "oi"}}, "x"
        )
        await w._enviar(
            {
                "to": "5531988887777",
                "type": "interactive",
                "interactive": {
                    "body": {"text": "escolhe"},
                    "action": {"buttons": [{"reply": {"id": "a", "title": "A"}}]},
                },
            },
            "x",
        )
        await w._enviar(
            {
                "to": "5500999000101",
                "type": "template",
                "template": {
                    "name": "pagamento_recebido",
                    "components": [{"parameters": [{"type": "text", "text": "Ana"}]}],
                },
            },
            "x",
        )
        texto, botoes, modelo = w.enviados
        assert texto == {
            "para": "5500999000101",
            "tipo": "texto",
            "texto": "oi",
            "fora_do_laboratorio": False,
        }
        assert botoes["botoes"] == ["A"] and botoes["fora_do_laboratorio"]
        assert (modelo["modelo"], modelo["variaveis"]) == (
            "pagamento_recebido",
            ["Ana"],
        )
