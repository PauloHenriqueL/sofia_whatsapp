"""Cria na Meta os convites de início de contato que a equipe escolhe no painel.

    WHATSAPP_WABA_ID=<id da conta> python scripts/criar_templates_inicio.py            # só mostra
    WHATSAPP_WABA_ID=<id da conta> python scripts/criar_templates_inicio.py --enviar   # cria

Lê `WHATSAPP_TOKEN` do `.env`. O ID da conta (WABA) é o `waba_id=` da barra de
endereço do Gerenciador do WhatsApp, conta "Sofia".

Demanda de 02/12/2026. O único convite que havia, `inicio_contato_allos`, diz
"retornando o contato que você pediu", e nem todo contato da equipe é retorno.
Os que estão aqui entram em `inicio_contato.CONVITES` (o que o painel oferece)
só DEPOIS de aprovados. ⚠️ Aprovado não basta: confira a CATEGORIA, que tem de
ser UTILITY (este script mostra). Por isso cada texto diz "sobre o seu
atendimento": convite sem assunto ("Podemos conversar?") a Meta tende a tratar
como marketing, que custa mais e entrega menos.

Mesmo formato do `inicio_contato_allos`: rodapé "Associação Allos" e o botão
"Pode falar", para a pessoa responder com um toque. A resposta, qualquer que
seja, é tratada por `inicio_contato.registrar_resposta`.

Template aprovado não se edita: mudou uma vírgula, é template novo. O script
pula os que já existem com o mesmo nome.
"""

import json
import os
import sys

import httpx
from dotenv import load_dotenv

API = "https://graph.facebook.com/v21.0"
RODAPE = {"type": "FOOTER", "text": "Associação Allos"}
BOTAO = {"type": "BUTTONS", "buttons": [{"type": "QUICK_REPLY", "text": "Pode falar"}]}


def _com_nome(nome: str, texto: str) -> dict:
    """Convite com o 1º nome em {{1}} (a Meta exige um exemplo)."""
    return {
        "name": nome,
        "language": "pt_BR",
        "category": "UTILITY",
        "components": [
            {"type": "BODY", "text": texto, "example": {"body_text": [["Maria"]]}},
            RODAPE,
            BOTAO,
        ],
    }

# Histórico: `inicio_contato_atendimento` ("Podemos conversar sobre o seu
# atendimento por aqui?") foi criado em 02/12/2026 e a Meta o classificou como
# MARKETING: sem um motivo concreto, convite vira propaganda. Não use.
TEMPLATES = [
    {
        # Convite da equipe pelo painel (02/12/2026). Sem o nome: serve também
        # quando o painel não tem o nome da pessoa.
        "name": "inicio_contato_recado",
        "language": "pt_BR",
        "category": "UTILITY",
        "components": [
            {
                "type": "BODY",
                "text": "Olá! Aqui é a equipe da Allos, com um recado sobre o seu atendimento. "
                        "Podemos conversar por aqui?",
            },
            RODAPE,
            BOTAO,
        ],
    },
    *[
        # Convites por MOMENTO (02/12/2026). Os dois genéricos acima viraram
        # MARKETING: a Meta quer um motivo concreto ligado ao atendimento que
        # já existe. Todos com o 1º nome ({{1}}) e o mesmo fecho.
        _com_nome(nome, texto)
        for nome, texto in (
            ("contato_vaga_terapia",
             "Olá, {{1}}! Aqui é a equipe da Allos, com uma atualização sobre a sua vaga "
             "para a terapia. Podemos falar por aqui?"),
            ("contato_inicio_terapia",
             "Olá, {{1}}! Aqui é a equipe da Allos, sobre o início da sua terapia. "
             "Podemos falar por aqui?"),
            ("contato_cadastro_pendente",
             "Olá, {{1}}! Aqui é a equipe da Allos. Faltam alguns dados do seu cadastro para "
             "darmos sequência ao seu atendimento. Podemos falar por aqui?"),
            ("contato_horario_sessao",
             "Olá, {{1}}! Aqui é a equipe da Allos. Precisamos combinar com você um ajuste no "
             "horário da sua sessão. Podemos falar por aqui?"),
            ("contato_agenda_terapia",
             "Olá, {{1}}! Aqui é a equipe da Allos, com um aviso sobre a agenda das suas "
             "sessões. Podemos falar por aqui?"),
            ("contato_pagamento_sessoes",
             "Olá, {{1}}! Aqui é a equipe da Allos, com uma informação sobre o pagamento das "
             "suas sessões. Podemos falar por aqui?"),
            ("contato_troca_terapeuta",
             "Olá, {{1}}! Aqui é a equipe da Allos, sobre a troca de terapeuta que você pediu. "
             "Podemos falar por aqui?"),
            ("contato_documento_atendimento",
             "Olá, {{1}}! Aqui é a equipe da Allos, sobre o documento do seu atendimento que "
             "você pediu. Podemos falar por aqui?"),
            ("contato_avaliacao_neuro",
             "Olá, {{1}}! Aqui é a equipe da Allos, com um retorno sobre a avaliação "
             "neuropsicológica que você procurou. Podemos falar por aqui?"),
            ("contato_sessoes_paradas",
             "Olá, {{1}}! Aqui é a equipe da Allos. Suas sessões estão sem registro há algumas "
             "semanas e queremos saber como seguir com o seu atendimento. Podemos falar por aqui?"),
            ("contato_informacao_atendimento",
             "Olá, {{1}}! Aqui é a equipe da Allos, com uma informação sobre o seu atendimento. "
             "Podemos falar por aqui?"),
        )
    ],
    {
        # Convite das pesquisas fora da janela (`pesquisa._convidar`). O
        # `inicio_contato_allos` diz "retornando o contato que você pediu", e
        # quem recebe pesquisa não pediu nada.
        "name": "convite_pesquisa_allos",
        "language": "pt_BR",
        "category": "UTILITY",
        "components": [
            {
                "type": "BODY",
                "text": "Olá! Aqui é a equipe da Allos. Queremos saber como está sendo o seu "
                        "atendimento. Podemos conversar por aqui?",
            },
            RODAPE,
            BOTAO,
        ],
    },
]


def main() -> int:
    load_dotenv()
    token = os.environ.get("WHATSAPP_TOKEN")
    waba = os.environ.get("WHATSAPP_WABA_ID")
    if not token or not waba:
        print("Falta WHATSAPP_TOKEN (no .env) ou WHATSAPP_WABA_ID (id da conta Sofia).")
        return 1
    enviar = "--enviar" in sys.argv
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(timeout=20) as http:
        existentes = http.get(f"{API}/{waba}/message_templates", headers=headers,
                              params={"fields": "name,status,category", "limit": 200})
        existentes.raise_for_status()
        ja = {t["name"]: f"{t['status']}, {t.get('category')}" for t in existentes.json().get("data", [])}
        for tpl in TEMPLATES:
            if tpl["name"] in ja:
                print(f"= {tpl['name']}: já existe ({ja[tpl['name']]}), pulando")
                continue
            if not enviar:
                print(f"+ {tpl['name']} (rode com --enviar para criar):")
                print(json.dumps(tpl, ensure_ascii=False, indent=2))
                continue
            resp = http.post(f"{API}/{waba}/message_templates", headers=headers, json=tpl)
            print(f"+ {tpl['name']}: {resp.status_code} {resp.text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
