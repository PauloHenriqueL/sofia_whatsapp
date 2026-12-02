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
