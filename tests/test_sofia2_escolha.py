from datetime import date

from app.sofia2.escolha import (
    CLINICA_ALLOS,
    CLINICA_ESCOLA,
    escolher_horarios,
    faixa_tem_vaga,
    vaga_aberta,
)


def perfil(tid, **tags):
    base = {
        "terapeuta_id": tid,
        "homem_mulher": "F",
        "abordagem": "TCC",
        "atende_presencial": False,
        "atende_clinica_allos": False,
        "nao_atende": [],
        "novato": False,
        "prioridade": False,
        "poucos_horarios": False,
        "pacientes_max": 10,
        "casos_atuais": 6,
        "tags_perfil": [],
    }
    return base | tags


def livres(tid, *slots):
    return {
        "terapeuta_id": tid,
        "primeiro_nome": f"T{tid}",
        "clinica": "Allos",
        "modalidade": "Online",
        "horarios": [
            {"dia_semana": d, "hora_inicio": h, "hora_fim": "23:00"} for d, h in slots
        ],
    }


def ids(opcoes):
    return [(o["dia_semana"], o["hora_inicio"], o["terapeuta_id"]) for o in opcoes]


# Faixas


def test_r200_abre_com_prioridade_e_horario_livre():
    perfis = [perfil(1, prioridade=True, casos_atuais=3)]
    assert faixa_tem_vaga(
        200, perfis, [livres(1, (0, "10:00"))], fila=0, reservas_abertas=0
    )


def test_r200_prioridade_sem_horario_nao_abre():
    perfis = [perfil(1, prioridade=True, casos_atuais=3)]
    assert not faixa_tem_vaga(200, perfis, [livres(1)], fila=0, reservas_abertas=0)
    assert not faixa_tem_vaga(200, perfis, [], fila=0, reservas_abertas=0)


def test_r200_sem_prioridade_nao_abre():
    perfis = [perfil(1, casos_atuais=3)]
    assert not faixa_tem_vaga(
        200, perfis, [livres(1, (0, "10:00"))], fila=0, reservas_abertas=0
    )


def test_r150_pede_prioridade_e_novato():
    horarios = [livres(1, (0, "10:00"))]
    assert not faixa_tem_vaga(
        150, [perfil(1, prioridade=True, casos_atuais=3)], horarios, 0, 0
    )
    assert not faixa_tem_vaga(
        150, [perfil(1, novato=True, casos_atuais=3)], horarios, 0, 0
    )
    assert faixa_tem_vaga(
        150, [perfil(1, prioridade=True, novato=True, casos_atuais=3)], horarios, 0, 0
    )


def test_fila_bloqueia_quem_chega():
    perfis = [perfil(1, prioridade=True, casos_atuais=0)]
    assert not faixa_tem_vaga(
        200, perfis, [livres(1, (0, "10:00"))], fila=1, reservas_abertas=0
    )


def test_reserva_desconta_dos_casos_livres():
    perfis = [perfil(1, prioridade=True, pacientes_max=4, casos_atuais=2)]
    horarios = [livres(1, (0, "10:00"))]
    assert faixa_tem_vaga(200, perfis, horarios, fila=0, reservas_abertas=1)
    assert not faixa_tem_vaga(200, perfis, horarios, fila=0, reservas_abertas=2)


def test_casos_livres_somam_so_terapeutas_da_faixa_com_horario():
    perfis = [
        perfil(1, prioridade=True, pacientes_max=4, casos_atuais=3),
        perfil(2, prioridade=True, pacientes_max=10, casos_atuais=0),
        perfil(3, pacientes_max=10, casos_atuais=0),
        perfil(4, prioridade=True, pacientes_max=None, casos_atuais=0),
    ]
    horarios = [
        livres(1, (0, "10:00")),
        livres(2),
        livres(3, (0, "10:00")),
        livres(4, (1, "10:00")),
    ]
    assert faixa_tem_vaga(200, perfis, horarios, fila=0, reservas_abertas=0)
    assert not faixa_tem_vaga(200, perfis, horarios, fila=0, reservas_abertas=1)


def test_vaga_aberta_so_quando_cobre_a_fila_inteira():
    perfis = [perfil(1, prioridade=True, pacientes_max=6, casos_atuais=3)]
    horarios = [livres(1, (0, "10:00"))]
    assert vaga_aberta(200, perfis, horarios, fila=3, reservas_abertas=0)
    assert not vaga_aberta(200, perfis, horarios, fila=4, reservas_abertas=0)
    assert not vaga_aberta(200, perfis, horarios, fila=3, reservas_abertas=1)
    assert not vaga_aberta(200, perfis, horarios, fila=0, reservas_abertas=0)


# Escolha dos horários


def test_clinica_escola_poe_clinica_allos_por_ultimo():
    perfis = [
        perfil(1, atende_clinica_allos=True, prioridade=True),
        perfil(2, poucos_horarios=True),
    ]
    horarios = [livres(1, (0, "09:00"), (1, "09:00")), livres(2, (4, "20:00"))]
    assert ids(escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA)) == [
        (4, "20:00", 2),
        (0, "09:00", 1),
        (1, "09:00", 1),
    ]


def test_clinica_allos_exige_a_tag():
    perfis = [perfil(1, atende_clinica_allos=True), perfil(2, prioridade=True)]
    horarios = [livres(1, (2, "15:00")), livres(2, (0, "09:00"))]
    assert ids(escolher_horarios(perfis, horarios, clinica=CLINICA_ALLOS)) == [
        (2, "15:00", 1)
    ]


def test_poucos_horarios_por_ultimo_e_prioridade_primeiro():
    perfis = [perfil(1, poucos_horarios=True), perfil(2), perfil(3, prioridade=True)]
    horarios = [
        livres(1, (0, "09:00")),
        livres(2, (1, "09:00")),
        livres(3, (2, "09:00")),
    ]
    assert [
        o["terapeuta_id"]
        for o in escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA)
    ] == [3, 2, 1]


def test_restricao_forte_elimina():
    perfis = [
        perfil(1, homem_mulher="M", prioridade=True),
        perfil(2, nao_atende=["Criança"]),
        perfil(3, atende_presencial=False),
        perfil(4, homem_mulher="F", atende_presencial=True),
    ]
    horarios = [livres(t, (0, f"0{t + 5}:00")) for t in (1, 2, 3, 4)]
    escolha = escolher_horarios(
        perfis,
        horarios,
        clinica=CLINICA_ESCOLA,
        obrigatorio={"homem_mulher": "F", "publico": ["criança"], "presencial": True},
    )
    assert ids(escolha) == [(0, "09:00", 4)]


def test_preferencia_pesa_depois_da_clinica_e_antes_da_disponibilidade():
    perfis = [
        perfil(1, prioridade=True),
        perfil(2, abordagem="Psicanálise", poucos_horarios=True),
        perfil(3, abordagem="Psicanálise", atende_clinica_allos=True, prioridade=True),
    ]
    horarios = [
        livres(1, (0, "09:00")),
        livres(2, (1, "09:00")),
        livres(3, (2, "09:00")),
    ]
    escolha = escolher_horarios(
        perfis,
        horarios,
        clinica=CLINICA_ESCOLA,
        preferencias={"abordagem": "psicanálise"},
    )
    assert [o["terapeuta_id"] for o in escolha] == [2, 1, 3]


def test_desempate_pela_impressao_da_descoberta():
    perfis = [perfil(1), perfil(2)]
    horarios = [livres(1, (0, "09:00")), livres(2, (0, "09:00"), (3, "10:00"))]
    assert ids(escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA)) == [
        (0, "09:00", 1),
        (3, "10:00", 2),
    ]
    assert ids(
        escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA, desempate=[2])
    ) == [(0, "09:00", 2), (3, "10:00", 2)]


def test_nunca_repete_dia_e_hora():
    perfis = [perfil(1, prioridade=True), perfil(2)]
    horarios = [livres(1, (0, "09:00")), livres(2, (0, "09:00"), (0, "10:00"))]
    assert ids(escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA)) == [
        (0, "09:00", 1),
        (0, "10:00", 2),
    ]


def test_limite_de_3():
    horarios = [livres(1, *[(d, "09:00") for d in range(6)])]
    assert len(escolher_horarios([perfil(1)], horarios, clinica=CLINICA_ESCOLA)) == 3
    assert (
        len(escolher_horarios([perfil(1)], horarios, clinica=CLINICA_ESCOLA, limite=5))
        == 5
    )


def test_filtra_pela_disponibilidade_da_pessoa():
    horarios = [livres(1, (0, "08:00"), (0, "13:00"), (0, "19:00"), (2, "13:00"))]
    escolha = escolher_horarios(
        [perfil(1)],
        horarios,
        clinica=CLINICA_ESCOLA,
        disponibilidade={0: ["tarde", "noite"]},
    )
    assert ids(escolha) == [(0, "13:00", 1), (0, "19:00", 1)]


def test_faixa_so_vai_para_terapeutas_com_as_tags():
    perfis = [
        perfil(1, prioridade=True),
        perfil(2, prioridade=True, novato=True),
        perfil(3),
    ]
    horarios = [livres(t, (t, "09:00")) for t in (1, 2, 3)]
    assert [
        o["terapeuta_id"]
        for o in escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA, faixa=200)
    ] == [1, 2]
    assert [
        o["terapeuta_id"]
        for o in escolher_horarios(perfis, horarios, clinica=CLINICA_ESCOLA, faixa=150)
    ] == [2]


def test_a_partir_de_ordena_pela_data_e_da_a_primeira_data():
    horarios = [livres(1, (0, "09:00"), (3, "09:00"))]
    quinta = date(2026, 12, 17)
    escolha = escolher_horarios(
        [perfil(1)], horarios, clinica=CLINICA_ESCOLA, a_partir_de=quinta
    )
    assert [(o["dia_semana"], o["primeira_data"]) for o in escolha] == [
        (3, quinta),
        (0, date(2026, 12, 21)),
    ]


def test_nada_serve_lista_vazia():
    perfis = [perfil(1, homem_mulher="M")]
    assert (
        escolher_horarios(
            perfis,
            [livres(1, (0, "09:00"))],
            clinica=CLINICA_ESCOLA,
            obrigatorio={"homem_mulher": "F"},
        )
        == []
    )
    assert escolher_horarios(perfis, [], clinica=CLINICA_ESCOLA) == []
    assert (
        escolher_horarios(perfis, [livres(9, (0, "09:00"))], clinica=CLINICA_ESCOLA)
        == []
    )
