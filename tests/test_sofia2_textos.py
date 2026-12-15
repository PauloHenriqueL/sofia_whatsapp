import re

import pytest

from app.sofia2.textos import (
    SUBSTITUTO_DE_PRECO,
    TextoInvalido,
    arquivos_de_textos,
    carregar_fatos,
    carregar_prompts,
    carregar_textos,
)


def pacote_ficticio(
    tmp_path, textos: str = "", fatos: str = "## Fatos\n\n1. x\n", prompts=None
):
    (tmp_path / "nucleo" / "prompts").mkdir(parents=True)
    (tmp_path / "fluxos" / "f" / "prompts").mkdir(parents=True)
    (tmp_path / "nucleo" / "textos-fixos.md").write_text(
        "# Núcleo\n\n" + textos, encoding="utf-8"
    )
    (tmp_path / "fluxos" / "f" / "textos-fixos.md").write_text(
        "# F\n", encoding="utf-8"
    )
    (tmp_path / "nucleo" / "fatos-da-allos.md").write_text(fatos, encoding="utf-8")
    for caminho, conteudo in (prompts or {}).items():
        (tmp_path / caminho).write_text(conteudo, encoding="utf-8")
    return tmp_path


def test_nenhum_nome_do_pacote_se_perde():
    esperados = set()
    for arquivo in arquivos_de_textos():
        for linha in arquivo.read_text(encoding="utf-8").splitlines():
            if re.match(r"^#{2,4} `", linha):
                esperados |= set(re.findall(r"`([^`]+)`", linha.split(" · ")[0]))
    carregados = carregar_textos()
    assert esperados
    assert esperados == set(carregados)


def test_textos_do_pacote_seguem_as_regras():
    for texto in carregar_textos().values():
        assert len(texto.botoes) <= 3
        assert all(len(b) <= 20 for b in texto.botoes)
        assert texto.itens_lista <= 10


def test_fatos_do_pacote_so_a_secao_sem_marcadores():
    fatos = carregar_fatos()
    assert fatos.startswith("### A Allos")
    assert SUBSTITUTO_DE_PRECO in fatos
    assert "{{" not in fatos
    assert "Para a equipe" not in fatos


def test_prompts_do_pacote_sem_titulo_e_sem_link_detalhes():
    prompts = carregar_prompts("https://exemplo.test/dados")
    assert "nucleo/voz" in prompts
    assert all(p and not p.startswith("#  ") for p in prompts.values())
    assert not any("{{link_detalhes}}" in p for p in prompts.values())


def test_texto_com_botoes_bolhas_meta_e_marcadores(tmp_path):
    raiz = pacote_ficticio(
        tmp_path,
        "## 1. Grupo\n\n### `a.um` · a revisar\n\n**Quando:** agora. **Modelo da Meta:** `modelo_x`\n"
        "**Botões:** [Sim] [Não]\n\n> Oi, {{nome}}!\n>\n> Segunda parte.\n\n> Bolha dois\n",
    )
    texto = carregar_textos(raiz)["a.um"]
    assert texto.botoes == ("Sim", "Não")
    assert texto.modelo_meta == "modelo_x"
    assert texto.marcadores == {"nome"}
    assert texto.renderizar({"nome": "Ana"}) == (
        "Oi, Ana!\n\nSegunda parte.",
        "Bolha dois",
    )
    with pytest.raises(KeyError, match="a.um"):
        texto.renderizar({})


def test_dois_nomes_no_mesmo_titulo_dividem_as_citacoes(tmp_path):
    raiz = pacote_ficticio(
        tmp_path, "### `b.um` e `b.dois`\n\n> Primeiro\n\n> Segundo\n"
    )
    textos = carregar_textos(raiz)
    assert textos["b.um"].bolhas == ("Primeiro",)
    assert textos["b.dois"].bolhas == ("Segundo",)


def test_titulo_sem_crase_e_so_agrupamento(tmp_path):
    raiz = pacote_ficticio(
        tmp_path, "### Grupo qualquer (`x`)\n\n**Botões:** [A] [B] [C] [D]\n"
    )
    assert carregar_textos(raiz) == {}


@pytest.mark.parametrize(
    "corpo,trecho",
    [
        ("**Botões:** [Este botão é longo demais]", "botão"),
        ("**Botões:** [A] [B] [C] [D]", "4 botões"),
        ("**Lista:** " + " ".join(f"[{i}]" for i in range(11)), "11 itens"),
        ("Com a lista de 1 a 11.", "11 itens"),
    ],
)
def test_texto_fora_do_formato_e_erro_na_carga_com_o_nome(tmp_path, corpo, trecho):
    raiz = pacote_ficticio(tmp_path, f"### `c.ruim`\n\n{corpo}\n\n> Texto\n")
    with pytest.raises(TextoInvalido, match=rf"c\.ruim.*{trecho}"):
        carregar_textos(raiz)


def test_nome_repetido_e_nome_fora_do_padrao_sao_erro(tmp_path):
    with pytest.raises(TextoInvalido, match="d.um"):
        carregar_textos(
            pacote_ficticio(tmp_path, "### `d.um`\n\n> a\n\n### `d.um`\n\n> b\n")
        )
    with pytest.raises(TextoInvalido, match="Nome Ruim"):
        carregar_textos(pacote_ficticio(tmp_path / "x", "### `Nome Ruim`\n\n> a\n"))


def test_lista_de_10_e_tres_botoes_de_20_caracteres_passam(tmp_path):
    botoes = "[" + "a" * 20 + "] [b] [c]"
    corpo = f"**Botões:** {botoes}\nCom a lista de 1 a 10."
    texto = carregar_textos(
        pacote_ficticio(tmp_path, f"### `e.ok`\n\n{corpo}\n\n> t\n")
    )["e.ok"]
    assert len(texto.botoes) == 3
    assert texto.itens_lista == 10


def test_fatos_so_a_secao_e_preco_vira_frase(tmp_path):
    fatos = (
        "# Fatos\n\nIntro\n\n## Fatos\n\n### A\n\n1. Custa {{mensalidade_clinica_escola}} por mês.\n\n---\n\n"
        "## Para a equipe\n\n| `x` | R$ 1 |\n"
    )
    resultado = carregar_fatos(pacote_ficticio(tmp_path, fatos=fatos))
    assert resultado == f"### A\n\n1. Custa {SUBSTITUTO_DE_PRECO} por mês."


def test_fatos_com_marcador_que_nao_e_de_preco_e_erro(tmp_path):
    with pytest.raises(TextoInvalido, match="link_x"):
        carregar_fatos(pacote_ficticio(tmp_path, fatos="## Fatos\n\nVeja {{link_x}}\n"))


def test_prompts_sem_titulo_e_com_link_detalhes(tmp_path):
    raiz = pacote_ficticio(
        tmp_path,
        prompts={
            "nucleo/prompts/voz.md": "# Título da voz\n\nDetalhes: {{link_detalhes}}\n",
            "fluxos/f/prompts/etapa.md": "# Título\n\nCorpo {{paciente}}\n",
        },
    )
    prompts = carregar_prompts("https://x.test/d", raiz)
    assert prompts == {
        "nucleo/voz": "Detalhes: https://x.test/d",
        "f/etapa": "Corpo {{paciente}}",
    }


def test_prompt_sem_titulo_na_primeira_linha_e_erro(tmp_path):
    raiz = pacote_ficticio(tmp_path, prompts={"nucleo/prompts/voz.md": "Sem título\n"})
    with pytest.raises(TextoInvalido, match="voz.md"):
        carregar_prompts("x", raiz)
