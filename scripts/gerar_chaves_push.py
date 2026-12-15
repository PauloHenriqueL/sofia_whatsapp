"""Gera o par de chaves VAPID das notificações do painel.

    python scripts/gerar_chaves_push.py

Cole os três valores impressos nas variáveis de ambiente do Render. Gere uma
vez só: trocar a chave depois invalida as inscrições já feitas.
"""

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid
from py_vapid.utils import b64urlencode


def gerar() -> tuple[str, str]:
    vapid = Vapid()
    vapid.generate_keys()
    privada = vapid.private_key.private_numbers().private_value.to_bytes(32, "big")
    publica = vapid.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return b64urlencode(publica), b64urlencode(privada)


if __name__ == "__main__":
    publica, privada = gerar()
    print(f"PUSH_VAPID_PUBLICA={publica}")
    print(f"PUSH_VAPID_PRIVADA={privada}")
    print("PUSH_VAPID_CONTATO=mailto:<e-mail da equipe>")
    print("PUSH_NOTIFICACOES_ATIVAS=true")
