"""O relógio simulado do laboratório: a Sofia-2 vive em horas e dias que passam num instante.

`relogio.agora` (e o nome `agora` que vários módulos importam dele) passa a devolver o
momento do laboratório; o que o banco carimba sozinho (`criada_em` das mensagens, `em` dos
eventos) recebe o mesmo momento, para a janela de 24 h e a ordem da conversa baterem; e o
`datetime.now` dos módulos de equipe e escalada que a Sofia-2 usa também. Avançar o relógio
roda, a cada passo, as duas voltas do relógio interno do ar (`agendador.rodar_relogio` e
`mensalidades.rodar_do_dia`), com o Hamilton falso.

Os passos encolhem perto do começo, onde estão os prazos curtos (os 2 min da mensalidade,
os 5 da faixa, os 15 do comprovante, os 40 da retomada), e crescem depois:
1 min na primeira meia hora, 10 min até completar um dia, 1 h dali em diante.
"""

import importlib
import logging
import re
import sys
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import DateTime, event
from sqlalchemy.orm import Mapper

from app.sofia2 import agendador, mensalidades, relogio

PASSOS = (
    (timedelta(minutes=30), timedelta(minutes=1)),
    (timedelta(days=1), timedelta(minutes=10)),
    (None, timedelta(hours=1)),
)
# Os módulos que usam `datetime.now` no caminho da Sofia-2 (pendências, férias, escaladas,
# janela de 24 h). O cliente do Hamilton fica de fora: a validade do token é tempo de verdade.
COM_DATETIME_NOW = (
    "app.sofia2.modo_equipe",
    "app.services.escalation",
    "app.services.ferias",
    "app.services.inicio_contato",
)
_DURACAO = re.compile(r"(\d+)\s*(min|h|d)")
_UNIDADES = {"min": "minutes", "h": "hours", "d": "days"}


def duracao(texto: str) -> timedelta:
    """ "23h", "15min", "2d 3h" → timedelta."""
    partes = _DURACAO.findall(str(texto))
    if not partes or _DURACAO.sub("", str(texto)).strip():
        raise ValueError(f"duração que o laboratório não entende: {texto!r}")
    return sum((timedelta(**{_UNIDADES[u]: int(n)}) for n, u in partes), timedelta())


def momentos(inicio: datetime, fim: datetime):
    """Os instantes em que o relógio dá uma volta, de `inicio` (exclusive) a `fim`."""
    t = inicio
    while t < fim:
        andou = t - inicio
        passo = next(p for limite, p in PASSOS if limite is None or andou < limite)
        t = min(t + passo, fim)
        yield t


class _Erros(logging.Handler):
    """O relógio do ar engole a falha de uma conversa (vai ao log); aqui ela vai ao relatório."""

    def __init__(self, destino: list[str]) -> None:
        super().__init__(logging.ERROR)
        self._destino = destino

    def emit(self, registro: logging.LogRecord) -> None:
        self._destino.append(f"{registro.name}: {registro.getMessage()}")


class RelogioLab:
    def __init__(self, inicio: datetime) -> None:
        self.momento = inicio.astimezone(relogio.FUSO)
        self.erros: list[str] = []
        self.registro_de_erros = _Erros(self.erros)

    def agora(self) -> datetime:
        return self.momento

    def instalar(self, trocar=setattr) -> None:
        """Depois de importados os módulos da Sofia-2 (o executor importa o webhook antes).
        `trocar`: os testes passam o `monkeypatch.setattr`, que desfaz tudo no fim."""
        original = relogio.agora
        for nome, modulo in list(sys.modules.items()):
            if nome.startswith("app.") and getattr(modulo, "agora", None) is original:
                trocar(modulo, "agora", self.agora)

        lab = self

        class DataHoraLab(datetime):
            @classmethod
            def now(cls, tz=None):
                return lab.momento.astimezone(tz) if tz else lab.momento.replace(tzinfo=None)

        for nome in COM_DATETIME_NOW:
            trocar(importlib.import_module(nome), "datetime", DataHoraLab)
        event.listen(Mapper, "before_insert", self.carimbar)
        logging.getLogger("app").addHandler(self.registro_de_erros)

    def carimbar(self, mapper, conexao, alvo) -> None:
        """O que o banco carimbaria com o `now()` dele recebe o momento do laboratório."""
        for coluna in mapper.columns:
            if (
                coluna.server_default is not None
                and isinstance(coluna.type, DateTime)
                and getattr(alvo, coluna.key, None) is None
            ):
                setattr(alvo, coluna.key, self.momento)

    async def avancar(
        self, quanto: timedelta, hamilton, parar: Callable[[], bool] | None = None
    ) -> bool:
        """Anda `quanto`, com as voltas do relógio do ar; True se `parar()` deu verdadeiro
        antes do fim (o relógio fica onde parou)."""
        for t in momentos(self.momento, self.momento + quanto):
            self.momento = t
            await agendador.rodar_relogio(hamilton, t)
            await mensalidades.rodar_do_dia(hamilton, t)
            if parar and parar():
                return True
        return False
