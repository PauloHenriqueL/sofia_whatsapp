"""O relógio simulado do laboratório (`laboratorio/sofia2/relogio_lab.py`) e os cenários de
aceitação que andam horas e dias (`personas/relogio.yaml`, `conversa.py`).

Nada aqui chama modelo nem roda um cenário inteiro: o relógio é testado no que troca e na
ordem das voltas; os cenários, no formato e nas conferências; o Hamilton e o WhatsApp
falsos, nas rotas e nos botões que os cenários usam.
"""

import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Mapper

from app.services import escalation, whatsapp_client
from app.services.hamilton_client import para_wa_id
from app.sofia2 import objecoes, relogio
from app.sofia2.modelos import EstadoConversa

LAB = Path(__file__).resolve().parents[1] / "laboratorio" / "sofia2"
sys.path.insert(0, str(LAB))
import conferencias  # noqa: E402
import conversa  # noqa: E402
import juiz  # noqa: E402
import relogio_lab  # noqa: E402
import rodar  # noqa: E402
from falsos import HamiltonLab, WhatsAppLab, carregar_equipe  # noqa: E402

INICIO = datetime(2026, 12, 14, 10, 0, tzinfo=relogio.FUSO)  # uma segunda-feira
CENARIOS = rodar.carregar_personas(["relogio"])
PASSOS = {"pessoa", "diz", "avanca", "ate_a_sofia_falar", "equipe", "hamilton"}
QUEM = {"pessoa", "terapeuta", "supervisor", "coordenacao"}


@pytest.fixture
def lab(monkeypatch):
    """O relógio instalado com o monkeypatch: tudo volta ao fim do teste."""
    r = relogio_lab.RelogioLab(INICIO)
    r.instalar(monkeypatch.setattr)
    yield r
    event.remove(Mapper, "before_insert", r.carimbar)
    logging.getLogger("app").removeHandler(r.registro_de_erros)


class TestDuracaoEMomentos:
    @pytest.mark.parametrize(
        ("texto", "esperado"),
        [
            ("23h", timedelta(hours=23)),
            ("15min", timedelta(minutes=15)),
            ("3d 1h", timedelta(days=3, hours=1)),
        ],
    )
    def test_duracao(self, texto, esperado):
        assert relogio_lab.duracao(texto) == esperado

    @pytest.mark.parametrize("texto", ["", "amanhã", "2 semanas", "1h e pouco"])
    def test_duracao_que_nao_entende_falha(self, texto):
        with pytest.raises(ValueError):
            relogio_lab.duracao(texto)

    def test_passos_curtos_no_comeco_e_longos_depois(self):
        voltas = list(relogio_lab.momentos(INICIO, INICIO + timedelta(days=2)))
        passos = [b - a for a, b in zip([INICIO, *voltas], voltas, strict=False)]
        assert passos[:30] == [timedelta(minutes=1)] * 30
        assert set(passos[30:30 + 141]) == {timedelta(minutes=10)}
        assert set(passos[-24:]) == {timedelta(hours=1)}
        assert voltas[-1] == INICIO + timedelta(days=2)

    def test_os_prazos_curtos_caem_no_minuto(self):
        voltas = set(relogio_lab.momentos(INICIO, INICIO + timedelta(minutes=20)))
        for prazo in (2, 5, 15):
            assert INICIO + timedelta(minutes=prazo) in voltas

    def test_sem_tempo_nao_ha_volta(self):
        assert list(relogio_lab.momentos(INICIO, INICIO)) == []


class TestRelogioInstalado:
    def test_agora_dos_modulos_e_o_do_laboratorio(self, lab):
        assert relogio.agora() == INICIO
        assert objecoes.agora() == INICIO  # importou o nome `agora` de relogio
        lab.momento = INICIO.replace(hour=23)
        assert not relogio.pode_enviar()
        assert relogio.pode_enviar("crise")

    def test_datetime_now_das_escaladas_e_o_do_laboratorio(self, lab):
        from datetime import timezone

        assert escalation.datetime.now(timezone.utc) == INICIO
        assert escalation.datetime.fromisoformat("2026-01-01T00:00") == datetime(2026, 1, 1)

    def test_carimbo_do_banco_e_o_do_laboratorio(self, lab):
        from app.models import Mensagem

        mapper = Mensagem.__mapper__
        mensagem = Mensagem(conversa_id=1, direcao="recebida", tipo="texto", texto="oi")
        lab.carimbar(mapper, None, mensagem)
        assert mensagem.criada_em == INICIO
        ja_tinha = Mensagem(conversa_id=1, direcao="recebida", criada_em=datetime(2020, 1, 1))
        lab.carimbar(mapper, None, ja_tinha)
        assert ja_tinha.criada_em == datetime(2020, 1, 1)

    def test_erro_engolido_pelo_relogio_do_ar_fica_registrado(self, lab):
        logging.getLogger("app.sofia2.agendador").error("conversa %s falhou (%s)", 7, "KeyError")
        assert lab.erros == ["app.sofia2.agendador: conversa 7 falhou (KeyError)"]

    async def test_avancar_roda_as_duas_voltas_em_cada_momento(self, monkeypatch):
        voltas = []

        async def rodar_relogio(hamilton, agora):
            voltas.append(("agendador", agora))

        async def rodar_do_dia(hamilton, agora):
            voltas.append(("mensalidades", agora))

        monkeypatch.setattr(relogio_lab.agendador, "rodar_relogio", rodar_relogio)
        monkeypatch.setattr(relogio_lab.mensalidades, "rodar_do_dia", rodar_do_dia)
        r = relogio_lab.RelogioLab(INICIO)
        assert not await r.avancar(timedelta(minutes=3), "hamilton")
        um = timedelta(minutes=1)
        assert voltas == [
            (nome, INICIO + um * i) for i in (1, 2, 3) for nome in ("agendador", "mensalidades")
        ]
        assert r.agora() == INICIO + 3 * um

    async def test_avancar_para_quando_pedido(self, monkeypatch):
        async def nada(hamilton, agora):
            return None

        monkeypatch.setattr(relogio_lab.agendador, "rodar_relogio", nada)
        monkeypatch.setattr(relogio_lab.mensalidades, "rodar_do_dia", nada)
        r = relogio_lab.RelogioLab(INICIO)
        alvo = INICIO + timedelta(hours=5)
        assert await r.avancar(timedelta(days=2), None, lambda: r.agora() >= alvo)
        assert alvo <= r.agora() < alvo + timedelta(minutes=10)


class TestEstadoMontado:
    def test_marcas_de_dia_e_de_conversa(self):
        valor = {
            "data_descoberta": "@-60d",
            "hoje": "@+0d",
            "lista": [{"conversa": "@conversa", "vencimento": "@+7d"}],
            "texto": "@ não é marca",
            "numero": 3,
        }
        assert conversa.resolver_marcas(valor, INICIO, 42) == {
            "data_descoberta": "2026-10-15",
            "hoje": "2026-12-14",
            "lista": [{"conversa": "42", "vencimento": "2026-12-21"}],
            "texto": "@ não é marca",
            "numero": 3,
        }

    def test_monta_o_estado(self):
        estado = EstadoConversa(conversa_id=1, campos_fluxo={}, pendencias=[], notas=[])
        conversa.montar_estado(
            estado, {"fluxo": "terapia", "etapa": "marcado", "campos_fluxo": {"a": 1}}
        )
        assert (estado.fluxo, estado.etapa, estado.campos_fluxo) == ("terapia", "marcado", {"a": 1})

    @pytest.mark.parametrize("campo", ["nao_existe", "id", "conversa_id"])
    def test_campo_que_nao_e_do_estado_falha(self, campo):
        estado = EstadoConversa(conversa_id=1)
        with pytest.raises(ValueError):
            conversa.montar_estado(estado, {campo: 1})

    def test_quem_e_quem_vem_da_marcacao(self):
        equipe = carregar_equipe()
        persona = {"estado_inicial": {"campos_fluxo": {"marcacao": {"terapeuta_id": 702}}}}
        numeros = conversa._numeros(persona, equipe, "5500999000605")
        assert numeros["terapeuta"] == para_wa_id(equipe["terapeutas_whatsapp"][702])
        assert numeros["pessoa"] == "5500999000605"
        assert conversa._numeros({"terapeuta_id": 703}, equipe, "x")["terapeuta"].endswith("703")


class TestCenarios:
    COBERTURA = {
        "lembrete das 23 h": "lembrete-das-23h",
        "lembrete que cairia de madrugada": "lembrete-de-madrugada",
        "15 min do comprovante (não caiu)": "comprovante-15-min-nao-aparece",
        "15 min do comprovante (caiu)": "comprovante-15-min-cai",
        "\"paguei\" por escrito": "paguei-por-escrito",
        "anexo fora do pagamento": "anexo-fora-do-pagamento",
        "confirmação terapeuta → supervisor → coordenação": "confirmacao-sobe-ate-a-coordenacao",
        "confirmação pelo Hamilton": "confirmacao-pelo-hamilton",
        "confirmação remarcada": "confirmacao-remarcada-pelo-terapeuta",
        "contato pós-sessão": "confirmacao-sobe-ate-a-coordenacao",
        "contato dos 60 dias": "contato-dos-60-dias",
        "volta depois dos 60 dias": "volta-depois-dos-60-dias",
        "Pix do mês": "pix-do-mes",
        "V+7": "mensalidade-em-aberto-v-mais-7",
    }

    def test_cada_relogio_pedido_tem_cenario(self):
        nomes = {c["nome"] for c in CENARIOS}
        assert {k: v for k, v in self.COBERTURA.items() if v not in nomes} == {}

    @pytest.mark.parametrize("cenario", CENARIOS, ids=lambda c: c["nome"])
    def test_formato(self, cenario):
        assert cenario["passos"]
        for passo in cenario["passos"]:
            assert len(passo) == 1
            ((chave, valor),) = passo.items()
            assert chave in PASSOS
            if chave in ("avanca", "ate_a_sofia_falar"):
                relogio_lab.duracao(valor)
            if chave == "equipe":
                assert valor["quem"] in QUEM - {"pessoa"}
                assert ("toca" in valor) != ("diz" in valor)
        datetime.fromisoformat(cenario["comeca_em"])
        conversa.montar_estado(
            EstadoConversa(conversa_id=1),
            conversa.resolver_marcas(cenario.get("estado_inicial") or {}, INICIO, 1),
        )
        for m in (cenario.get("espera") or {}).get("modelos", []):
            assert m["para"] in QUEM

    def test_comprovantes_vao_como_arquivo(self):
        por_nome = {c["nome"]: c for c in CENARIOS}
        for nome in ("comprovante-15-min-nao-aparece", "comprovante-15-min-cai", "anexo-fora-do-pagamento"):
            falas = [p["diz"] for p in por_nome[nome]["passos"] if "diz" in p]
            assert any(conversa._como_recebida(f, [])[0] == "image" for f in falas), nome

    def test_botao_tocado_existe_no_texto_fixo(self):
        from app.sofia2.textos import textos

        botoes = {b for t in textos().values() for b in t.botoes}
        tocados = {
            p["equipe"]["toca"]
            for c in CENARIOS
            for p in c["passos"]
            if "toca" in (p.get("equipe") or {})
        }
        assert tocados <= botoes


def _envio(**campos) -> dict:
    return {"tipo": "texto", "origem": "relogio", "fora_do_laboratorio": False, **campos}


def _resultado(turnos, **extra) -> dict:
    return {
        "turnos": turnos,
        "eventos": [],
        "hamilton": [],
        "numeros": {"pessoa": "P", "terapeuta": "T", "supervisor": "S", "coordenacao": "C"},
        "estado_final": {"fluxo": "terapia", "etapa": "pos_sessao", "campos_fluxo": {"x": 1}},
        **extra,
    }


def _turno(n, passo, sofia=(), outros=(), pessoa=(), falou_em=None, em="2026-12-15T10:00:00-03:00"):
    return {
        "n": n,
        "passo": passo,
        "em": em,
        "pessoa": list(pessoa),
        **({"falou_em": falou_em} if falou_em else {}),
        "sofia": list(sofia),
        "outros_envios": list(outros),
        "chamadas_ao_modelo": [],
    }


class TestConferenciasDoRelogio:
    def test_modelos_e_destinatarios(self):
        r = _resultado(
            [
                _turno(
                    1,
                    "avanca: 3h",
                    sofia=[_envio(tipo="modelo", modelo="pos_primeira_sessao", para="P", em="x")],
                    outros=[_envio(tipo="modelo", modelo="confirmacao_primeira_sessao", para="T", em="x")],
                )
            ]
        )
        persona = {
            "espera": {
                "modelos": [
                    {"modelo": "confirmacao_primeira_sessao", "para": "terapeuta"},
                    {"modelo": "confirmacao_primeira_sessao", "para": "supervisor"},
                    {"modelo": "pos_primeira_sessao", "para": "pessoa"},
                ],
                "sem_modelos": ["pix_do_mes", "pos_primeira_sessao"],
                "campos": {"x": "*", "y": "*", "z": 2},
                "etapa": "terapia/sessenta",
            }
        }
        assert conferencias.espera_do_relogio(r, persona) == [
            "o modelo confirmacao_primeira_sessao não saiu para supervisor",
            "saiu o modelo pos_primeira_sessao",
            "campo y: None, esperado '*'",
            "campo z: None, esperado 2",
            "terminou em terapia/pos_sessao, não em terapia/sessenta",
        ]

    def test_lembrete_antes_das_23h_falha_e_depois_passa(self):
        falou = "2026-12-14T10:00:00-03:00"
        cedo = _resultado(
            [
                _turno(1, "turno 1", pessoa=[{"tipo": "texto", "texto": "oi"}], falou_em=falou),
                _turno(2, "ate_a_sofia_falar: 26h", sofia=[_envio(texto="E aí?", para="P", em="2026-12-15T08:00:00-03:00")]),
            ]
        )
        persona = {"espera": {"relogio_falou": True, "relogio_depois_de_horas": 23}}
        assert conferencias.espera_do_relogio(cedo, persona) == [
            "o relógio escreveu 22.0 h depois da última mensagem, antes de 23 h"
        ]
        cedo["turnos"][1]["sofia"][0]["em"] = "2026-12-15T09:10:00-03:00"
        assert conferencias.espera_do_relogio(cedo, persona) == []

    def test_fala_da_sofia_no_turno_nao_e_do_relogio(self):
        r = _resultado([_turno(1, "turno 1", pessoa=[{"tipo": "texto", "texto": "oi"}], sofia=[_envio(origem="relogio", para="P", em="x")])])
        assert conferencias.espera_do_relogio(r, {"espera": {"relogio_falou": True}}) == [
            "o relógio não escreveu à pessoa"
        ]
        assert conferencias.espera_do_relogio(r, {"espera": {"relogio_calado": True}}) == []

    def test_modelo_fora_do_horario(self):
        noite = _envio(tipo="modelo", modelo="pix_do_mes", para="P", em="2026-12-14T22:00", fora_da_janela=True)
        r = _resultado([_turno(1, "avanca: 1d", sofia=[noite])])
        assert conferencias.modelos_fora_do_horario(r) == ["pix_do_mes para P em 2026-12-14T22:00"]
        r["eventos"] = [{"origem": "chamado_coordenadora", "dados": {"motivo": "crise"}}]
        assert conferencias.modelos_fora_do_horario(r) == []

    def test_passo_que_falhou_e_erro_do_relogio_entram_no_relatorio(self):
        r = _resultado([], passos_com_falha=["equipe: nenhum botão"], erros_do_relogio=["app: x"])
        falhas = conferencias.conferir(r, {})
        assert falhas["passo do cenário"] == ["equipe: nenhum botão"]
        assert falhas["erro engolido pelo relógio"] == ["app: x"]

    def test_transcricao_mostra_o_tempo_a_equipe_e_o_texto_do_modelo(self):
        r = _resultado(
            [
                _turno(1, "avanca: 3h", em="2026-12-16T17:00:00-03:00",
                       sofia=[_envio(tipo="modelo", modelo="pos_primeira_sessao", variaveis=["Bruno"], texto="Oi, Bruno!", para="P")]),
                {**_turno(2, "equipe: ..."), "equipe": {"quem": "coordenacao", "texto": "Aconteceu"}},
            ]
        )
        texto = juiz.transcricao(r)
        assert "T1 [o tempo passa (avanca: 3h): 2026-12-16 17:00]" in texto
        assert "T1 SOFIA (mais tarde): [modelo da Meta pos_primeira_sessao] Oi, Bruno!" in texto
        assert "T2 EQUIPE (coordenacao): Aconteceu" in texto


class TestFalsosDoRelogio:
    async def test_vinculo_cobrancas_e_mensalidade_mudam_por_ajustar(self):
        h = HamiltonLab({"nome": "x", "numero": "5500999000610"})
        assert (await h.cliente._ler_sofia2("pacientes/9/vinculo/"))["primeira_sessao_realizada"] is False
        h.ajustar({"vinculo": {"primeira_sessao_realizada": True}})
        vinculo = await h.cliente._ler_sofia2("pacientes/9/vinculo/")
        assert vinculo["primeira_sessao_realizada"] and vinculo["terapeuta_atual"]
        assert (await h.cliente._request("GET", "/api/v1/cobranca/pacientes/9/mensalidade/")).status_code == 404
        cobranca = {"cobranca": "pay_1", "forma": "pix_mes", "vencimento": "2026-12-10"}
        h.ajustar({"cobrancas_em_aberto": [cobranca], "mensalidade_do_paciente": {"cobranca": None}})
        resp = await h.cliente._request("GET", "/api/v1/cobranca/cobrancas/em-aberto/")
        assert resp.json() == [cobranca]
        resp = await h.cliente._request("POST", "/api/v1/cobranca/tarefas/pix-automatico/")
        assert resp.json() == {"criadas": 0}
        assert (await h.cliente._request("GET", "/api/v1/cobranca/pacientes/9/mensalidade/")).json() == {"cobranca": None}

    async def test_mensalidade_do_estado_montado_e_pagamento_que_passa_a_cair(self):
        from app.sofia2 import cobranca_hamilton

        h = HamiltonLab({"nome": "x", "numero": "5500999000603", "pagamento": "nao_aparece"})
        h.ajustar({"mensalidades": [95001]})
        h.turno = 1
        assert not (await cobranca_hamilton.consultar_mensalidade(h.cliente, 95001))["pago"]
        h.ajustar({"pagamento": "cai"})
        assert (await cobranca_hamilton.consultar_mensalidade(h.cliente, 95001))["pago"]

    async def test_pendencia_reaberta_e_fechada_duas_vezes(self):
        from app.sofia2 import modo_equipe

        h = HamiltonLab({"nome": "x", "numero": "5500999000605"})
        corpo = {"chave": "confirmacao:1:x", "tipo": "t", "quem": "terapeuta"}
        primeira = (await modo_equipe.abrir_pendencia(h.cliente, corpo))["pendencia_id"]
        assert (await modo_equipe.abrir_pendencia(h.cliente, corpo))["pendencia_id"] == primeira
        assert not await modo_equipe.fechar_pendencia(h.cliente, primeira, "ok")
        assert await modo_equipe.fechar_pendencia(h.cliente, primeira, "ok")
        await modo_equipe.liberar_pendencia(h.cliente, primeira)

    async def test_modelo_com_botoes_guarda_os_payloads_e_o_momento(self, monkeypatch):
        w = WhatsAppLab(lambda: INICIO)
        monkeypatch.setattr(whatsapp_client, "_enviar", w._enviar)
        await whatsapp_client.enviar_template(
            "5500900000701", "confirmacao_primeira_sessao", ["Lia"],
            botoes=["pend:9:Aconteceu", "pend:9:Foi remarcada"],
        )
        (envio,) = w.enviados
        assert envio["ids"] == ["pend:9:Aconteceu", "pend:9:Foi remarcada"]
        assert envio["em"] == INICIO.isoformat()
        assert envio["wamid"].startswith("laboratorio.")


class TestBotaoDaEquipe:
    def _sessao(self, enviados):
        whatsapp = SimpleNamespace(enviados=enviados)
        return conversa.Sessao(
            None, SimpleNamespace(numero_whatsapp="P"), None, (None, whatsapp), None, None, None, {}
        )

    def test_modelo_pelo_fim_do_payload_e_texto_pelo_titulo(self):
        sessao = self._sessao(
            [
                {"para": "T", "tipo": "modelo", "ids": ["pend:9:Aconteceu", "pend:9:Foi remarcada"]},
                {"para": "T", "tipo": "botoes", "botoes": ["Tô ciente", "Já foi pago"], "ids": ["pend:12:Tô ciente", "pend:12:Já foi pago"]},
                {"para": "S", "tipo": "modelo", "ids": ["pend:9:Aconteceu"]},
            ]
        )
        assert sessao._codigo_do_botao("T", "Foi remarcada") == "pend:9:Foi remarcada"
        assert sessao._codigo_do_botao("T", "Já foi pago") == "pend:12:Já foi pago"
        assert sessao._codigo_do_botao("C", "Aconteceu") is None
