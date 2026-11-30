"""O prazo que a Sofia promete ao passar a conversa depende da hora."""

from datetime import datetime, timezone

from app.services import escalation


def test_em_horario_de_atendimento_e_pouco_tempo():
    # segunda, 30/11/2026, 14h de Brasília (17h UTC)
    assert escalation.quando_responde(datetime(2026, 11, 30, 17, 0, tzinfo=timezone.utc)) == "em pouco tempo"


def test_domingo_a_noite_nao_promete_pouco_tempo():
    # domingo, 29/11/2026, 22h de Brasília (01h UTC de segunda)
    prazo = escalation.quando_responde(datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc))
    assert "pouco tempo" not in prazo
    assert "dia útil" in prazo


def test_dia_util_depois_das_18h_tambem_nao():
    # segunda, 30/11/2026, 19h de Brasília (22h UTC)
    assert "pouco tempo" not in escalation.quando_responde(datetime(2026, 11, 30, 22, 0, tzinfo=timezone.utc))
