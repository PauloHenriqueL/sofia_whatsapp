from datetime import datetime, timezone

import pytest

from app.sofia2 import relogio
from app.sofia2.relogio import FUSO, pode_enviar, proximo_envio


def em(hora: int, minuto: int = 0, dia: int = 10) -> datetime:
    return datetime(2026, 12, dia, hora, minuto, tzinfo=FUSO)


def test_agora_e_de_sao_paulo():
    assert relogio.agora().utcoffset().total_seconds() == -3 * 3600


@pytest.mark.parametrize("hora,minuto", [(9, 0), (12, 30), (20, 59)])
def test_pode_enviar_dentro_da_janela(hora, minuto):
    assert pode_enviar(quando=em(hora, minuto))


@pytest.mark.parametrize("hora,minuto", [(0, 0), (8, 59), (21, 0), (23, 30)])
def test_nao_pode_enviar_fora_da_janela(hora, minuto):
    assert not pode_enviar(quando=em(hora, minuto))


@pytest.mark.parametrize("motivo", ["crise", "risco"])
def test_crise_e_risco_saem_a_qualquer_hora(motivo):
    assert pode_enviar(motivo, em(3))
    assert proximo_envio(motivo, em(23)) == em(23)


def test_outro_motivo_respeita_a_janela():
    assert not pode_enviar("lembrete", em(22))


def test_a_hora_vale_em_sao_paulo_nao_em_utc():
    # 23h30 UTC = 20h30 em São Paulo: ainda dentro da janela.
    assert pode_enviar(quando=datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc))
    # 00h30 UTC = 21h30 do dia anterior em São Paulo: fora.
    assert not pode_enviar(quando=datetime(2026, 12, 11, 0, 30, tzinfo=timezone.utc))


def test_proximo_envio_dentro_da_janela_e_agora():
    assert proximo_envio(quando=em(10, 15)) == em(10, 15)


def test_proximo_envio_de_madrugada_e_as_9h_do_mesmo_dia():
    assert proximo_envio(quando=em(5)) == em(9)


def test_proximo_envio_de_noite_e_as_9h_do_dia_seguinte():
    assert proximo_envio(quando=em(21, 0)) == em(9, dia=11)


def test_proximo_envio_na_virada_do_mes():
    noite = datetime(2026, 12, 31, 22, tzinfo=FUSO)
    assert proximo_envio(quando=noite) == datetime(2027, 1, 1, 9, tzinfo=FUSO)


def test_sem_horario_usa_o_relogio_que_os_testes_simulam(monkeypatch):
    monkeypatch.setattr(relogio, "agora", lambda: em(22))
    assert not pode_enviar()
    assert proximo_envio() == em(9, dia=11)
