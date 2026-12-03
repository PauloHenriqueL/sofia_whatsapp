"""O prazo que a Sofia promete ao passar a conversa: segunda a sexta, 8h às 17h
(Thainá, 03/12/2026)."""

from datetime import datetime, timezone

from app.services import escalation


def _bsb(dia, hora):
    """Dezembro de 2026, hora de Brasília (UTC-3)."""
    return datetime(2026, 12, dia, hora + 3, 0, tzinfo=timezone.utc)


def test_dia_util_no_expediente():
    assert escalation.quando_responde(_bsb(3, 14)) == "em pouco tempo"  # quinta, 14h


def test_dia_util_depois_das_17h_e_amanha():
    assert escalation.quando_responde(_bsb(3, 17)) == "amanhã, a partir das 8h"


def test_madrugada_de_dia_util_e_hoje_as_8h():
    assert escalation.quando_responde(_bsb(3, 6)) == "hoje, a partir das 8h"


def test_sexta_a_noite_e_fim_de_semana_e_segunda():
    assert escalation.quando_responde(_bsb(4, 19)) == "na segunda-feira, a partir das 8h"  # sexta
    assert escalation.quando_responde(_bsb(5, 11)) == "na segunda-feira, a partir das 8h"  # sábado
    assert escalation.quando_responde(_bsb(6, 11)) == "na segunda-feira, a partir das 8h"  # domingo


def test_frase_fixa_fora_do_horario_diz_o_horario():
    texto = escalation.escalada_fallback(_bsb(5, 11))
    assert "segunda-feira, a partir das 8h" in texto
    assert escalation.HORARIO_COORDENACAO in texto
    assert escalation.HORARIO_COORDENACAO not in escalation.escalada_fallback(_bsb(3, 14))
