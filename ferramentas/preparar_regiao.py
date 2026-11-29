#!/usr/bin/env python3
"""
ferramentas/preparar_regiao.py:
Extrai a malha viária do OpenStreetMap para uma região delimitada (bbox),
constrói o grafo viário direcionado (com distâncias, tempos e polilinhas das vias)
e gera os arquivos offline para o roteirizador:
  - dados/regioes/<id>/grafo.json.gz (para cálculo de Dijkstra em distancias.py)
  - dados/regioes/<id>/malha_viaria.json.gz (para renderização vetorial offline no Leaflet)

Uso:
  python3 ferramentas/preparar_regiao.py lago-sul
"""

import sys
import os
import json
import gzip
import math
import urllib.request
import urllib.parse
from typing import Dict, List, Any, Tuple

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
CONFIG_EXAMPLE_PATH = os.path.join(BASE_DIR, "config.example.json")


def haversine_metros(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


# Velocidades médias estimadas por tipo de via (km/h)
VELOCIDADES_KMH = {
    "motorway": 70.0,
    "trunk": 60.0,
    "primary": 50.0,
    "secondary": 40.0,
    "tertiary": 35.0,
    "residential": 25.0,
    "living_street": 20.0,
    "unclassified": 30.0,
    "service": 15.0
}


def baixar_dados_osm(min_lat: float, min_lon: float, max_lat: float, max_lon: float) -> Dict[str, Any]:
    bbox = f"{min_lat},{min_lon},{max_lat},{max_lon}"
    print(f"📡 Baixando malha viária via Overpass API para bbox [{bbox}]...")

    query = f"""
    [out:json][timeout:60];
    (
      way["highway"]["highway"!~"footway|path|pedestrian|steps|cycleway|construction|track|proposed"]({bbox});
    );
    out body;
    >;
    out skel qt;
    """

    url = "https://overpass-api.de/api/interpreter"
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode({"data": query}).encode("utf-8"),
        headers={"User-Agent": "RotasShopee-Preparador/1.0"}
    )

    with urllib.request.urlopen(req, timeout=90) as resp:
        conteudo = resp.read().decode("utf-8")
        return json.loads(conteudo)


def processar_elementos_osm(elementos: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    nodes_coords = {}
    ways = []

    for el in elementos:
        t = el.get("type")
        if t == "node":
            nodes_coords[el["id"]] = (round(el["lat"], 6), round(el["lon"], 6))
        elif t == "way":
            tags = el.get("tags", {})
            hw = tags.get("highway")
            if hw:
                ways.append({
                    "id": el["id"],
                    "nodes": el.get("nodes", []),
                    "highway": hw,
                    "name": tags.get("name", ""),
                    "oneway": tags.get("oneway", "no"),
                    "maxspeed": tags.get("maxspeed")
                })

    print(f"📦 Nós OSM: {len(nodes_coords):,}, Vias OSM: {len(ways):,}")

    # Identifica nós de interseção (nós que aparecem em mais de uma via ou extremidades)
    node_usage = {}
    for w in ways:
        w_nodes = w["nodes"]
        for idx, nid in enumerate(w_nodes):
            if nid in nodes_coords:
                node_usage[nid] = node_usage.get(nid, 0) + 1

    intersecoes = set()
    for w in ways:
        w_nodes = [nid for nid in w["nodes"] if nid in nodes_coords]
        if not w_nodes:
            continue
        intersecoes.add(w_nodes[0])
        intersecoes.add(w_nodes[-1])
        for nid in w_nodes[1:-1]:
            if node_usage.get(nid, 0) > 1:
                intersecoes.add(nid)

    # Grafo direcionado
    # nodes: {str(node_id): [lat, lon]}
    # edges: {str(node_id): [[target_node_id, dist_m, tempo_s, [[lat, lon], ...]]]}
    grafo_nodes = {}
    for nid in intersecoes:
        grafo_nodes[str(nid)] = [nodes_coords[nid][0], nodes_coords[nid][1]]

    grafo_edges = {str(nid): [] for nid in intersecoes}

    # Malha vetorial simplificada para renderização no mapa
    # Lista de vias com coordenadas e hierarquia
    malha_vias = []

    for w in ways:
        w_nodes = [nid for nid in w["nodes"] if nid in nodes_coords]
        if len(w_nodes) < 2:
            continue

        hw = w["highway"]
        vel_kmh = VELOCIDADES_KMH.get(hw, 30.0)
        oneway = w["oneway"] in ("yes", "1", "true")
        reverse_oneway = w["oneway"] in ("-1", "reverse")

        # Registra geometria para a malha vetorial do mapa
        coords_completa = [[nodes_coords[nid][0], nodes_coords[nid][1]] for nid in w_nodes]
        nome_via = w["name"]
        if coords_completa:
            c0 = coords_completa[0]
            if nome_via == "SHIS QI 23 Conjunto 18" and -15.846 < c0[0] < -15.844 and -47.845 < c0[1] < -47.842:
                nome_via = "SHIS QI 23 Conjunto 8"
            elif nome_via == "SHIS QI 23 Conjunto 19" and -15.846 < c0[0] < -15.844 and -47.843 < c0[1] < -47.840:
                nome_via = "SHIS QI 23 Conjunto 9"
        malha_vias.append({
            "nome": nome_via,
            "tipo": hw,
            "coords": coords_completa
        })

        # Divide a via entre interseções sucessivas
        segmento_coords = [nodes_coords[w_nodes[0]]]
        ultimo_no_intersecao = w_nodes[0]

        for nid in w_nodes[1:]:
            segmento_coords.append(nodes_coords[nid])
            if nid in intersecoes:
                # Calcula distância do segmento
                dist_seg = 0.0
                for i in range(len(segmento_coords) - 1):
                    p1 = segmento_coords[i]
                    p2 = segmento_coords[i + 1]
                    dist_seg += haversine_metros(p1[0], p1[1], p2[0], p2[1])

                tempo_seg = max(1.0, (dist_seg / (vel_kmh * 1000.0 / 3600.0)))

                u_str = str(ultimo_no_intersecao)
                v_str = str(nid)
                geom_uv = [[p[0], p[1]] for p in segmento_coords]

                # Direção normal
                if not reverse_oneway:
                    grafo_edges[u_str].append([v_str, round(dist_seg, 1), round(tempo_seg, 1), geom_uv])

                # Sentido inverso (se mão dupla)
                if not oneway and not reverse_oneway:
                    geom_vu = list(reversed(geom_uv))
                    grafo_edges[v_str].append([u_str, round(dist_seg, 1), round(tempo_seg, 1), geom_vu])
                elif reverse_oneway:
                    geom_vu = list(reversed(geom_uv))
                    grafo_edges[v_str].append([u_str, round(dist_seg, 1), round(tempo_seg, 1), geom_vu])

                # Reinicia próximo segmento
                ultimo_no_intersecao = nid
                segmento_coords = [nodes_coords[nid]]

    total_arestas = sum(len(e) for e in grafo_edges.values())
    print(f"✅ Grafo viário gerado: {len(grafo_nodes):,} interseções, {total_arestas:,} arestas direcionadas.")
    print(f"✅ Malha vetorial do mapa: {len(malha_vias):,} trechos de vias.")

    grafo = {
        "nodes": grafo_nodes,
        "edges": grafo_edges
    }

    malha = {
        "vias": malha_vias
    }

    return grafo, malha


def preparar_regiao(regiao_id: str = "lago-sul"):
    cfg_path = CONFIG_PATH if os.path.exists(CONFIG_PATH) else CONFIG_EXAMPLE_PATH
    with open(cfg_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    reg = config.get("regioes", {}).get(regiao_id)
    if not reg:
        print(f"❌ Região '{regiao_id}' não encontrada em {os.path.basename(cfg_path)}")
        sys.exit(1)

    bbox = reg["bbox"]
    pasta_destino = os.path.join(BASE_DIR, "dados", "regioes", regiao_id)
    os.makedirs(pasta_destino, exist_ok=True)

    print(f"=== Preparando região: {reg['nome']} ({regiao_id}) ===")
    dados_osm = baixar_dados_osm(bbox["min_lat"], bbox["min_lon"], bbox["max_lat"], bbox["max_lon"])
    elementos = dados_osm.get("elements", [])

    if not elementos:
        print("❌ Nenhum elemento retornado pela Overpass API.")
        sys.exit(1)

    grafo, malha = processar_elementos_osm(elementos)

    # 1. Salva grafo.json.gz
    caminho_grafo = os.path.join(pasta_destino, "grafo.json.gz")
    with gzip.open(caminho_grafo, "wt", encoding="utf-8") as f_out:
        json.dump(grafo, f_out, separators=(',', ':'))
    tamanho_grafo_kb = os.path.getsize(caminho_grafo) / 1024
    print(f"💾 Grafo salvo: {caminho_grafo} ({tamanho_grafo_kb:.1f} KB)")

    # 2. Salva malha_viaria.json.gz (renderização vetorial no mapa offline)
    caminho_malha = os.path.join(pasta_destino, "malha_viaria.json.gz")
    with gzip.open(caminho_malha, "wt", encoding="utf-8") as f_out:
        json.dump(malha, f_out, separators=(',', ':'))
    tamanho_malha_kb = os.path.getsize(caminho_malha) / 1024
    print(f"💾 Malha viária do mapa salva: {caminho_malha} ({tamanho_malha_kb:.1f} KB)")

    print(f"\n🎉 Setup da região '{regiao_id}' concluído com sucesso!")


if __name__ == "__main__":
    regiao = sys.argv[1] if len(sys.argv) > 1 else "lago-sul"
    preparar_regiao(regiao)
