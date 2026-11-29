"""
Módulo relatorio.py: consolidação e exportação do resumo diário da rota em CSV/JSON
e preservação de métricas históricas de desempenho.
"""

import os
import re
import csv
import json
import sqlite3
from typing import Dict, Any, List
from .relogio import agora_iso
from .previsao import parse_iso


def _neutralizar_celula_csv(valor: Any) -> str:
    """Neutraliza possível formula injection em planilhas/Excel (CSV)."""
    if valor is None:
        return ""
    texto = str(valor)
    if texto and texto[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + texto
    return texto


def _sanitizar_segmento_arquivo(valor: Any, padrao: str, fallback: str) -> str:
    """Sanitiza identificador usado na composição de nomes de arquivo."""
    limpo = re.sub(padrao, "", str(valor or "").strip())
    return limpo or fallback


def gerar_relatorio_encerramento(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    at_id: str
) -> Dict[str, Any]:
    """
    Gera o resumo final, grava relatórios em disco (CSV e JSON),
    alimenta a tabela historico_paradas e finaliza a rota.
    """
    rota = conn.execute("SELECT * FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
    if not rota:
        raise ValueError(f"Rota {at_id} não encontrada")

    paradas_rows = conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem", (at_id,)).fetchall()
    pacotes_rows = conn.execute("SELECT * FROM pacotes WHERE at_id = ?", (at_id,)).fetchall()

    total_paradas = len(paradas_rows)
    total_pacotes = len(pacotes_rows)

    entregues = sum(1 for p in pacotes_rows if p["status"] == "entregue")
    insucessos = sum(1 for p in pacotes_rows if p["status"] == "insucesso")
    pendentes = sum(1 for p in pacotes_rows if p["status"] == "pendente")

    inicio_str = rota["inicio_em"] or rota["importado_em"]
    fim_str = agora_iso()

    try:
        duracao_total_min = int((parse_iso(fim_str) - parse_iso(inicio_str)).total_seconds() // 60)
    except Exception:
        duracao_total_min = 0

    pasta_relatorios = config.get("caminhos", {}).get("pasta_relatorios", "relatorios")
    pasta_relatorios = os.path.expanduser(pasta_relatorios)
    if not os.path.isabs(pasta_relatorios):
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        pasta_relatorios = os.path.join(base_dir, pasta_relatorios)
    os.makedirs(pasta_relatorios, exist_ok=True)

    data_rota = rota["data"]
    data_segura = _sanitizar_segmento_arquivo(data_rota, r"[^0-9-]", agora_iso()[:10])
    at_id_seguro = _sanitizar_segmento_arquivo(at_id, r"[^A-Za-z0-9_-]", "ROTA_DESCONHECIDA")
    nome_base = f"{data_segura}_{at_id_seguro}"
    pasta_real = os.path.realpath(pasta_relatorios)
    caminho_csv = os.path.realpath(os.path.join(pasta_real, f"{nome_base}.csv"))
    caminho_json = os.path.realpath(os.path.join(pasta_real, f"{nome_base}.json"))
    if (
        os.path.commonpath([pasta_real, caminho_csv]) != pasta_real
        or os.path.commonpath([pasta_real, caminho_json]) != pasta_real
    ):
        raise ValueError("Caminho de relatório inválido")

    # 1. Exporta CSV de pacotes
    with open(caminho_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "SPX TN", "AT ID", "Status", "Motivo Insucesso",
            "Endereço", "Bairro", "CEP", "Atualizado Em"
        ])
        for p in pacotes_rows:
            writer.writerow([
                _neutralizar_celula_csv(p["spx_tn"]),
                _neutralizar_celula_csv(p["at_id"]),
                _neutralizar_celula_csv(p["status"]),
                _neutralizar_celula_csv(p["motivo_insucesso"] or ""),
                _neutralizar_celula_csv(p["endereco_original"]),
                _neutralizar_celula_csv(p["bairro"]),
                _neutralizar_celula_csv(p["cep"]),
                _neutralizar_celula_csv(p["atualizado_em"]),
            ])

    # 2. Exporta JSON de resumo
    rota_dict = dict(rota)
    tempo_ativo_s = float(rota_dict.get("tempo_ativo_acumulado_s") or 0.0)
    if rota_dict.get("cronometro_ativo") and rota_dict.get("cronometro_ultimo_play_em"):
        try:
            tempo_ativo_s += max(0.0, (parse_iso(fim_str) - parse_iso(rota_dict["cronometro_ultimo_play_em"])).total_seconds())
        except Exception:
            pass
    tempo_pausa_s = float(rota_dict.get("tempo_pausa_segundos") or 0.0)
    if not rota_dict.get("cronometro_ativo") and rota_dict.get("pausado_em"):
        try:
            tempo_pausa_s += max(0.0, (parse_iso(fim_str) - parse_iso(rota_dict["pausado_em"])).total_seconds())
        except Exception:
            pass

    resumo_dados = {
        "at_id": at_id,
        "data": data_rota,
        "inicio_em": inicio_str,
        "fim_em": fim_str,
        "duracao_total_min": duracao_total_min,
        "tempo_ativo_min": int(round(tempo_ativo_s / 60.0)) if rota_dict.get("cronometro_inicio_em") else duracao_total_min,
        "tempo_pausa_min": int(round(tempo_pausa_s / 60.0)),
        "total_paradas": total_paradas,
        "total_pacotes": total_pacotes,
        "pacotes_entregues": entregues,
        "pacotes_insucesso": insucessos,
        "pacotes_pendentes": pendentes,
        "taxa_sucesso_pct": round((entregues / total_pacotes) * 100, 1) if total_pacotes else 0.0,
    }

    with open(caminho_json, "w", encoding="utf-8") as f:
        json.dump(resumo_dados, f, indent=2, ensure_ascii=False)

    # 3. Alimenta histórico de paradas com dados do dia para calibrar ritmos futuros
    for pr in paradas_rows:
        if pr["status"] == "concluida":
            tipo = "comercio" if pr["is_comercio"] else "casa"
            duracao = pr["duracao_segundos"] if pr["duracao_segundos"] > 0 else 120.0
            conn.execute("""
                INSERT INTO historico_paradas (at_id, tipo, duracao_segundos, distancia_metros, data_registro)
                VALUES (?, ?, ?, ?, ?)
            """, (at_id, tipo, duracao, pr["distancia_metros"], fim_str))

    # 4. Finaliza formalmente a rota
    conn.execute("""
        UPDATE rotas SET fase = 'FINALIZADA', finalizado_em = ?
        WHERE at_id = ?
    """, (fim_str, at_id))
    conn.commit()

    return resumo_dados
