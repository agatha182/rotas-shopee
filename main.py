#!/usr/bin/env python3
"""
Compatibilidade retroativa: redireciona para rotas_shopee.py
"""
import runpy
from pathlib import Path

if __name__ == "__main__":
    script_shopee = Path(__file__).resolve().parent / "rotas_shopee.py"
    runpy.run_path(str(script_shopee), run_name="__main__")
