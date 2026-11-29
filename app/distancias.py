"""
Módulo de cálculo de distâncias, matriz de tempos e geração de trajetos reais.
Executa Dijkstra puro Python em memória sobre o grafo viário do Lago Sul (grafo.json.gz),
calcula a matriz assimétrica de tempos/distâncias por rotas e gera a polilinha contínua das ruas.
"""

import json
import gzip
import os
import math
import heapq
import sqlite3
import threading
from typing import Dict, List, Tuple, Any, Optional

_GRAFO_CACHE = {}
_CACHE_LOCK = threading.Lock()


def haversine_metros(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calcula a distância em metros entre dois pontos geográficos."""
    R = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def carregar_grafo(caminho_grafo: str) -> Optional[Dict[str, Any]]:
    """
    Carrega o grafo viário pré-processado (grafo.json.gz).
    Mantém em memória para reutilização rápida durante todo o ciclo do processo.
    """
    caminho_resolvido = caminho_grafo
    if not os.path.isabs(caminho_resolvido) and not os.path.exists(caminho_resolvido):
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        caminho_resolvido = os.path.join(base_dir, caminho_grafo)
    chave = os.path.abspath(caminho_resolvido)

    with _CACHE_LOCK:
        if chave in _GRAFO_CACHE:
            return _GRAFO_CACHE[chave]

    if not os.path.exists(caminho_resolvido):
        return None

    try:
        with gzip.open(caminho_resolvido, "rt", encoding="utf-8") as f:
            dados = json.load(f)
        with _CACHE_LOCK:
            _GRAFO_CACHE.setdefault(chave, dados)
            return _GRAFO_CACHE[chave]
    except Exception as e:
        print(f"Erro ao carregar grafo {caminho_grafo}: {e}")
        return None


_SPATIAL_GRID_CACHE: Dict[int, Dict[Tuple[int, int], List[Tuple[str, float, float]]]] = {}
GRID_SIZE_DEG = 0.005  # ~500 metros por célula

_SEGMENT_GRID_CACHE: Dict[int, Dict[Tuple[int, int], List[Tuple[Any, int, float, float, float, float]]]] = {}
SEG_GRID_SIZE_DEG = 0.002  # ~220 metros por célula


def _obter_grade_segmentos(grafo: Dict[str, Any]) -> Dict[Tuple[int, int], List[Tuple[Any, int, float, float, float, float]]]:
    """Cria e cacheia grade espacial dos segmentos de arestas (geom) para snap por projeção."""
    gid = id(grafo)
    with _CACHE_LOCK:
        if gid in _SEGMENT_GRID_CACHE:
            return _SEGMENT_GRID_CACHE[gid]

    edges = grafo.get("edges", {})
    edge_pairs = {(str(u), str(e[0])) for u, es in edges.items() for e in es}
    grade: Dict[Tuple[int, int], List[Tuple[Any, int, float, float, float, float]]] = {}

    for u, es in edges.items():
        u_str = str(u)
        for edge in es:
            v_str = str(edge[0])
            d_edge = float(edge[1])
            t_edge = float(edge[2])
            geom = edge[3] if len(edge) > 3 else []
            if not geom or len(geom) < 2:
                continue

            cum_dists = [0.0]
            for i in range(len(geom) - 1):
                latA, lonA = geom[i][0], geom[i][1]
                latB, lonB = geom[i + 1][0], geom[i + 1][1]
                cum_dists.append(cum_dists[-1] + haversine_metros(latA, lonA, latB, lonB))

            is_bidir = (v_str, u_str) in edge_pairs
            edge_info = (u_str, v_str, d_edge, t_edge, geom, cum_dists, is_bidir)

            for i in range(len(geom) - 1):
                latA, lonA = geom[i][0], geom[i][1]
                latB, lonB = geom[i + 1][0], geom[i + 1][1]
                gx_min = math.floor(min(latA, latB) / SEG_GRID_SIZE_DEG)
                gx_max = math.floor(max(latA, latB) / SEG_GRID_SIZE_DEG)
                gy_min = math.floor(min(lonA, lonB) / SEG_GRID_SIZE_DEG)
                gy_max = math.floor(max(lonA, lonB) / SEG_GRID_SIZE_DEG)
                seg_entry = (edge_info, i, latA, lonA, latB, lonB)
                for gx in range(gx_min, gx_max + 1):
                    for gy in range(gy_min, gy_max + 1):
                        celula = (gx, gy)
                        if celula not in grade:
                            grade[celula] = []
                        grade[celula].append(seg_entry)

    with _CACHE_LOCK:
        _SEGMENT_GRID_CACHE.setdefault(gid, grade)
        return _SEGMENT_GRID_CACHE[gid]


def snap_ao_segmento_mais_proximo(lat: float, lon: float, grafo: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Projeta (lat, lon) perpendicularmente no segmento de via mais próximo do grafo.
    Retorna dict com ponto projetado (proj_lat, proj_lon), nós u e v, distâncias/tempos parciais,
    distância de snap e metadados da aresta. Faz fallback para snap_ao_no_mais_proximo.
    """
    if not grafo:
        return None

    grade = _obter_grade_segmentos(grafo)
    if grade:
        gx = math.floor(lat / SEG_GRID_SIZE_DEG)
        gy = math.floor(lon / SEG_GRID_SIZE_DEG)
        cos_lat = math.cos(math.radians(lat))
        melhor = None
        menor_d2 = float("inf")

        for raio in (1, 2, 4):
            for dx in range(-raio, raio + 1):
                for dy in range(-raio, raio + 1):
                    candidatos = grade.get((gx + dx, gy + dy))
                    if not candidatos:
                        continue
                    for edge_info, seg_idx, latA, lonA, latB, lonB in candidatos:
                        vx = (lonB - lonA) * cos_lat
                        vy = latB - latA
                        len2 = vx * vx + vy * vy
                        if len2 <= 1e-18:
                            t_proj = 0.0
                            p_lat, p_lon = latA, lonA
                        else:
                            wx = (lon - lonA) * cos_lat
                            wy = lat - latA
                            t_proj = (wx * vx + wy * vy) / len2
                            if t_proj < 0.0:
                                t_proj = 0.0
                            elif t_proj > 1.0:
                                t_proj = 1.0
                            p_lat = latA + t_proj * (latB - latA)
                            p_lon = lonA + t_proj * (lonB - lonA)
                        dx_p = (lon - p_lon) * cos_lat
                        dy_p = lat - p_lat
                        d2 = dx_p * dx_p + dy_p * dy_p
                        if d2 < menor_d2:
                            menor_d2 = d2
                            melhor = (edge_info, seg_idx, t_proj, p_lat, p_lon)
            if melhor is not None and math.sqrt(menor_d2) <= raio * SEG_GRID_SIZE_DEG * cos_lat:
                break

        if melhor is not None:
            edge_info, seg_idx, t_proj, p_lat, p_lon = melhor
            u, v, d_edge, t_edge, geom, cum_dists, is_bidir = edge_info
            total_geom = cum_dists[-1]
            if total_geom > 0.0:
                dist_geom = cum_dists[seg_idx] + t_proj * (cum_dists[seg_idx + 1] - cum_dists[seg_idx])
                frac = max(0.0, min(1.0, dist_geom / total_geom))
            else:
                frac = 0.0

            return {
                "proj_lat": p_lat,
                "proj_lon": p_lon,
                "u": u,
                "v": v,
                "dist_ate_u": frac * d_edge,
                "dist_ate_v": (1.0 - frac) * d_edge,
                "tempo_ate_u": frac * t_edge,
                "tempo_ate_v": (1.0 - frac) * t_edge,
                "dist_snap_m": haversine_metros(lat, lon, p_lat, p_lon),
                "bidirecional": is_bidir,
                "d_edge": d_edge,
                "t_edge": t_edge,
                "frac": frac,
                "seg_idx": seg_idx,
                "geom": geom,
            }

    no = snap_ao_no_mais_proximo(lat, lon, grafo)
    if no is None:
        return None
    coords = grafo.get("nodes", {}).get(no)
    if not coords:
        return None
    return {
        "proj_lat": coords[0],
        "proj_lon": coords[1],
        "u": no,
        "v": no,
        "dist_ate_u": 0.0,
        "dist_ate_v": 0.0,
        "tempo_ate_u": 0.0,
        "tempo_ate_v": 0.0,
        "dist_snap_m": haversine_metros(lat, lon, coords[0], coords[1]),
        "bidirecional": True,
        "d_edge": 0.0,
        "t_edge": 0.0,
        "frac": 0.0,
        "seg_idx": 0,
        "geom": [coords],
    }


def _obter_grade_espacial(grafo: Dict[str, Any]) -> Dict[Tuple[int, int], List[Tuple[str, float, float]]]:
    """Cria e cacheia grade espacial dos nós para busca O(1)."""
    gid = id(grafo)
    with _CACHE_LOCK:
        if gid in _SPATIAL_GRID_CACHE:
            return _SPATIAL_GRID_CACHE[gid]

    nodes = grafo.get("nodes", {})
    grade: Dict[Tuple[int, int], List[Tuple[str, float, float]]] = {}
    for node_id, coords in nodes.items():
        gx = int(coords[0] / GRID_SIZE_DEG)
        gy = int(coords[1] / GRID_SIZE_DEG)
        celula = (gx, gy)
        if celula not in grade:
            grade[celula] = []
        grade[celula].append((str(node_id), coords[0], coords[1]))

    with _CACHE_LOCK:
        _SPATIAL_GRID_CACHE.setdefault(gid, grade)
        return _SPATIAL_GRID_CACHE[gid]


def snap_ao_no_mais_proximo(lat: float, lon: float, grafo: Dict[str, Any]) -> Optional[str]:
    """
    Encontra o nó viário do grafo mais próximo de uma coordenada com grade espacial O(1).
    """
    nodes = grafo.get("nodes", {})
    if not nodes:
        return None

    grade = _obter_grade_espacial(grafo)
    gx = int(lat / GRID_SIZE_DEG)
    gy = int(lon / GRID_SIZE_DEG)

    melhor_no = None
    menor_dist = float("inf")

    # Busca nas células adjacentes (raio 1 ou 2)
    for raio in (1, 2):
        for dx in range(-raio, raio + 1):
            for dy in range(-raio, raio + 1):
                candidatos = grade.get((gx + dx, gy + dy))
                if not candidatos:
                    continue
                for node_id, n_lat, n_lon in candidatos:
                    d_aprox = (lat - n_lat)**2 + (lon - n_lon)**2
                    if d_aprox < menor_dist:
                        menor_dist = d_aprox
                        melhor_no = node_id
        if melhor_no is not None:
            return melhor_no

    # Fallback global caso esteja fora da cobertura densa
    for node_id, coords in nodes.items():
        n_lat, n_lon = coords[0], coords[1]
        d_aprox = (lat - n_lat)**2 + (lon - n_lon)**2
        if d_aprox < menor_dist:
            menor_dist = d_aprox
            melhor_no = str(node_id)

    return melhor_no


def calcular_distancia_fallback(lat1: float, lon1: float, lat2: float, lon2: float, velocidade_kmh: float = 30.0) -> Tuple[float, float]:
    """
    Fallback geométrico quando o grafo não estiver presente ou para pontos fora da malha.
    """
    dist_reta = haversine_metros(lat1, lon1, lat2, lon2)
    dist_real = dist_reta * 1.4
    vel_ms = max(5.0, (velocidade_kmh * 1000.0) / 3600.0)
    tempo_segundos = dist_real / vel_ms
    return dist_real, tempo_segundos


_GRAFO_BIDIR_CACHE = {}


def obter_grafo_bidirecional(grafo: Dict[str, Any]) -> Dict[str, List[Any]]:
    """Gera e cacheia versão bidirecional do grafo viário para fallback de vias sem saída ou gaps no OSM."""
    grafo_id = id(grafo)
    with _CACHE_LOCK:
        if grafo_id in _GRAFO_BIDIR_CACHE:
            return _GRAFO_BIDIR_CACHE[grafo_id]

    adj_dir = grafo.get("edges", {})
    adj_bidir = {u: list(edges) for u, edges in adj_dir.items()}

    for u, edges in adj_dir.items():
        for edge in edges:
            v = str(edge[0])
            d_edge = edge[1]
            t_edge = edge[2]
            geom = edge[3] if len(edge) > 3 else []
            geom_rev = list(reversed(geom)) if geom else []

            if v not in adj_bidir:
                adj_bidir[v] = []
            if not any(str(e[0]) == str(u) for e in adj_bidir[v]):
                adj_bidir[v].append([u, d_edge, t_edge, geom_rev])

    with _CACHE_LOCK:
        _GRAFO_BIDIR_CACHE.setdefault(grafo_id, adj_bidir)
        return _GRAFO_BIDIR_CACHE[grafo_id]


_DIJKSTRA_CACHE: Dict[Tuple[int, str, str], Tuple[Optional[float], Optional[float], List[List[float]]]] = {}


def dijkstra_caminho(
    origem_node: str,
    destino_node: str,
    grafo: Dict[str, Any]
) -> Tuple[Optional[float], Optional[float], List[List[float]]]:
    """
    Calcula o caminho mais curto e rápido pelas ruas entre dois nós do grafo viário.
    Retorna (distancia_metros, tempo_segundos, polilinha_coordenadas).
    """
    if origem_node == destino_node:
        coords = grafo.get("nodes", {}).get(origem_node, [])
        return 0.0, 0.0, [coords] if coords else []

    chave_cache = (id(grafo), origem_node, destino_node)
    with _CACHE_LOCK:
        if chave_cache in _DIJKSTRA_CACHE:
            return _DIJKSTRA_CACHE[chave_cache]

    def _executar_busca(adjacencias):
        distancias = {origem_node: 0.0}
        tempos = {origem_node: 0.0}
        pred = {}
        heap = [(0.0, 0.0, origem_node)]
        sucesso = False

        while heap:
            t_atual, d_atual, u = heapq.heappop(heap)
            if u == destino_node:
                sucesso = True
                break
            if t_atual > tempos.get(u, float("inf")):
                continue

            for edge in adjacencias.get(u, []):
                v = str(edge[0])
                d_edge = edge[1]
                t_edge = edge[2]
                geom_edge = edge[3] if len(edge) > 3 else []

                novo_t = t_atual + t_edge
                novo_d = d_atual + d_edge

                if novo_t < tempos.get(v, float("inf")):
                    tempos[v] = novo_t
                    distancias[v] = novo_d
                    pred[v] = (u, geom_edge)
                    heapq.heappush(heap, (novo_t, novo_d, v))

        if not sucesso or destino_node not in distancias:
            return None, None, []

        curr = destino_node
        segmentos = []
        while curr in pred:
            u_ant, geom = pred[curr]
            if geom:
                segmentos.append(geom)
            curr = u_ant

        polilinha = []
        for geom in reversed(segmentos):
            if not polilinha:
                polilinha.extend(geom)
            else:
                polilinha.extend(geom[1:] if len(geom) > 1 else geom)

        return distancias[destino_node], tempos[destino_node], polilinha

    # 1. Tenta com direcional estrito (mão de trânsito)
    d, t, poly = _executar_busca(grafo.get("edges", {}))
    if d is not None:
        with _CACHE_LOCK:
            if len(_DIJKSTRA_CACHE) > 10000:
                _DIJKSTRA_CACHE.clear()
            _DIJKSTRA_CACHE[chave_cache] = (d, t, poly)
        return d, t, poly

    # 2. Se falhar, busca relaxada bidirecional na malha
    adj_bidir = obter_grafo_bidirecional(grafo)
    resultado = _executar_busca(adj_bidir)
    with _CACHE_LOCK:
        if len(_DIJKSTRA_CACHE) > 10000:
            _DIJKSTRA_CACHE.clear()
        _DIJKSTRA_CACHE[chave_cache] = resultado
    return resultado


def _dedup_poly(pontos: List[List[float]]) -> List[List[float]]:
    """Remove pontos consecutivos idênticos de uma polilinha."""
    if not pontos:
        return []
    res = [pontos[0]]
    for pt in pontos[1:]:
        if abs(pt[0] - res[-1][0]) > 1e-7 or abs(pt[1] - res[-1][1]) > 1e-7:
            res.append(pt)
    return res


def _montar_polilinha_final(
    poly_via: List[List[float]],
    s1: Dict[str, Any],
    s2: Dict[str, Any],
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float
) -> List[List[float]]:
    """Inicia/encerra a polilinha no ponto projetado, adicionando conector curto ao pino se <= 35m."""
    pontos: List[List[float]] = []
    if s1["dist_snap_m"] <= 35.0 and s1["dist_snap_m"] > 0.5:
        pontos.append([lat1, lon1])
    pontos.extend(poly_via)
    if s2["dist_snap_m"] <= 35.0 and s2["dist_snap_m"] > 0.5:
        pontos.append([lat2, lon2])
    return _dedup_poly(pontos)


def _distancia_mesma_aresta(s1: Dict[str, Any], s2: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Retorna (dist_m, tempo_s) se s1 e s2 estiverem na mesma via com percurso direto válido."""
    if s1["u"] == s1["v"] or s2["u"] == s2["v"]:
        return None
    if s1["u"] == s2["u"] and s1["v"] == s2["v"]:
        if s1["frac"] <= s2["frac"]:
            df = s2["frac"] - s1["frac"]
            return df * s1["d_edge"], df * s1["t_edge"]
        if s1["bidirecional"]:
            df = s1["frac"] - s2["frac"]
            return df * s1["d_edge"], df * s1["t_edge"]
    elif s1["u"] == s2["v"] and s1["v"] == s2["u"] and s1["bidirecional"] and len(s1["geom"]) == len(s2["geom"]):
        frac2_uv = 1.0 - s2["frac"]
        df = abs(s1["frac"] - frac2_uv)
        return df * s1["d_edge"], df * s1["t_edge"]
    return None


def calcular_rota_entre_pontos(
    lat1: float, lon1: float,
    lat2: float, lon2: float,
    grafo: Optional[Dict[str, Any]],
    vel_kmh: float = 30.0
) -> Tuple[float, float, List[List[float]]]:
    """
    Calcula o percurso real pelas ruas entre duas coordenadas arbitrárias.
    Projeta no segmento de via mais próximo, pondera até os nós u e v corretos,
    e retorna distância, tempo e o trajeto em polilinha.
    """
    if grafo:
        s1 = snap_ao_segmento_mais_proximo(lat1, lon1, grafo)
        s2 = snap_ao_segmento_mais_proximo(lat2, lon2, grafo)
        if s1 and s2:
            p1_proj = [s1["proj_lat"], s1["proj_lon"]]
            p2_proj = [s2["proj_lat"], s2["proj_lon"]]
            geom1 = s1["geom"]
            geom2 = s2["geom"]

            # Caso 1: ambos na mesma aresta (ou oposta em via bidirecional)
            if s1["u"] != s1["v"] and s1["u"] == s2["u"] and s1["v"] == s2["v"]:
                if s1["frac"] <= s2["frac"]:
                    df = s2["frac"] - s1["frac"]
                    d_m = df * s1["d_edge"]
                    t_s = df * s1["t_edge"]
                    poly_via = [p1_proj] + geom1[s1["seg_idx"] + 1 : s2["seg_idx"] + 1] + [p2_proj]
                    return d_m, t_s, _montar_polilinha_final(poly_via, s1, s2, lat1, lon1, lat2, lon2)
                elif s1["bidirecional"]:
                    df = s1["frac"] - s2["frac"]
                    d_m = df * s1["d_edge"]
                    t_s = df * s1["t_edge"]
                    poly_via = [p1_proj] + list(reversed(geom1[s2["seg_idx"] + 1 : s1["seg_idx"] + 1])) + [p2_proj]
                    return d_m, t_s, _montar_polilinha_final(poly_via, s1, s2, lat1, lon1, lat2, lon2)
            elif s1["u"] != s1["v"] and s1["u"] == s2["v"] and s1["v"] == s2["u"] and s1["bidirecional"] and len(geom1) == len(geom2):
                frac2_uv = 1.0 - s2["frac"]
                df = abs(s1["frac"] - frac2_uv)
                d_m = df * s1["d_edge"]
                t_s = df * s1["t_edge"]
                seg2_on_geom1 = (len(geom1) - 2) - s2["seg_idx"]
                if s1["frac"] <= frac2_uv:
                    poly_via = [p1_proj] + geom1[s1["seg_idx"] + 1 : seg2_on_geom1 + 1] + [p2_proj]
                else:
                    poly_via = [p1_proj] + list(reversed(geom1[seg2_on_geom1 + 1 : s1["seg_idx"] + 1])) + [p2_proj]
                return d_m, t_s, _montar_polilinha_final(poly_via, s1, s2, lat1, lon1, lat2, lon2)

            # Caso 2: conecta ponto projetado aos nós u e v corretos
            saidas = [(
                s1["v"], s1["dist_ate_v"], s1["tempo_ate_v"],
                [p1_proj] + (geom1[s1["seg_idx"] + 1:] if len(geom1) > 1 else [])
            )]
            if s1["bidirecional"] and s1["u"] != s1["v"]:
                saidas.append((
                    s1["u"], s1["dist_ate_u"], s1["tempo_ate_u"],
                    [p1_proj] + (list(reversed(geom1[:s1["seg_idx"] + 1])) if len(geom1) > 1 else [])
                ))

            entradas = [(
                s2["u"], s2["dist_ate_u"], s2["tempo_ate_u"],
                (geom2[:s2["seg_idx"] + 1] if len(geom2) > 1 else []) + [p2_proj]
            )]
            if s2["bidirecional"] and s2["u"] != s2["v"]:
                entradas.append((
                    s2["v"], s2["dist_ate_v"], s2["tempo_ate_v"],
                    (list(reversed(geom2[s2["seg_idx"] + 1:])) if len(geom2) > 1 else []) + [p2_proj]
                ))

            melhor_t = float("inf")
            melhor_res = None
            for n_out, d_out, t_out, poly_out in saidas:
                for n_in, d_in, t_in, poly_in in entradas:
                    d_mid, t_mid, geom_mid = dijkstra_caminho(n_out, n_in, grafo)
                    if d_mid is not None:
                        d_tot = d_out + d_mid + d_in
                        t_tot = t_out + t_mid + t_in
                        if t_tot < melhor_t:
                            melhor_t = t_tot
                            melhor_res = (d_tot, t_tot, poly_out, geom_mid, poly_in)

            if melhor_res is not None:
                d_tot, t_tot, poly_out, geom_mid, poly_in = melhor_res
                poly_via = (
                    list(poly_out)
                    + (geom_mid[1:] if len(geom_mid) > 1 else geom_mid)
                    + (poly_in[1:] if len(poly_in) > 1 else poly_in)
                )
                return d_tot, t_tot, _montar_polilinha_final(poly_via, s1, s2, lat1, lon1, lat2, lon2)

    d_m, t_s = calcular_distancia_fallback(lat1, lon1, lat2, lon2, vel_kmh)
    return d_m, t_s, [[lat1, lon1], [lat2, lon2]]


def _dijkstra_multiplos_destinos(
    origem_node: str,
    destinos_alvo: set,
    adjacencias: Dict[str, List[Any]]
) -> Tuple[Dict[str, float], Dict[str, float]]:
    """
    Executa Dijkstra de fonte única (`origem_node`) até atingir todos os `destinos_alvo`
    (ou esgotar a componente conexa), retornando ({no: dist_m}, {no: tempo_s}).
    """
    return _dijkstra_multi_origem([(origem_node, 0.0, 0.0)], destinos_alvo, adjacencias)


def _dijkstra_multi_origem(
    origens: List[Tuple[str, float, float]],
    destinos_alvo: set,
    adjacencias: Dict[str, List[Any]]
) -> Tuple[Dict[str, float], Dict[str, float]]:
    """
    Executa Dijkstra com múltiplas origens ponderadas (nó, dist_inicial, tempo_inicial)
    até atingir todos os `destinos_alvo`, retornando ({no: dist_m}, {no: tempo_s}).
    """
    distancias: Dict[str, float] = {}
    tempos: Dict[str, float] = {}
    heap: List[Tuple[float, float, str]] = []

    for n_out, d_out, t_out in origens:
        if t_out < tempos.get(n_out, float("inf")):
            tempos[n_out] = t_out
            distancias[n_out] = d_out
            heapq.heappush(heap, (t_out, d_out, n_out))

    restantes = set(destinos_alvo)
    while heap and restantes:
        t_atual, d_atual, u = heapq.heappop(heap)
        if t_atual > tempos.get(u, float("inf")):
            continue
        restantes.discard(u)
        if not restantes:
            break

        for edge in adjacencias.get(u, []):
            v = str(edge[0])
            d_edge = edge[1]
            t_edge = edge[2]
            novo_t = t_atual + t_edge
            if novo_t < tempos.get(v, float("inf")):
                novo_d = d_atual + d_edge
                tempos[v] = novo_t
                distancias[v] = novo_d
                heapq.heappush(heap, (novo_t, novo_d, v))

    return distancias, tempos


_ORIGEM_COORD_CACHE: Dict[Tuple[str, int], Tuple[float, float]] = {}


def obter_matriz_distancias(
    pontos: List[Dict[str, Any]],
    at_id: str,
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    ponto_origem: Optional[Dict[str, Any]] = None,
    ponto_gps: Optional[Dict[str, Any]] = None
) -> Dict[Tuple[int, int], Tuple[float, float]]:
    """
    Retorna a matriz {(origem_id, destino_id): (distancia_metros, tempo_segundos)}.
    Calcula pelo grafo viário das ruas do Lago Sul e cacheia no SQLite.
    - ponto_origem (id = -1): base oficial fixa (Base de Saída), persistida em matriz_cache.
    - ponto_gps (id = -2): posição GPS dinâmica opcional para recálculo em rota em O(1) Dijkstra.
    """
    matriz = {}
    todos_pontos = list(pontos)
    if ponto_origem and not any(p["id"] == ponto_origem["id"] for p in todos_pontos):
        todos_pontos.insert(0, ponto_origem)

    ids_existentes = set(p["id"] for p in todos_pontos)

    # 1. Carrega do banco o que já estiver cacheado
    rows = conn.execute("""
        SELECT origem_id, destino_id, distancia_m, tempo_s
        FROM matriz_cache
        WHERE at_id = ?
    """, (at_id,)).fetchall()

    for r in rows:
        o, d = r["origem_id"], r["destino_id"]
        if o in ids_existentes and d in ids_existentes:
            matriz[(o, d)] = (r["distancia_m"], r["tempo_s"])

    # Se ponto_origem (-1) foi passado, só invalida o cache de -1 se a coordenada mudou
    if ponto_origem and ponto_origem.get("id") == -1:
        coord_atual = (round(float(ponto_origem["lat"]), 5), round(float(ponto_origem["lon"]), 5))
        chave_orig = (at_id, -1)
        with _CACHE_LOCK:
            coord_ant = _ORIGEM_COORD_CACHE.get(chave_orig)
        if coord_ant is None:
            # Se já está no banco e coincide com a base_inicial da config, registra como válido
            base_cfg = config.get("base_inicial") or {"lat": -15.836000, "lon": -47.870000}
            coord_base = (round(float(base_cfg.get("lat", -15.836000)), 5), round(float(base_cfg.get("lon", -47.870000)), 5))
            if coord_atual == coord_base and any(k[0] == -1 for k in matriz):
                with _CACHE_LOCK:
                    _ORIGEM_COORD_CACHE[chave_orig] = coord_atual
            else:
                for p in todos_pontos:
                    matriz.pop((-1, p["id"]), None)
                    matriz.pop((p["id"], -1), None)
                with _CACHE_LOCK:
                    _ORIGEM_COORD_CACHE[chave_orig] = coord_atual
        elif coord_ant != coord_atual:
            for p in todos_pontos:
                matriz.pop((-1, p["id"]), None)
                matriz.pop((p["id"], -1), None)
            with _CACHE_LOCK:
                _ORIGEM_COORD_CACHE[chave_orig] = coord_atual

    # Verifica se a matriz persistente (incluindo -1) já está completa (N x N)
    completa = True
    for p1 in todos_pontos:
        for p2 in todos_pontos:
            if (p1["id"], p2["id"]) not in matriz:
                completa = False
                break
        if not completa:
            break

    regiao_id = (
        (pontos[0].get("regiao") if pontos else None)
        or (ponto_origem.get("regiao") if ponto_origem else None)
        or "lago-sul"
    )
    regiao_cfg = config.get("regioes", {}).get(regiao_id, {})
    caminho_grafo = regiao_cfg.get("arquivo_grafo", "dados/regioes/lago-sul/grafo.json.gz")
    vel_kmh = config.get("tempos_padrao", {}).get("velocidade_media_kmh", 30.0)

    def _aplicar_heuristica_travessia(p1: Dict[str, Any], p2: Dict[str, Any], dist_m: float, tempo_s: float) -> Tuple[float, float]:
        q1 = (p1.get("quadra") or "").strip()
        q2 = (p2.get("quadra") or "").strip()
        if q1 and q1 == q2 and p1["id"] != p2["id"] and p1["id"] >= 0 and p2["id"] >= 0:
            d_hav = haversine_metros(p1["lat"], p1["lon"], p2["lat"], p2["lon"])
            if d_hav <= 35.0 and dist_m > 250.0:
                d_eff = d_hav * 1.4
                vel_ms = max(5.0, (vel_kmh * 1000.0) / 3600.0)
                return d_eff, d_eff / vel_ms
        return dist_m, tempo_s

    if not completa:
        # 2. Calcula as distâncias faltantes usando snap por projeção + Dijkstra multi-destino
        grafo = carregar_grafo(caminho_grafo)
        novos_registros = []

        snap_cache = {}
        def get_snap(lat, lon):
            chave = (round(lat, 5), round(lon, 5))
            if chave not in snap_cache:
                snap_cache[chave] = snap_ao_segmento_mais_proximo(lat, lon, grafo) if grafo else None
            return snap_cache[chave]

        snaps_por_ponto = {}
        saidas_dir = {}
        entradas_dir = {}
        saidas_bidir = {}
        entradas_bidir = {}
        alvos_dir = set()

        for p in todos_pontos:
            pid = p["id"]
            s = get_snap(p["lat"], p["lon"])
            snaps_por_ponto[pid] = s
            if s:
                s_dir = [(s["v"], s["dist_ate_v"], s["tempo_ate_v"])]
                if s["bidirecional"] and s["u"] != s["v"]:
                    s_dir.append((s["u"], s["dist_ate_u"], s["tempo_ate_u"]))
                saidas_dir[pid] = s_dir

                e_dir = [(s["u"], s["dist_ate_u"], s["tempo_ate_u"])]
                if s["bidirecional"] and s["u"] != s["v"]:
                    e_dir.append((s["v"], s["dist_ate_v"], s["tempo_ate_v"]))
                entradas_dir[pid] = e_dir
                for n_in, _, _ in e_dir:
                    alvos_dir.add(n_in)

                s_bi = [(s["v"], s["dist_ate_v"], s["tempo_ate_v"])]
                if s["u"] != s["v"]:
                    s_bi.append((s["u"], s["dist_ate_u"], s["tempo_ate_u"]))
                saidas_bidir[pid] = s_bi

                e_bi = [(s["u"], s["dist_ate_u"], s["tempo_ate_u"])]
                if s["u"] != s["v"]:
                    e_bi.append((s["v"], s["dist_ate_v"], s["tempo_ate_v"]))
                entradas_bidir[pid] = e_bi

        dist_dir_por_chave = {}
        dist_bidir_por_chave = {}
        edges_dir = grafo.get("edges", {}) if grafo else {}
        adj_bidir_cache = None

        for p1 in todos_pontos:
            id1, lat1, lon1 = p1["id"], p1["lat"], p1["lon"]
            s1 = snaps_por_ponto[id1]

            faltantes = [p2 for p2 in todos_pontos if id1 != p2["id"] and (id1, p2["id"]) not in matriz]
            matriz[(id1, id1)] = (0.0, 0.0)
            if not faltantes:
                continue

            d_map, t_map = {}, {}
            if grafo and s1:
                chave_dir = tuple(sorted(saidas_dir[id1]))
                if chave_dir not in dist_dir_por_chave:
                    dist_dir_por_chave[chave_dir] = _dijkstra_multi_origem(saidas_dir[id1], alvos_dir, edges_dir)
                d_map, t_map = dist_dir_por_chave[chave_dir]

            pendentes_bidir = []
            for p2 in faltantes:
                id2, lat2, lon2 = p2["id"], p2["lat"], p2["lon"]
                s2 = snaps_por_ponto[id2]
                dist_m, tempo_s = None, None

                if grafo and s1 and s2:
                    direto = _distancia_mesma_aresta(s1, s2)
                    if direto is not None:
                        dist_m, tempo_s = direto
                    else:
                        melhor_t = float("inf")
                        for n_in, d_in, t_in in entradas_dir[id2]:
                            if n_in in t_map:
                                t_tot = t_map[n_in] + t_in
                                if t_tot < melhor_t:
                                    melhor_t = t_tot
                                    dist_m = d_map[n_in] + d_in
                                    tempo_s = t_tot

                if dist_m is None and grafo and s1 and s2:
                    pendentes_bidir.append((p2, s2))
                else:
                    if dist_m is None:
                        dist_m, tempo_s = calcular_distancia_fallback(lat1, lon1, lat2, lon2, vel_kmh)
                    dist_m, tempo_s = _aplicar_heuristica_travessia(p1, p2, dist_m, tempo_s)
                    matriz[(id1, id2)] = (dist_m, tempo_s)
                    novos_registros.append((at_id, id1, id2, dist_m, tempo_s))

            if pendentes_bidir:
                if adj_bidir_cache is None:
                    adj_bidir_cache = obter_grafo_bidirecional(grafo)
                alvos_bi_p1 = {n_in for p2, _ in pendentes_bidir for n_in, _, _ in entradas_bidir[p2["id"]]}
                chave_bi = tuple(sorted(saidas_bidir[id1]))
                if chave_bi not in dist_bidir_por_chave or not alvos_bi_p1.issubset(dist_bidir_por_chave[chave_bi][0].keys()):
                    dist_bidir_por_chave[chave_bi] = _dijkstra_multi_origem(saidas_bidir[id1], alvos_bi_p1, adj_bidir_cache)
                d_bmap, t_bmap = dist_bidir_por_chave[chave_bi]

                for p2, s2 in pendentes_bidir:
                    id2, lat2, lon2 = p2["id"], p2["lat"], p2["lon"]
                    dist_m, tempo_s = None, None
                    melhor_t = float("inf")
                    for n_in, d_in, t_in in entradas_bidir[id2]:
                        if n_in in t_bmap:
                            t_tot = t_bmap[n_in] + t_in
                            if t_tot < melhor_t:
                                melhor_t = t_tot
                                dist_m = d_bmap[n_in] + d_in
                                tempo_s = t_tot
                    if dist_m is None:
                        dist_m, tempo_s = calcular_distancia_fallback(lat1, lon1, lat2, lon2, vel_kmh)
                    dist_m, tempo_s = _aplicar_heuristica_travessia(p1, p2, dist_m, tempo_s)
                    matriz[(id1, id2)] = (dist_m, tempo_s)
                    novos_registros.append((at_id, id1, id2, dist_m, tempo_s))

        if novos_registros:
            conn.executemany("""
                INSERT OR REPLACE INTO matriz_cache (at_id, origem_id, destino_id, distancia_m, tempo_s)
                VALUES (?, ?, ?, ?, ?)
            """, novos_registros)
            conn.commit()
    else:
        # Garante heurística de travessia mesmo quando a matriz já estava cacheada no SQLite
        for p1 in todos_pontos:
            for p2 in todos_pontos:
                chave = (p1["id"], p2["id"])
                if chave in matriz and p1["id"] != p2["id"]:
                    dm, ts = matriz[chave]
                    matriz[chave] = _aplicar_heuristica_travessia(p1, p2, dm, ts)

    # 3. Se ponto_gps dinâmico (ex: id = -2) foi fornecido, calcula Dijkstra de ponto_gps para todas as paradas
    if ponto_gps and "lat" in ponto_gps and "lon" in ponto_gps:
        id_gps = int(ponto_gps.get("id", -2))
        lat_g, lon_g = float(ponto_gps["lat"]), float(ponto_gps["lon"])
        grafo = carregar_grafo(caminho_grafo)
        s_gps = snap_ao_segmento_mais_proximo(lat_g, lon_g, grafo) if grafo else None
        snaps_dest = {}
        alvos_gps = set()
        for p in pontos:
            sd = snap_ao_segmento_mais_proximo(p["lat"], p["lon"], grafo) if grafo else None
            snaps_dest[p["id"]] = sd
            if sd:
                alvos_gps.add(sd["u"])
                if sd["u"] != sd["v"]:
                    alvos_gps.add(sd["v"])

        edges_dir = grafo.get("edges", {}) if grafo else {}
        dist_gps_dir = {}
        dist_gps_bidir = {}
        saidas_gps_dir = []
        saidas_gps_bidir = []
        if grafo and s_gps and alvos_gps:
            saidas_gps_dir = [(s_gps["v"], s_gps["dist_ate_v"], s_gps["tempo_ate_v"])]
            if s_gps["bidirecional"] and s_gps["u"] != s_gps["v"]:
                saidas_gps_dir.append((s_gps["u"], s_gps["dist_ate_u"], s_gps["tempo_ate_u"]))
            saidas_gps_bidir = [(s_gps["v"], s_gps["dist_ate_v"], s_gps["tempo_ate_v"])]
            if s_gps["u"] != s_gps["v"]:
                saidas_gps_bidir.append((s_gps["u"], s_gps["dist_ate_u"], s_gps["tempo_ate_u"]))
            for n_out, _, _ in saidas_gps_dir:
                if n_out not in dist_gps_dir:
                    dist_gps_dir[n_out] = _dijkstra_multiplos_destinos(n_out, alvos_gps, edges_dir)

        matriz[(id_gps, id_gps)] = (0.0, 0.0)
        adj_bidir_g = None
        for p in pontos:
            pid = p["id"]
            sd = snaps_dest.get(pid)
            dm, ts = None, None
            if grafo and s_gps and sd:
                direto = _distancia_mesma_aresta(s_gps, sd)
                if direto is not None:
                    dm, ts = direto
                else:
                    entradas_d = [(sd["u"], sd["dist_ate_u"], sd["tempo_ate_u"])]
                    if sd["bidirecional"] and sd["u"] != sd["v"]:
                        entradas_d.append((sd["v"], sd["dist_ate_v"], sd["tempo_ate_v"]))
                    melhor_t = float("inf")
                    for n_out, d_out, t_out in saidas_gps_dir:
                        d_map_g, t_map_g = dist_gps_dir.get(n_out, ({}, {}))
                        for n_in, d_in, t_in in entradas_d:
                            if n_in in d_map_g:
                                t_tot = t_out + t_map_g[n_in] + t_in
                                if t_tot < melhor_t:
                                    melhor_t = t_tot
                                    dm = d_out + d_map_g[n_in] + d_in
                                    ts = t_tot
                    if dm is None:
                        if adj_bidir_g is None:
                            adj_bidir_g = obter_grafo_bidirecional(grafo)
                        for n_out, _, _ in saidas_gps_bidir:
                            if n_out not in dist_gps_bidir:
                                dist_gps_bidir[n_out] = _dijkstra_multiplos_destinos(n_out, alvos_gps, adj_bidir_g)
                        entradas_bi = [(sd["u"], sd["dist_ate_u"], sd["tempo_ate_u"])]
                        if sd["u"] != sd["v"]:
                            entradas_bi.append((sd["v"], sd["dist_ate_v"], sd["tempo_ate_v"]))
                        melhor_t = float("inf")
                        for n_out, d_out, t_out in saidas_gps_bidir:
                            d_bmap_g, t_bmap_g = dist_gps_bidir.get(n_out, ({}, {}))
                            for n_in, d_in, t_in in entradas_bi:
                                if n_in in d_bmap_g:
                                    t_tot = t_out + t_bmap_g[n_in] + t_in
                                    if t_tot < melhor_t:
                                        melhor_t = t_tot
                                        dm = d_out + d_bmap_g[n_in] + d_in
                                        ts = t_tot
            if dm is None:
                dm, ts = calcular_distancia_fallback(lat_g, lon_g, p["lat"], p["lon"], vel_kmh)
            matriz[(id_gps, pid)] = (dm, ts)

    return matriz


def gerar_polilinha_trajeto(
    paradas_ordenadas: List[Dict[str, Any]],
    config: Optional[Dict[str, Any]] = None,
    ponto_inicial: Optional[Tuple[float, float]] = None
) -> List[List[float]]:
    """
    Gera a polilinha geográfica contínua seguindo o traçado exato das ruas entre todas as paradas.
    Se ponto_inicial for fornecido (ex: coordenadas da base de saída), inclui o percurso inicial pelas ruas.
    """
    if not paradas_ordenadas and not ponto_inicial:
        return []

    caminho_grafo = "dados/regioes/lago-sul/grafo.json.gz"
    if config:
        regiao_id = paradas_ordenadas[0].get("regiao", "lago-sul") if paradas_ordenadas else "lago-sul"
        regiao_cfg = config.get("regioes", {}).get(regiao_id, {})
        caminho_grafo = regiao_cfg.get("arquivo_grafo", caminho_grafo)

    grafo = carregar_grafo(caminho_grafo)

    trajeto_completo = []

    # Se houver ponto inicial e paradas, conecta da base até a primeira parada pelas ruas
    if ponto_inicial and paradas_ordenadas:
        p_prim = paradas_ordenadas[0]
        _, _, trecho_base = calcular_rota_entre_pontos(
            ponto_inicial[0], ponto_inicial[1],
            p_prim["lat"], p_prim["lon"],
            grafo
        )
        if trecho_base:
            trajeto_completo.extend(trecho_base)

    for i in range(len(paradas_ordenadas) - 1):
        p1 = paradas_ordenadas[i]
        p2 = paradas_ordenadas[i + 1]

        _, _, trecho = calcular_rota_entre_pontos(p1["lat"], p1["lon"], p2["lat"], p2["lon"], grafo)
        if not trajeto_completo:
            trajeto_completo.extend(trecho)
        else:
            trajeto_completo.extend(trecho[1:] if len(trecho) > 1 else trecho)

    if not trajeto_completo:
        simples = []
        if ponto_inicial:
            simples.append([ponto_inicial[0], ponto_inicial[1]])
        simples.extend([[p["lat"], p["lon"]] for p in paradas_ordenadas])
        return simples

    return trajeto_completo
