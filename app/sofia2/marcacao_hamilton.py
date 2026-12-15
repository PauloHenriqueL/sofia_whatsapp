"""Adaptador da marcação da 1ª sessão no Hamilton (`/api/v1/sofia2/pacientes/…`).

`cadastrar` cria (ou atualiza) o paciente da mensalidade paga; `marcar` reserva o horário,
grava o vínculo e a data da 1ª sessão. Repetir os dois devolve o que já existe (200);
horário que deixou de estar livre volta 409.
"""

from app.services.hamilton_client import HamiltonClient, HamiltonError


class HorarioOcupado(HamiltonError):
    """409: o horário não está mais livre (ou o paciente já tem terapeuta)."""


async def cadastrar(cliente: HamiltonClient, dados: dict) -> int:
    """`dados`: mensalidade (id no Hamilton), nome, telefone e, opcionais, os do
    `CadastroSerializer` do Hamilton. Devolve o id do paciente."""
    resp = await cliente._request("POST", "/api/v1/sofia2/pacientes/", json=dados)
    if resp.status_code not in (200, 201):
        raise HamiltonError(f"Cadastro do paciente falhou ({resp.status_code}): {resp.text[:200]}")
    return resp.json()["paciente_id"]


async def marcar(cliente: HamiltonClient, paciente_id: int, opcao: dict) -> dict:
    """`opcao` como em `escolha.escolher_horarios` (com `primeira_data` em ISO). Devolve
    `paciente_id`, `terapeuta_id`, `primeiro_nome`, `dia_semana`, `hora_inicio` e
    `dat_primeira_sessao`."""
    resp = await cliente._request(
        "POST",
        f"/api/v1/sofia2/pacientes/{paciente_id}/marcacao/",
        json={
            "terapeuta": opcao["terapeuta_id"],
            "dia_semana": opcao["dia_semana"],
            "hora_inicio": opcao["hora_inicio"],
            "dat_primeira_sessao": opcao["primeira_data"],
        },
    )
    if resp.status_code == 409:
        raise HorarioOcupado(resp.json().get("detail", "horário ocupado"))
    if resp.status_code not in (200, 201):
        raise HamiltonError(f"Marcação falhou ({resp.status_code}): {resp.text[:200]}")
    return resp.json()
