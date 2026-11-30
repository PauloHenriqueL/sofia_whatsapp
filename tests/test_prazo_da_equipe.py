"""O prazo que a Sofia promete ao passar a conversa depende da hora, não do dia."""

from datetime import datetime, timezone

from app.services import escalation


def test_de_dia_e_pouco_tempo_inclusive_no_domingo():
    # domingo, 29/11/2026, 14h de Brasília (17h UTC)
    assert escalation.quando_responde(datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc)) == "em pouco tempo"


def test_de_noite_nao_promete_pouco_tempo():
    # 22h de Brasília (01h UTC do dia seguinte)
    prazo = escalation.quando_responde(datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc))
    assert "pouco tempo" not in prazo
    assert "dia útil" not in prazo
