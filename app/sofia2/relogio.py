"""Um relógio só: horário de Brasília em tudo, e a janela de envio da Sofia.

Mensagem que a Sofia inicia por modelo da Meta só sai das 9h às 21h; fora disso
espera as 9h. A crise e o chamado de paciente em risco contado pela equipe saem a
qualquer hora (especificação do núcleo, Horário de envio; `relogios.md`).

Os testes simulam o horário trocando `agora` (monkeypatch).
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
ABERTURA = time(9)
FECHAMENTO = time(21)
SEM_HORARIO = frozenset({"crise", "risco"})
# Nome do mês sem depender do locale do servidor (que não é pt_BR).
MESES = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)


def agora() -> datetime:
    return datetime.now(FUSO)


def pode_enviar(motivo: str | None = None, quando: datetime | None = None) -> bool:
    """Das 9h (inclusive) às 21h (exclusive); `crise` e `risco` ignoram a janela."""
    if motivo in SEM_HORARIO:
        return True
    return ABERTURA <= (quando or agora()).astimezone(FUSO).time() < FECHAMENTO


def proximo_envio(motivo: str | None = None, quando: datetime | None = None) -> datetime:
    """O próprio momento, se já pode enviar; senão as 9h seguintes."""
    quando = (quando or agora()).astimezone(FUSO)
    if pode_enviar(motivo, quando):
        return quando
    dia = quando.date() if quando.time() < ABERTURA else quando.date() + timedelta(days=1)
    return datetime.combine(dia, ABERTURA, tzinfo=FUSO)
