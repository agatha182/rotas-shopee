"""
Módulo estado.py: máquina de estados persistida no SQLite, ações de entrega,
reordenação manual, desfeitas (undo stack) e sincronização entre os dois celulares.
"""

import json
import re
import threading
from typing import Dict, Any, List, Optional
import sqlite3

from .relogio import agora_iso, agora
from .distancias import obter_matriz_distancias, gerar_polilinha_trajeto
from .otimizador import otimizar_sequencia_completa, calcular_custo_total_rota, calcular_custo_trecho
from .previsao import calcular_ritmo_e_eta, parse_iso
from .comercio import memorizar_comercio, classificar_parada
from .validador import normalizar_chave_endereco
from .leitor import extrair_quadra

# Pilha em memória de ações reversíveis (protegida por lock para multithread)
_UNDO_STACK = []
_UNDO_LOCK = threading.Lock()


def registrar_undo(acao: str, dados: Dict[str, Any]):
    """Registra uma ação na pilha de desfazer."""
    with _UNDO_LOCK:
        _UNDO_STACK.append({"acao": acao, "dados": dados, "timestamp": agora_iso()})
        if len(_UNDO_STACK) > 30:
            _UNDO_STACK.pop(0)


def limpar_undo():
    """Limpa a pilha de desfazer (ex: troca, importação ou finalização de rota)."""
    with _UNDO_LOCK:
        _UNDO_STACK.clear()


def obter_rota_ativa(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    """Retorna a rota em andamento (não finalizada) com maior versão/mais recente."""
    row = conn.execute("""
        SELECT * FROM rotas
        WHERE fase IN ('PREPARACAO', 'EM_ROTA', 'ENCERRAMENTO')
        ORDER BY importado_em DESC LIMIT 1
    """).fetchone()
    return dict(row) if row else None


def incrementar_versao_rota(conn: sqlite3.Connection, at_id: str) -> int:
    """Incrementa o contador de versão da rota para notificar os clientes conectados via polling."""
    conn.execute("UPDATE rotas SET versao = versao + 1 WHERE at_id = ?", (at_id,))
    conn.commit()
    row = conn.execute("SELECT versao FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
    return row["versao"] if row else 1


def obter_estado_completo(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    versao_cliente: Optional[int] = None,
    at_id_cliente: Optional[str] = None,
    fase_cliente: Optional[str] = None
) -> Dict[str, Any]:
    """
    Retorna o estado completo da aplicação ou sinal de 304 (não modificado)
    caso at_id, fase e versão do cliente sejam rigorosamente idênticos aos do servidor.
    """
    rota = obter_rota_ativa(conn)
    if not rota:
        if fase_cliente == "SEM_ROTA" and (versao_cliente == 0 or versao_cliente is None):
            return {"modificado": False, "versao": 0, "fase": "SEM_ROTA"}
        return {
            "fase": "SEM_ROTA",
            "rota": None,
            "paradas": [],
            "metricas": {},
            "previsao": {},
            "versao": 0,
            "modificado": True,
        }

    versao_atual = rota["versao"]
    at_id_atual = rota["at_id"]
    fase_atual = rota["fase"]

    # Só considera não-modificado se AT ID, FASE e VERSÃO forem idênticos
    if (
        versao_cliente is not None and versao_cliente == versao_atual
        and (at_id_cliente is None or at_id_cliente == at_id_atual)
        and (fase_cliente is None or fase_cliente == fase_atual)
    ):
        return {"modificado": False, "versao": versao_atual, "fase": fase_atual, "at_id": at_id_atual}

    at_id = rota["at_id"]

    # Carrega paradas ordenadas
    paradas_rows = conn.execute("""
        SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem ASC
    """, (at_id,)).fetchall()

    # Carrega pacotes agrupados por parada
    pacotes_rows = conn.execute("""
        SELECT * FROM pacotes WHERE at_id = ?
    """, (at_id,)).fetchall()

    pacotes_por_parada = {}
    for p in pacotes_rows:
        pid = p["parada_id"]
        if pid not in pacotes_por_parada:
            pacotes_por_parada[pid] = []
        pacotes_por_parada[pid].append(dict(p))

    paradas = []
    for pr in paradas_rows:
        p_dict = dict(pr)
        p_dict["pacotes"] = pacotes_por_parada.get(p_dict["id"], [])
        p_dict["total_pacotes"] = len(p_dict["pacotes"])
        paradas.append(p_dict)

    # Cálculo da previsão e ritmo se estiver EM_ROTA
    previsao = {}
    if rota["fase"] == "EM_ROTA" and rota["inicio_em"]:
        previsao = calcular_ritmo_e_eta(
            paradas,
            rota["inicio_em"],
            tempo_pausa_segundos=float(rota.get("tempo_pausa_segundos") or 0.0),
            config=config,
            cronometro_ativo=bool(rota.get("cronometro_ativo", 0)),
            cronometro_inicio_em=rota.get("cronometro_inicio_em"),
            cronometro_ultimo_play_em=rota.get("cronometro_ultimo_play_em"),
            tempo_ativo_acumulado_s=float(rota.get("tempo_ativo_acumulado_s") or 0.0),
            pausado_em=rota.get("pausado_em"),
        )

        # Atualiza previsões projetadas nos objetos de parada
        if "horarios_previstos" in previsao:
            for p in paradas:
                if p["id"] in previsao["horarios_previstos"]:
                    p["horario_previsto"] = previsao["horarios_previstos"][p["id"]]

    # Métricas gerais da rota
    total_paradas = len(paradas)
    paradas_concluidas = sum(1 for p in paradas if p["status"] in ("concluida", "insucesso"))
    total_pacotes = sum(p["total_pacotes"] for p in paradas)
    pacotes_entregues = sum(
        sum(1 for pct in p["pacotes"] if pct["status"] == "entregue")
        for p in paradas
    )
    pacotes_insucesso = sum(
        sum(1 for pct in p["pacotes"] if pct["status"] == "insucesso")
        for p in paradas
    )
    pacotes_pendentes = sum(
        sum(1 for pct in p["pacotes"] if pct["status"] == "pendente")
        for p in paradas
    )

    origem = (rota["base_lat"], rota["base_lon"])
    ponto_origem_dict = {
        "id": -1,
        "lat": rota["base_lat"],
        "lon": rota["base_lon"],
        "regiao": rota.get("regiao", "lago-sul")
    } if rota.get("base_lat") and rota.get("base_lon") else None

    matriz = obter_matriz_distancias(paradas, at_id, conn, config, ponto_origem=ponto_origem_dict)
    dist_total_m, tempo_total_s = calcular_custo_total_rota(paradas, origem, matriz)

    # Cálculo da rota com sequência original da Shopee para fins comparativos
    def _extrair_seq_shopee(p):
        raw = str(p.get("seq_shopee", "")).strip()
        m = re.search(r"\d+", raw)
        return int(m.group(0)) if m else 999999

    paradas_shopee = sorted(paradas, key=_extrair_seq_shopee)
    dist_shopee_m, tempo_shopee_s = calcular_custo_total_rota(paradas_shopee, origem, matriz)

    dist_shopee_km = round(dist_shopee_m / 1000.0, 2)
    tempo_shopee_min = round(tempo_shopee_s / 60.0, 1)
    dist_opt_km = round(dist_total_m / 1000.0, 2)
    tempo_opt_min = round(tempo_total_s / 60.0, 1)

    diff_km = round(dist_shopee_km - dist_opt_km, 2)
    diff_pct = round((diff_km / dist_shopee_km) * 100.0, 1) if dist_shopee_km > 0 else 0.0
    diff_tempo_min = round(tempo_shopee_min - tempo_opt_min, 1)

    total_suspeitos = sum(1 for p in paradas if p.get("suspeito"))

    metricas = {
        "distancia_km": dist_opt_km,
        "tempo_min": tempo_opt_min,
        "distancia_shopee_km": dist_shopee_km,
        "tempo_shopee_min": tempo_shopee_min,
        "economia_km": diff_km,
        "economia_pct": diff_pct,
        "economia_tempo_min": diff_tempo_min,
        "total_paradas": total_paradas,
        "paradas_concluidas": paradas_concluidas,
        "paradas_pendentes": total_paradas - paradas_concluidas,
        "total_pacotes": total_pacotes,
        "pacotes_entregues": pacotes_entregues,
        "pacotes_insucesso": pacotes_insucesso,
        "pacotes_pendentes": pacotes_pendentes,
        "total_suspeitos": total_suspeitos,
    }

    base_info = {
        "lat": rota["base_lat"],
        "lon": rota["base_lon"],
        "nome": (config.get("base_inicial") or {}).get("nome", "Base de Saída")
    } if rota.get("base_lat") and rota.get("base_lon") else None

    ponto_inicial_trajeto = (rota["base_lat"], rota["base_lon"]) if rota.get("base_lat") and rota.get("base_lon") else None

    # Otimização de Performance: reutiliza trajeto já calculado e persistido
    trajeto = None
    if rota.get("trajeto_json"):
        try:
            trajeto = json.loads(rota["trajeto_json"])
        except Exception:
            trajeto = None

    if trajeto is None and paradas:
        if rota["fase"] == "EM_ROTA":
            paradas_traj = [p for p in paradas if p.get("status") not in ("concluida", "insucesso")]
            concluidas_traj = [p for p in paradas if p.get("status") in ("concluida", "insucesso")]
            ponto_ini_ef = (concluidas_traj[-1]["lat"], concluidas_traj[-1]["lon"]) if concluidas_traj else ponto_inicial_trajeto
            trajeto = gerar_polilinha_trajeto(paradas_traj or paradas, config, ponto_inicial=ponto_ini_ef)
        else:
            trajeto = gerar_polilinha_trajeto(paradas, config, ponto_inicial=ponto_inicial_trajeto)
        try:
            conn.execute("UPDATE rotas SET trajeto_json = ? WHERE at_id = ?", (json.dumps(trajeto), at_id))
            conn.commit()
        except Exception:
            pass

    return {
        "fase": rota["fase"],
        "rota": rota,
        "base": base_info,
        "paradas": paradas,
        "metricas": metricas,
        "previsao": previsao,
        "trajeto": trajeto or [],
        "versao": versao_atual,
        "modificado": True,
    }



def dar_largada(conn: sqlite3.Connection, at_id: str) -> Dict[str, Any]:
    """Inicia formalmente a rota, mudando estado para EM_ROTA. O cronômetro aguarda o Play explícito do motorista."""
    conn.execute("""
        UPDATE rotas
        SET fase = 'EM_ROTA',
            inicio_em = ?,
            cronometro_ativo = 0,
            cronometro_inicio_em = NULL,
            cronometro_ultimo_play_em = NULL,
            tempo_ativo_acumulado_s = 0,
            pausado_em = NULL,
            tempo_pausa_segundos = 0
        WHERE at_id = ?
    """, (agora_iso(), at_id))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "fase": "EM_ROTA"}


def iniciar_cronometro(conn: sqlite3.Connection, at_id: str) -> Dict[str, Any]:
    """Inicia ou retoma o cronômetro ativo de entregas para cálculo de ritmo e ETA."""
    rota = conn.execute("SELECT * FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
    if not rota:
        return {"sucesso": False, "erro": "Rota não encontrada"}
    if rota["cronometro_ativo"]:
        return {"sucesso": True, "cronometro_ativo": True}

    agora_str = agora_iso()
    crono_inicio = rota["cronometro_inicio_em"] or agora_str
    pausa_acum = float(rota["tempo_pausa_segundos"] or 0.0)
    if rota["pausado_em"]:
        try:
            pausa_acum += max(0.0, (parse_iso(agora_str) - parse_iso(rota["pausado_em"])).total_seconds())
        except Exception:
            pass

    conn.execute("""
        UPDATE rotas
        SET cronometro_ativo = 1,
            cronometro_inicio_em = ?,
            cronometro_ultimo_play_em = ?,
            pausado_em = NULL,
            tempo_pausa_segundos = ?
        WHERE at_id = ?
    """, (crono_inicio, agora_str, pausa_acum, at_id))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "cronometro_ativo": True, "cronometro_inicio_em": crono_inicio}


def pausar_cronometro(conn: sqlite3.Connection, at_id: str) -> Dict[str, Any]:
    """Pausa o cronômetro ativo de entregas sem contaminar o ritmo nem o ETA."""
    rota = conn.execute("SELECT * FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
    if not rota:
        return {"sucesso": False, "erro": "Rota não encontrada"}
    if not rota["cronometro_ativo"]:
        return {"sucesso": True, "cronometro_ativo": False}

    agora_str = agora_iso()
    ativo_acum = float(rota["tempo_ativo_acumulado_s"] or 0.0)
    if rota["cronometro_ultimo_play_em"]:
        try:
            ativo_acum += max(0.0, (parse_iso(agora_str) - parse_iso(rota["cronometro_ultimo_play_em"])).total_seconds())
        except Exception:
            pass

    conn.execute("""
        UPDATE rotas
        SET cronometro_ativo = 0,
            tempo_ativo_acumulado_s = ?,
            cronometro_ultimo_play_em = NULL,
            pausado_em = ?
        WHERE at_id = ?
    """, (ativo_acum, agora_str, at_id))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "cronometro_ativo": False, "tempo_ativo_acumulado_s": ativo_acum}


def cancelar_preparacao(conn: sqlite3.Connection, at_id: str) -> Dict[str, Any]:
    """Cancela a rota em preparação e retorna para SEM_ROTA."""
    conn.execute("UPDATE rotas SET fase = 'CANCELADA' WHERE at_id = ?", (at_id,))
    conn.commit()
    limpar_undo()
    return {"sucesso": True, "fase": "SEM_ROTA"}


def reordenar_paradas(conn: sqlite3.Connection, config: Dict[str, Any], nova_ordem_ids: List[int]) -> Dict[str, Any]:
    """
    Salva uma nova sequência manual das paradas via Drag & Drop.
    Marca as paradas movidas como travada = 1 e recalcula métricas.
    """
    rota = obter_rota_ativa(conn)
    if not rota:
        return {"sucesso": False, "erro": "Nenhuma rota ativa"}

    at_id = rota["at_id"]
    for nova_pos, p_id in enumerate(nova_ordem_ids, start=1):
        conn.execute("""
            UPDATE paradas SET ordem = ?, travada = 1
            WHERE id = ? AND at_id = ?
        """, (nova_pos, p_id, at_id))

    # Atualiza distâncias/durações por trecho para manter a previsão de horários coerente após reordenação manual
    paradas_ord = [dict(r) for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem ASC", (at_id,)).fetchall()]
    if paradas_ord and rota.get("base_lat") and rota.get("base_lon"):
        origem = (rota["base_lat"], rota["base_lon"])
        ponto_orig = {"id": -1, "lat": origem[0], "lon": origem[1], "regiao": rota.get("regiao", "lago-sul")}
        matriz = obter_matriz_distancias(paradas_ord, at_id, conn, config, ponto_origem=ponto_orig)
        pos_ant = origem
        id_ant = -1
        for p in paradas_ord:
            d_p, t_p = calcular_custo_trecho(id_ant, p["id"], matriz, pos_ant, (p["lat"], p["lon"]))
            conn.execute("UPDATE paradas SET distancia_metros = ?, duracao_segundos = ? WHERE id = ?", (round(d_p, 1), round(t_p, 1), p["id"]))
            pos_ant = (p["lat"], p["lon"])
            id_ant = p["id"]

    # Invalida trajeto em cache para recalcular na nova ordem
    conn.execute("UPDATE rotas SET trajeto_json = NULL WHERE at_id = ?", (at_id,))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True}


def atualizar_coordenada_parada(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    parada_id: int,
    lat: float,
    lon: float,
    salvar_memoria: bool = True,
    reotimizar: bool = False
) -> Dict[str, Any]:
    """
    Corrige manualmente a coordenada (pino no mapa) de uma parada, invalida o cache de distâncias/trajeto
    e opcionalmente memoriza o endereço para futuras importações.
    """
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        return {"sucesso": False, "erro": "Coordenadas inválidas"}

    p = conn.execute("SELECT * FROM paradas WHERE id = ?", (parada_id,)).fetchone()
    if not p:
        return {"sucesso": False, "erro": "Parada não encontrada"}

    at_id = p["at_id"]
    lat_r = round(float(lat), 6)
    lon_r = round(float(lon), 6)
    agora_str = agora_iso()

    conn.execute("""
        UPDATE paradas
        SET lat = ?, lon = ?, suspeito = 0, alerta_inconsistencia = NULL
        WHERE id = ?
    """, (lat_r, lon_r, parada_id))

    conn.execute("""
        UPDATE pacotes
        SET suspeito = 0, alerta_inconsistencia = NULL, atualizado_em = ?
        WHERE parada_id = ?
    """, (agora_str, parada_id))

    # Remove apenas trechos afetados da matriz em cache
    conn.execute("""
        DELETE FROM matriz_cache
        WHERE at_id = ? AND (origem_id = ? OR destino_id = ?)
    """, (at_id, parada_id, parada_id))

    if salvar_memoria:
        chaves = set()
        if p["endereco"]:
            chaves.add((normalizar_chave_endereco(p["endereco"]), p["endereco"]))
        pcts = conn.execute("SELECT endereco_original FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
        for row in pcts:
            if row["endereco_original"]:
                chaves.add((normalizar_chave_endereco(row["endereco_original"]), row["endereco_original"]))
        for ch, ex in chaves:
            if ch:
                conn.execute("""
                    INSERT INTO enderecos_corrigidos (chave_endereco, endereco_exemplo, lat, lon, atualizado_em)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(chave_endereco) DO UPDATE SET
                        endereco_exemplo = excluded.endereco_exemplo,
                        lat = excluded.lat,
                        lon = excluded.lon,
                        atualizado_em = excluded.atualizado_em
                """, (ch, ex, lat_r, lon_r, agora_str))

    conn.execute("UPDATE rotas SET trajeto_json = NULL WHERE at_id = ?", (at_id,))
    conn.commit()

    rota = conn.execute("SELECT * FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
    if rota:
        paradas = [dict(r) for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem ASC", (at_id,)).fetchall()]
        base_lat = rota["base_lat"] or (config.get("base_inicial") or {}).get("lat", -15.836000)
        base_lon = rota["base_lon"] or (config.get("base_inicial") or {}).get("lon", -47.870000)
        origem = (base_lat, base_lon)
        ponto_orig = {"id": -1, "lat": base_lat, "lon": base_lon, "regiao": rota["regiao"] or "lago-sul"}
        matriz = obter_matriz_distancias(paradas, at_id, conn, config, ponto_origem=ponto_orig)
        if reotimizar:
            otim, _ = otimizar_sequencia_completa(
                paradas, origem, matriz,
                apenas_pendentes=True,
                priorizar_comercios=bool(rota["priorizar_comercios"]),
                retorno_coords=origem
            )
            for item in otim:
                conn.execute("""
                    UPDATE paradas SET ordem = ?, distancia_metros = ?, duracao_segundos = ?
                    WHERE id = ?
                """, (item["ordem"], item.get("distancia_metros", 0), item.get("duracao_segundos", 0), item["id"]))
        else:
            pos_ant = origem
            id_ant = -1
            for item in paradas:
                d_p, t_p = calcular_custo_trecho(id_ant, item["id"], matriz, pos_ant, (item["lat"], item["lon"]))
                conn.execute(
                    "UPDATE paradas SET distancia_metros = ?, duracao_segundos = ? WHERE id = ?",
                    (round(d_p, 1), round(t_p, 1), item["id"]),
                )
                pos_ant = (item["lat"], item["lon"])
                id_ant = item["id"]
        conn.commit()

    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "parada_id": parada_id, "lat": lat_r, "lon": lon_r}


def alternar_comercio(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    parada_id: int,
    is_comercio: bool,
    fecha_as: Optional[str] = None
) -> Dict[str, Any]:
    """Alterna a flag de comércio de uma parada e memoriza para os próximos dias."""
    p = conn.execute("SELECT * FROM paradas WHERE id = ?", (parada_id,)).fetchone()
    if not p:
        return {"sucesso": False, "erro": "Parada não encontrada"}

    conn.execute("""
        UPDATE paradas SET is_comercio = ?, fecha_as = ? WHERE id = ?
    """, (1 if is_comercio else 0, fecha_as, parada_id))
    conn.commit()

    # Memoriza a preferência para o futuro
    memorizar_comercio(p["endereco"], p["lat"], p["lon"], is_comercio, conn)

    incrementar_versao_rota(conn, p["at_id"])
    return {"sucesso": True, "is_comercio": is_comercio}


def concluir_parada(conn: sqlite3.Connection, config: Dict[str, Any], parada_id: int) -> Dict[str, Any]:
    """Marca todos os pacotes pendentes daquela parada como entregues."""
    p = conn.execute("SELECT * FROM paradas WHERE id = ?", (parada_id,)).fetchone()
    if not p:
        return {"sucesso": False, "erro": "Parada não encontrada"}

    at_id = p["at_id"]
    agora_str = agora_iso()

    # Salva estado anterior para undo
    pcts_antigos = conn.execute("SELECT spx_tn, status FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
    registrar_undo("concluir_parada", {
        "at_id": at_id,
        "parada_id": parada_id,
        "status_parada_anterior": p["status"],
        "concluida_em_anterior": p["concluida_em"],
        "pacotes": [dict(r) for r in pcts_antigos]
    })

    conn.execute("""
        UPDATE pacotes SET status = 'entregue', atualizado_em = ?
        WHERE parada_id = ? AND status = 'pendente'
    """, (agora_str, parada_id))

    conn.execute("""
        UPDATE paradas SET status = 'concluida', concluida_em = ?
        WHERE id = ?
    """, (agora_str, parada_id))

    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "parada_id": parada_id, "status": "concluida"}


def marcar_insucesso_parada(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    parada_id: int,
    motivo: str = "Insucesso registrado"
) -> Dict[str, Any]:
    """Marca todos os pacotes e a própria parada como insucesso atomicamente."""
    p = conn.execute("SELECT * FROM paradas WHERE id = ?", (parada_id,)).fetchone()
    if not p:
        return {"sucesso": False, "erro": "Parada não encontrada"}

    at_id = p["at_id"]
    agora_str = agora_iso()

    # Salva estado anterior para undo
    pcts_antigos = conn.execute("SELECT spx_tn, status, motivo_insucesso FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
    registrar_undo("insucesso_parada", {
        "at_id": at_id,
        "parada_id": parada_id,
        "status_parada_anterior": p["status"],
        "motivo_anterior": p["motivo_insucesso"],
        "concluida_em_anterior": p["concluida_em"],
        "pacotes": [dict(r) for r in pcts_antigos]
    })

    conn.execute("""
        UPDATE pacotes SET status = 'insucesso', motivo_insucesso = ?, atualizado_em = ?
        WHERE parada_id = ? AND status = 'pendente'
    """, (motivo, agora_str, parada_id))

    pcts_atuais = conn.execute("SELECT status FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
    tem_entregue = any(r["status"] == "entregue" for r in pcts_atuais)
    status_final_parada = "concluida" if tem_entregue else "insucesso"
    motivo_final_parada = None if tem_entregue else motivo

    conn.execute("""
        UPDATE paradas SET status = ?, motivo_insucesso = ?, concluida_em = ?
        WHERE id = ?
    """, (status_final_parada, motivo_final_parada, agora_str, parada_id))

    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "parada_id": parada_id, "status": status_final_parada}


def reativar_parada(conn: sqlite3.Connection, config: Dict[str, Any], parada_id: int) -> Dict[str, Any]:
    """Retorna uma parada e seus pacotes ao status pendente."""
    p = conn.execute("SELECT * FROM paradas WHERE id = ?", (parada_id,)).fetchone()
    if not p:
        return {"sucesso": False, "erro": "Parada não encontrada"}
    at_id = p["at_id"]
    agora_str = agora_iso()
    pcts_antigos = conn.execute("SELECT spx_tn, status, motivo_insucesso FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
    registrar_undo("insucesso_parada", {
        "at_id": at_id,
        "parada_id": parada_id,
        "status_parada_anterior": p["status"],
        "motivo_anterior": p["motivo_insucesso"],
        "concluida_em_anterior": p["concluida_em"],
        "pacotes": [dict(r) for r in pcts_antigos]
    })
    conn.execute("UPDATE paradas SET status = 'pendente', motivo_insucesso = NULL, concluida_em = NULL WHERE id = ?", (parada_id,))
    conn.execute("UPDATE pacotes SET status = 'pendente', motivo_insucesso = NULL, atualizado_em = ? WHERE parada_id = ?", (agora_str, parada_id))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "parada_id": parada_id, "status": "pendente"}


def atualizar_status_pacote(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    spx_tn: str,
    status: str,
    motivo: Optional[str] = None
) -> Dict[str, Any]:
    """Atualiza o status de um pacote individual ('entregue', 'insucesso', 'pendente')."""
    if status not in ("pendente", "entregue", "insucesso"):
        return {"sucesso": False, "erro": f"Status inválido: {status}"}

    pct = conn.execute("SELECT * FROM pacotes WHERE spx_tn = ?", (spx_tn,)).fetchone()
    if not pct:
        return {"sucesso": False, "erro": "Pacote não encontrado"}

    parada_id = pct["parada_id"]
    at_id = pct["at_id"]
    agora_str = agora_iso()

    p_row = conn.execute("SELECT status, motivo_insucesso, concluida_em FROM paradas WHERE id = ?", (parada_id,)).fetchone()

    registrar_undo("status_pacote", {
        "at_id": at_id,
        "spx_tn": spx_tn,
        "status_anterior": pct["status"],
        "motivo_anterior": pct["motivo_insucesso"],
        "status_parada_anterior": p_row["status"] if p_row else None,
        "motivo_parada_anterior": p_row["motivo_insucesso"] if p_row else None,
        "concluida_em_parada_anterior": p_row["concluida_em"] if p_row else None,
    })

    motivo_pct = motivo if status == "insucesso" else None
    conn.execute("""
        UPDATE pacotes SET status = ?, motivo_insucesso = ?, atualizado_em = ?
        WHERE spx_tn = ?
    """, (status, motivo_pct, agora_str, spx_tn))

    # Atualiza o status agregado da parada
    pcts_parada = conn.execute("SELECT status, motivo_insucesso FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
    todos_status = [r["status"] for r in pcts_parada]

    if all(s == "entregue" for s in todos_status):
        status_parada = "concluida"
    elif all(s in ("entregue", "insucesso") for s in todos_status):
        status_parada = "concluida" if any(s == "entregue" for s in todos_status) else "insucesso"
    elif any(s in ("entregue", "insucesso") for s in todos_status):
        status_parada = "parcial"
    else:
        status_parada = "pendente"

    concluida_em = agora_str if status_parada in ("concluida", "insucesso") else None
    motivo_parada = (motivo or "Insucesso registrado") if status_parada == "insucesso" else None

    conn.execute("""
        UPDATE paradas SET status = ?, concluida_em = ?, motivo_insucesso = ? WHERE id = ?
    """, (status_parada, concluida_em, motivo_parada, parada_id))

    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "spx_tn": spx_tn, "status": status}


def _recalcular_distancias_paradas(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    rota: Dict[str, Any],
    paradas_ord: List[Dict[str, Any]]
) -> None:
    """Recalcula distancia_metros e duracao_segundos para a sequência de paradas dada."""
    if not paradas_ord:
        return
    at_id = rota["at_id"]
    base_lat = rota.get("base_lat") or (config.get("base_inicial") or {}).get("lat", -15.836000)
    base_lon = rota.get("base_lon") or (config.get("base_inicial") or {}).get("lon", -47.870000)
    origem = (base_lat, base_lon)
    ponto_orig = {"id": -1, "lat": base_lat, "lon": base_lon, "regiao": rota.get("regiao") or "lago-sul"}
    matriz = obter_matriz_distancias(paradas_ord, at_id, conn, config, ponto_origem=ponto_orig)
    pos_ant = origem
    id_ant = -1
    for p in paradas_ord:
        d_p, t_p = calcular_custo_trecho(id_ant, p["id"], matriz, pos_ant, (p["lat"], p["lon"]))
        conn.execute(
            "UPDATE paradas SET distancia_metros = ?, duracao_segundos = ? WHERE id = ?",
            (round(d_p, 1), round(t_p, 1), p["id"]),
        )
        pos_ant = (p["lat"], p["lon"])
        id_ant = p["id"]


def _recalcular_status_parada(conn: sqlite3.Connection, parada_id: int, agora_str: str) -> str:
    """Recalcula o status agregado de uma parada a partir dos seus pacotes."""
    pcts_parada = conn.execute(
        "SELECT status, motivo_insucesso FROM pacotes WHERE parada_id = ?",
        (parada_id,),
    ).fetchall()
    if not pcts_parada:
        return "pendente"

    todos_status = [r["status"] for r in pcts_parada]
    if all(s == "entregue" for s in todos_status):
        status_parada = "concluida"
    elif all(s in ("entregue", "insucesso") for s in todos_status):
        status_parada = "concluida" if any(s == "entregue" for s in todos_status) else "insucesso"
    elif any(s in ("entregue", "insucesso") for s in todos_status):
        status_parada = "parcial"
    else:
        status_parada = "pendente"

    concluida_em = agora_str if status_parada in ("concluida", "insucesso") else None
    motivo_parada = None
    if status_parada == "insucesso":
        motivos = [r["motivo_insucesso"] for r in pcts_parada if r["motivo_insucesso"]]
        motivo_parada = motivos[0] if motivos else "Insucesso registrado"

    conn.execute(
        "UPDATE paradas SET status = ?, concluida_em = ?, motivo_insucesso = ? WHERE id = ?",
        (status_parada, concluida_em, motivo_parada, parada_id),
    )
    return status_parada


def jogar_parada_para_final(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    parada_id: int,
    escopo: str = "rota"
) -> Dict[str, Any]:
    """
    Move uma parada pendente ou parcial para o final da rota ou para o final da sua quadra.
    """
    if escopo not in ("rota", "quadra"):
        return {"sucesso": False, "erro": f"Escopo inválido: {escopo}"}

    rota = obter_rota_ativa(conn)
    if not rota:
        return {"sucesso": False, "erro": "Nenhuma rota ativa"}

    at_id = rota["at_id"]
    paradas = [
        dict(r)
        for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem ASC, id ASC", (at_id,)).fetchall()
    ]

    idx_atual = next((i for i, p in enumerate(paradas) if p["id"] == parada_id), None)
    if idx_atual is None:
        return {"sucesso": False, "erro": "Parada não encontrada na rota ativa"}

    parada_alvo = paradas[idx_atual]
    if parada_alvo["status"] not in ("pendente", "parcial"):
        return {"sucesso": False, "erro": "Apenas paradas pendentes ou parciais podem ser movidas para o final"}

    if escopo == "quadra":
        quadra_alvo = (parada_alvo.get("quadra") or "").strip()
        if not quadra_alvo:
            return {"sucesso": True, "alterado": False, "mensagem": "Parada sem quadra definida"}

        tem_depois_mesma_quadra = any(
            (p.get("quadra") or "").strip() == quadra_alvo and p["status"] in ("pendente", "parcial")
            for p in paradas[idx_atual + 1:]
        )
        if not tem_depois_mesma_quadra:
            return {"sucesso": True, "alterado": False, "mensagem": f"Parada já é a última da quadra {quadra_alvo}"}

        restantes = [p for i, p in enumerate(paradas) if i != idx_atual]
        ultimo_idx_quadra = max(
            i for i, p in enumerate(restantes)
            if (p.get("quadra") or "").strip() == quadra_alvo and p["status"] in ("pendente", "parcial")
        )
        nova_lista = restantes[:ultimo_idx_quadra + 1] + [parada_alvo] + restantes[ultimo_idx_quadra + 1:]
    else:
        tem_depois_pendente = any(
            p["status"] in ("pendente", "parcial")
            for p in paradas[idx_atual + 1:]
        )
        if not tem_depois_pendente:
            return {"sucesso": True, "alterado": False, "mensagem": "Parada já é a última pendente da rota"}

        restantes = [p for i, p in enumerate(paradas) if i != idx_atual]
        ultimo_idx_pendente = max(
            i for i, p in enumerate(restantes)
            if p["status"] in ("pendente", "parcial")
        )
        nova_lista = restantes[:ultimo_idx_pendente + 1] + [parada_alvo] + restantes[ultimo_idx_pendente + 1:]

    registrar_undo("jogar_final", {
        "at_id": at_id,
        "parada_id": parada_id,
        "escopo": escopo,
        "ordens_anteriores": [
            {
                "id": p["id"],
                "ordem": p["ordem"],
                "travada": p.get("travada", 0),
                "distancia_metros": p.get("distancia_metros", 0),
                "duracao_segundos": p.get("duracao_segundos", 0),
            }
            for p in paradas
        ],
    })

    for nova_pos, p in enumerate(nova_lista, start=1):
        p["ordem"] = nova_pos
        travada = 1 if p["id"] == parada_id else p.get("travada", 0)
        conn.execute(
            "UPDATE paradas SET ordem = ?, travada = ? WHERE id = ? AND at_id = ?",
            (nova_pos, travada, p["id"], at_id),
        )

    _recalcular_distancias_paradas(conn, config, rota, nova_lista)
    conn.execute("UPDATE rotas SET trajeto_json = NULL WHERE at_id = ?", (at_id,))
    conn.commit()
    incrementar_versao_rota(conn, at_id)

    nova_ordem = next(p["ordem"] for p in nova_lista if p["id"] == parada_id)
    return {"sucesso": True, "alterado": True, "parada_id": parada_id, "nova_ordem": nova_ordem}


def mover_pacote_para_parada(
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    spx_tn: str,
    destino_parada_ordem: Optional[int] = None,
    destino_parada_id: Optional[int] = None,
    criar_nova_parada: bool = False
) -> Dict[str, Any]:
    """
    Move um pacote para outra parada existente ou separa-o em uma nova parada logo após a parada de origem.
    """
    rota = obter_rota_ativa(conn)
    if not rota:
        return {"sucesso": False, "erro": "Nenhuma rota ativa"}

    at_id = rota["at_id"]
    pct = conn.execute("SELECT * FROM pacotes WHERE spx_tn = ? AND at_id = ?", (spx_tn, at_id)).fetchone()
    if not pct:
        return {"sucesso": False, "erro": "Pacote não encontrado na rota ativa"}

    parada_origem_row = conn.execute(
        "SELECT * FROM paradas WHERE id = ? AND at_id = ?",
        (pct["parada_id"], at_id),
    ).fetchone()
    if not parada_origem_row:
        return {"sucesso": False, "erro": "Parada de origem não encontrada"}
    parada_origem = dict(parada_origem_row)

    todas_paradas_antes = [
        dict(r)
        for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem ASC, id ASC", (at_id,)).fetchall()
    ]

    criar_nova = bool(criar_nova_parada)
    parada_destino = None

    if criar_nova:
        qtd_origem = conn.execute(
            "SELECT COUNT(*) FROM pacotes WHERE parada_id = ?",
            (parada_origem["id"],),
        ).fetchone()[0]
        if qtd_origem <= 1:
            return {"sucesso": False, "erro": "A parada de origem já possui apenas 1 pacote"}
    else:
        if destino_parada_id is not None:
            if isinstance(destino_parada_id, bool):
                return {"sucesso": False, "erro": "destino_parada_id inválido"}
            try:
                dest_id_int = int(destino_parada_id)
            except (TypeError, ValueError):
                return {"sucesso": False, "erro": "destino_parada_id inválido"}
            row_dest = conn.execute(
                "SELECT * FROM paradas WHERE id = ? AND at_id = ?",
                (dest_id_int, at_id),
            ).fetchone()
        elif destino_parada_ordem is not None:
            if isinstance(destino_parada_ordem, bool):
                return {"sucesso": False, "erro": "destino_parada_ordem inválido"}
            try:
                dest_ordem_int = int(destino_parada_ordem)
            except (TypeError, ValueError):
                return {"sucesso": False, "erro": "destino_parada_ordem inválido"}
            row_dest = conn.execute(
                "SELECT * FROM paradas WHERE ordem = ? AND at_id = ?",
                (dest_ordem_int, at_id),
            ).fetchone()
        else:
            return {"sucesso": False, "erro": "Informe a parada de destino ou criar_nova_parada=True"}

        if not row_dest:
            return {"sucesso": False, "erro": "Parada de destino não encontrada"}
        parada_destino = dict(row_dest)
        if parada_destino["id"] == parada_origem["id"]:
            return {"sucesso": False, "erro": "O pacote já pertence a esta parada"}

    agora_str = agora_iso()

    if criar_nova:
        endereco_novo = (pct["endereco_original"] or parada_origem["endereco"] or "").strip()
        quadra_extraida = extrair_quadra(endereco_novo)
        quadra_nova = quadra_extraida if quadra_extraida != "Geral" else (parada_origem.get("quadra") or quadra_extraida)
        lat_nova = parada_origem["lat"]
        lon_nova = parada_origem["lon"]
        is_com = 1 if classificar_parada(endereco_novo, lat_nova, lon_nova, conn) else 0
        stop_shopee_novo = (
            pct["stop_shopee"]
            if pct["stop_shopee"] and pct["stop_shopee"] != "-"
            else parada_origem.get("stop_shopee", "-")
        )
        cursor = conn.execute("""
            INSERT INTO paradas (
                at_id, ordem, lat, lon, endereco, quadra,
                is_comercio, fecha_as, travada, status, seq_shopee, stop_shopee,
                fora_da_area, suspeito, alerta_inconsistencia
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pendente', ?, ?, ?, ?, ?)
        """, (
            at_id,
            parada_origem["ordem"] + 1,
            lat_nova,
            lon_nova,
            endereco_novo,
            quadra_nova,
            is_com,
            None,
            parada_origem.get("travada", 0),
            parada_origem.get("seq_shopee", "-"),
            stop_shopee_novo,
            parada_origem.get("fora_da_area", 0),
            pct["suspeito"],
            pct["alerta_inconsistencia"],
        ))
        parada_destino_id = cursor.lastrowid
        nova_parada_dict = dict(conn.execute("SELECT * FROM paradas WHERE id = ?", (parada_destino_id,)).fetchone())
    else:
        parada_destino_id = parada_destino["id"]
        nova_parada_dict = None

    registrar_undo("mover_pacote", {
        "at_id": at_id,
        "spx_tn": spx_tn,
        "parada_origem_id": parada_origem["id"],
        "parada_origem_snapshot": parada_origem,
        "parada_destino_id": parada_destino_id,
        "parada_destino_criada": criar_nova,
        "parada_destino_snapshot": parada_destino,
        "ordens_anteriores": [
            {
                "id": p["id"],
                "ordem": p["ordem"],
                "distancia_metros": p.get("distancia_metros", 0),
                "duracao_segundos": p.get("duracao_segundos", 0),
            }
            for p in todas_paradas_antes
        ],
    })

    conn.execute(
        "UPDATE pacotes SET parada_id = ?, atualizado_em = ? WHERE spx_tn = ?",
        (parada_destino_id, agora_str, spx_tn),
    )

    _recalcular_status_parada(conn, parada_destino_id, agora_str)

    restantes_origem = conn.execute(
        "SELECT COUNT(*) FROM pacotes WHERE parada_id = ?",
        (parada_origem["id"],),
    ).fetchone()[0]

    origem_removida = False
    if restantes_origem == 0:
        conn.execute("DELETE FROM paradas WHERE id = ? AND at_id = ?", (parada_origem["id"], at_id))
        origem_removida = True
    else:
        _recalcular_status_parada(conn, parada_origem["id"], agora_str)

    if criar_nova or origem_removida:
        if criar_nova and nova_parada_dict is not None:
            idx_orig = next(i for i, p in enumerate(todas_paradas_antes) if p["id"] == parada_origem["id"])
            paradas_ordenadas = (
                todas_paradas_antes[:idx_orig + 1]
                + [nova_parada_dict]
                + todas_paradas_antes[idx_orig + 1:]
            )
        else:
            paradas_ordenadas = [p for p in todas_paradas_antes if p["id"] != parada_origem["id"]]

        for nova_pos, p in enumerate(paradas_ordenadas, start=1):
            p["ordem"] = nova_pos
            conn.execute(
                "UPDATE paradas SET ordem = ? WHERE id = ? AND at_id = ?",
                (nova_pos, p["id"], at_id),
            )
        _recalcular_distancias_paradas(conn, config, rota, paradas_ordenadas)

    conn.execute("UPDATE rotas SET trajeto_json = NULL WHERE at_id = ?", (at_id,))
    conn.commit()
    incrementar_versao_rota(conn, at_id)

    return {
        "sucesso": True,
        "spx_tn": spx_tn,
        "parada_origem_id": parada_origem["id"],
        "parada_destino_id": parada_destino_id,
        "origem_removida": origem_removida,
        "nova_parada_criada": criar_nova,
    }


def desfazer_ultima_acao(conn: sqlite3.Connection, config: Dict[str, Any]) -> Dict[str, Any]:
    """Reverte a última ação de entrega registrada na pilha de undo."""
    with _UNDO_LOCK:
        if not _UNDO_STACK:
            return {"sucesso": False, "mensagem": "Nada a desfazer"}
        ultima = _UNDO_STACK.pop()

    acao = ultima["acao"]
    dados = ultima["dados"]

    rota = obter_rota_ativa(conn)
    if not rota:
        return {"sucesso": False, "mensagem": "Nenhuma rota ativa"}

    if dados.get("at_id") and dados["at_id"] != rota["at_id"]:
        return {"sucesso": False, "mensagem": "Ação pertence a outra rota"}

    if acao == "concluir_parada":
        pid = dados["parada_id"]
        conn.execute("""
            UPDATE paradas SET status = ?, concluida_em = ? WHERE id = ?
        """, (dados["status_parada_anterior"], dados["concluida_em_anterior"], pid))

        for pct in dados["pacotes"]:
            conn.execute("""
                UPDATE pacotes SET status = ? WHERE spx_tn = ?
            """, (pct["status"], pct["spx_tn"]))

    elif acao == "insucesso_parada":
        pid = dados["parada_id"]
        conn.execute("""
            UPDATE paradas SET status = ?, motivo_insucesso = ?, concluida_em = ? WHERE id = ?
        """, (dados["status_parada_anterior"], dados.get("motivo_anterior"), dados["concluida_em_anterior"], pid))

        for pct in dados["pacotes"]:
            conn.execute("""
                UPDATE pacotes SET status = ?, motivo_insucesso = ? WHERE spx_tn = ?
            """, (pct["status"], pct.get("motivo_insucesso"), pct["spx_tn"]))

    elif acao == "status_pacote":
        conn.execute("""
            UPDATE pacotes SET status = ?, motivo_insucesso = ? WHERE spx_tn = ?
        """, (dados["status_anterior"], dados["motivo_anterior"], dados["spx_tn"]))
        pct_row = conn.execute("SELECT parada_id FROM pacotes WHERE spx_tn = ?", (dados["spx_tn"],)).fetchone()
        if pct_row:
            parada_id = pct_row["parada_id"]
            if dados.get("status_parada_anterior") is not None:
                conn.execute(
                    "UPDATE paradas SET status = ?, motivo_insucesso = ?, concluida_em = ? WHERE id = ?",
                    (
                        dados["status_parada_anterior"],
                        dados.get("motivo_parada_anterior"),
                        dados.get("concluida_em_parada_anterior"),
                        parada_id,
                    ),
                )
            else:
                pcts_parada = conn.execute("SELECT status FROM pacotes WHERE parada_id = ?", (parada_id,)).fetchall()
                todos_status = [r["status"] for r in pcts_parada]
                if all(s == "entregue" for s in todos_status):
                    status_parada = "concluida"
                elif all(s in ("entregue", "insucesso") for s in todos_status):
                    status_parada = "concluida" if any(s == "entregue" for s in todos_status) else "insucesso"
                elif any(s in ("entregue", "insucesso") for s in todos_status):
                    status_parada = "parcial"
                else:
                    status_parada = "pendente"
                concluida_em = agora_iso() if status_parada in ("concluida", "insucesso") else None
                conn.execute("UPDATE paradas SET status = ?, concluida_em = ?, motivo_insucesso = NULL WHERE id = ?", (status_parada, concluida_em, parada_id))

    elif acao == "jogar_final":
        at_id = rota["at_id"]
        for item in dados.get("ordens_anteriores", []):
            conn.execute("""
                UPDATE paradas
                SET ordem = ?, travada = ?, distancia_metros = ?, duracao_segundos = ?
                WHERE id = ? AND at_id = ?
            """, (
                item["ordem"],
                item.get("travada", 0),
                item.get("distancia_metros", 0),
                item.get("duracao_segundos", 0),
                item["id"],
                at_id,
            ))
        conn.execute("UPDATE rotas SET trajeto_json = NULL WHERE at_id = ?", (at_id,))

    elif acao == "mover_pacote":
        at_id = rota["at_id"]
        parada_origem_id = dados["parada_origem_id"]
        origem_snap = dados.get("parada_origem_snapshot")
        existe_origem = conn.execute(
            "SELECT id FROM paradas WHERE id = ? AND at_id = ?",
            (parada_origem_id, at_id),
        ).fetchone()
        if not existe_origem and origem_snap:
            conn.execute("""
                INSERT INTO paradas (
                    id, at_id, ordem, lat, lon, endereco, quadra,
                    is_comercio, fecha_as, travada, status, concluida_em,
                    seq_shopee, stop_shopee, motivo_insucesso, fora_da_area,
                    suspeito, alerta_inconsistencia, distancia_metros,
                    duracao_segundos, horario_previsto
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                origem_snap["id"],
                origem_snap["at_id"],
                origem_snap["ordem"],
                origem_snap["lat"],
                origem_snap["lon"],
                origem_snap["endereco"],
                origem_snap.get("quadra"),
                origem_snap.get("is_comercio", 0),
                origem_snap.get("fecha_as"),
                origem_snap.get("travada", 0),
                origem_snap.get("status", "pendente"),
                origem_snap.get("concluida_em"),
                origem_snap.get("seq_shopee"),
                origem_snap.get("stop_shopee"),
                origem_snap.get("motivo_insucesso"),
                origem_snap.get("fora_da_area", 0),
                origem_snap.get("suspeito", 0),
                origem_snap.get("alerta_inconsistencia"),
                origem_snap.get("distancia_metros", 0),
                origem_snap.get("duracao_segundos", 0),
                origem_snap.get("horario_previsto"),
            ))
        elif existe_origem and origem_snap:
            conn.execute("""
                UPDATE paradas SET status = ?, concluida_em = ?, motivo_insucesso = ?
                WHERE id = ? AND at_id = ?
            """, (
                origem_snap.get("status", "pendente"),
                origem_snap.get("concluida_em"),
                origem_snap.get("motivo_insucesso"),
                parada_origem_id,
                at_id,
            ))

        conn.execute(
            "UPDATE pacotes SET parada_id = ?, atualizado_em = ? WHERE spx_tn = ? AND at_id = ?",
            (parada_origem_id, agora_iso(), dados["spx_tn"], at_id),
        )

        parada_destino_id = dados.get("parada_destino_id")
        if dados.get("parada_destino_criada") and parada_destino_id is not None:
            conn.execute("DELETE FROM paradas WHERE id = ? AND at_id = ?", (parada_destino_id, at_id))
        elif dados.get("parada_destino_snapshot") and parada_destino_id is not None:
            dest_snap = dados["parada_destino_snapshot"]
            conn.execute("""
                UPDATE paradas SET status = ?, concluida_em = ?, motivo_insucesso = ?
                WHERE id = ? AND at_id = ?
            """, (
                dest_snap.get("status", "pendente"),
                dest_snap.get("concluida_em"),
                dest_snap.get("motivo_insucesso"),
                parada_destino_id,
                at_id,
            ))

        for item in dados.get("ordens_anteriores", []):
            conn.execute("""
                UPDATE paradas
                SET ordem = ?, distancia_metros = ?, duracao_segundos = ?
                WHERE id = ? AND at_id = ?
            """, (
                item["ordem"],
                item.get("distancia_metros", 0),
                item.get("duracao_segundos", 0),
                item["id"],
                at_id,
            ))
        conn.execute("UPDATE rotas SET trajeto_json = NULL WHERE at_id = ?", (at_id,))

    conn.commit()
    incrementar_versao_rota(conn, rota["at_id"])
    return {"sucesso": True, "mensagem": "Última ação desfeita"}


def solicitar_encerramento(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Abre a fase de encerramento da rota."""
    rota = obter_rota_ativa(conn)
    if not rota:
        return {"sucesso": False, "erro": "Nenhuma rota ativa"}

    at_id = rota["at_id"]
    conn.execute("UPDATE rotas SET fase = 'ENCERRAMENTO' WHERE at_id = ?", (at_id,))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "fase": "ENCERRAMENTO"}


def voltar_para_em_rota(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Retorna do encerramento para o estado de rota ativa."""
    rota = obter_rota_ativa(conn)
    if not rota:
        return {"sucesso": False, "erro": "Nenhuma rota ativa"}

    at_id = rota["at_id"]
    conn.execute("UPDATE rotas SET fase = 'EM_ROTA' WHERE at_id = ?", (at_id,))
    conn.commit()
    incrementar_versao_rota(conn, at_id)
    return {"sucesso": True, "fase": "EM_ROTA"}
