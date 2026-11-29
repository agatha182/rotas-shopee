#!/usr/bin/env python3
"""
Ponto de entrada principal do Roteirizador Shopee.
Adiciona vendor/ ao sys.path, define o nome do processo no Linux e inicia o servidor HTTP.
"""

import argparse
import os
import sys


def definir_nome_processo(nome: str = "rotas-shopee"):
    """
    Define o nome do processo no Linux (/proc/self/comm) usando a libc nativa.
    Isso permite encontrar e finalizar o processo facilmente no gerenciador de tarefas
    (Monitor do Sistema / htop) e via comandos como 'pkill rotas-shopee' ou 'killall rotas-shopee'.
    """
    try:
        import ctypes
        import ctypes.util
        libc_name = ctypes.util.find_library("c") or "libc.so.6"
        libc = ctypes.CDLL(libc_name)
        # PR_SET_NAME = 15 (limite do kernel Linux: 16 bytes incluindo terminador nulo)
        libc.prctl(15, nome.encode("utf-8")[:15], 0, 0, 0)
    except Exception:
        pass


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")

# Garante que dependências vendorizadas (openpyxl, et_xmlfile, bottle) fiquem prioritárias
if os.path.exists(VENDOR_DIR) and VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

from app.servidor import iniciar_servidor

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Roteirizador Shopee (Offline-First / PWA)")
    parser.add_argument(
        "--lan",
        action="store_true",
        help="Permite conexões da rede local (0.0.0.0). Sem esta flag, usa o host configurado (padrão 127.0.0.1).",
    )
    args = parser.parse_args()
    definir_nome_processo("rotas-shopee")
    iniciar_servidor(lan=args.lan)
