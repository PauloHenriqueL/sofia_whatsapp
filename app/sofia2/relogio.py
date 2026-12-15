"""Um relógio só: horário de Brasília em tudo, e a janela de envio da Sofia.

Mensagem que a Sofia inicia por modelo da Meta só sai das 9h às 21h (horas do painel,
`envio_abertura_hora`/`envio_fechamento_hora`); fora disso espera a abertura. A crise e o chamado de paciente em risco contado pela equipe saem a
qualquer hora (especificação do núcleo, Horário de envio; `relogios.md`).

Os testes simulam o horário trocando `agora` (monkeypatch).
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.services import config_negocio

FUSO = ZoneInfo("America/Sao_Paulo")
SEM_HORARIO = frozenset({"crise", "risco"})
# Nome do mês sem depender do locale do servidor (que não é pt_BR).
MESES = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)


def agora() -> datetime:
    return datetime.now(FUSO)


def _abertura() -> time:
    return time(config_negocio.valor("envio_abertura_hora"))


def pode_enviar(motivo: str | None = None, quando: datetime | None = None) -> bool:
    """Da abertura (inclusive) ao fechamento (exclusive); `crise` e `risco` ignoram a janela."""
    if motivo in SEM_HORARIO:
        return True
    fechamento = time(config_negocio.valor("envio_fechamento_hora"))
    return _abertura() <= (quando or agora()).astimezone(FUSO).time() < fechamento


def proximo_envio(motivo: str | None = None, quando: datetime | None = None) -> datetime:
    """O próprio momento, se já pode enviar; senão a abertura seguinte."""
    quando = (quando or agora()).astimezone(FUSO)
    if pode_enviar(motivo, quando):
        return quando
    abertura = _abertura()
    dia = quando.date() if quando.time() < abertura else quando.date() + timedelta(days=1)
    return datetime.combine(dia, abertura, tzinfo=FUSO)
