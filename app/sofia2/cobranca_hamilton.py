"""Adaptador da cobrança da terapia no Hamilton (`/api/v1/cobranca/`), que fala com o Asaas.

A Sofia guarda a clínica como "clinica_allos"/"clinica_escola" e a faixa como 200, 150 ou
nada (valor cheio); o Hamilton usa "allos"/"escola" e "cheia"/"200"/"150" e recusa valor
fora da lista dele (`cobranca/models.py`, VALORES_PERMITIDOS), que `VALORES` repete.
"""

from app.services.hamilton_client import HamiltonClient, HamiltonError

VALORES = {
    ("clinica_escola", None): 250,
    ("clinica_escola", 200): 200,
    ("clinica_escola", 150): 150,
    ("clinica_allos", None): 500,
}
_CLINICA = {"clinica_allos": "allos", "clinica_escola": "escola"}
_ROTA = "/api/v1/cobranca/mensalidades/"


class DadosRecusados(HamiltonError):
    """O Hamilton recusou os dados (400); `campos` diz quais, sem os valores."""

    def __init__(self, campos: list[str]):
        super().__init__(f"Hamilton recusou: {', '.join(campos)}")
        self.campos = campos


def _campos_recusados(erros, prefixo: str = "") -> list[str]:
    if not isinstance(erros, dict):
        return [prefixo.rstrip(".") or "dados"]
    return [
        campo
        for chave, valor in erros.items()
        for campo in _campos_recusados(valor, f"{prefixo}{chave}.")
    ]


async def criar_mensalidade(
    cliente: HamiltonClient,
    conversa: str,
    pagador: dict,
    forma: str,
    clinica: str,
    faixa: int | None,
    paciente: int | None = None,
) -> dict:
    """Abre a mensalidade (ou devolve a aberta igual) e a entrega: `mensalidade`, `forma`,
    `situacao`, `link` (cartão) ou `pix_copia_e_cola`/`pix_imagem` (Pix).

    `pagador`: nome, cpf (11 dígitos) e cep (8 dígitos); o CPF só passa por aqui.
    """
    resp = await cliente._request(
        "POST",
        _ROTA,
        json={
            "conversa": conversa,
            "pagador": pagador,
            "forma": forma,
            "clinica": _CLINICA[clinica],
            "faixa": str(faixa) if faixa else "cheia",
            "valor": str(VALORES[clinica, faixa]),
            "paciente": paciente,
        },
    )
    if resp.status_code == 400:
        raise DadosRecusados(_campos_recusados(resp.json()))
    if resp.status_code != 201:
        raise HamiltonError(f"Criação da mensalidade falhou ({resp.status_code})")
    return resp.json()


async def consultar_mensalidade(cliente: HamiltonClient, pk: int) -> dict:
    """`mensalidade`, `forma`, `situacao` e `pago` (alguma cobrança dela caiu)."""
    resp = await cliente._request("GET", f"{_ROTA}{pk}/")
    if resp.status_code != 200:
        raise HamiltonError(f"Consulta da mensalidade {pk} falhou ({resp.status_code})")
    return resp.json()
