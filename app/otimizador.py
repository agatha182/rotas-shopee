"""
Módulo otimizador.py: algoritmo de resolução do TSP com Circuito Fechado (retorno à base),
Integridade Estrita de Quadra (eliminação de ziguezagues e retornos) e suporte a priorização
de comércios.
"""

import itertools
from typing import List, Dict, Any, Tuple, Optional
from .distancias import haversine_metros


def calcular_custo_trecho(
    origem_id: int,
    destino_id: int,
    matriz: Dict[Tuple[int, int], Tuple[float, float]],
    fallback_origem_coords: Optional[Tuple[float, float]] = None,
    destino_coords: Optional[Tuple[float, float]] = None,
    quadra_origem: Optional[str] = None,
    quadra_destino: Optional[str] = None
) -> Tuple[float, float]:
    """Retorna (distancia_m, tempo_s) entre dois pontos usando a malha viária ou fallback."""
    if (origem_id, destino_id) in matriz:
        d, t = matriz[(origem_id, destino_id)]
        q1 = (quadra_origem or "").strip()
        q2 = (quadra_destino or "").strip()
        if q1 and q1 == q2 and origem_id != destino_id and origem_id >= 0 and destino_id >= 0:
            if fallback_origem_coords and destino_coords:
                d_hav = haversine_metros(
                    fallback_origem_coords[0], fallback_origem_coords[1],
                    destino_coords[0], destino_coords[1]
                )
                if d_hav <= 35.0 and d > 250.0:
                    d_eff = d_hav * 1.4
                    t_eff = d_eff / (30.0 * 1000.0 / 3600.0)
                    return d_eff, t_eff
        return d, t

    # Fallback se não constar na matriz (ex: coordenadas fora da malha)
    if fallback_origem_coords and destino_coords:
        d = haversine_metros(fallback_origem_coords[0], fallback_origem_coords[1], destino_coords[0], destino_coords[1]) * 1.4
        t = d / (30.0 * 1000.0 / 3600.0)
        return d, t

    return 1000.0, 120.0


def calcular_custo_total_rota(
    sequencia: List[Dict[str, Any]],
    origem_coords: Tuple[float, float],
    matriz: Dict[Tuple[int, int], Tuple[float, float]],
    retorno_coords: Optional[Tuple[float, float]] = None,
    origem_id: int = -1,
    retorno_id: int = -1
) -> Tuple[float, float]:
    """
    Calcula a distância total (metros) e tempo total (segundos) de uma sequência.
    Se retorno_coords for fornecido, inclui a perna final de volta à base (circuito fechado).
    """
    if not sequencia:
        return 0.0, 0.0

    dist_total = 0.0
    tempo_total = 0.0

    # Da origem até a primeira parada
    d, t = calcular_custo_trecho(origem_id, sequencia[0]["id"], matriz, origem_coords, (sequencia[0]["lat"], sequencia[0]["lon"]))
    dist_total += d
    tempo_total += t

    # Entre paradas sucessivas
    for i in range(len(sequencia) - 1):
        p1 = sequencia[i]
        p2 = sequencia[i + 1]
        d, t = calcular_custo_trecho(
            p1["id"], p2["id"], matriz,
            (p1["lat"], p1["lon"]), (p2["lat"], p2["lon"]),
            p1.get("quadra"), p2.get("quadra")
        )
        dist_total += d
        tempo_total += t

    # Retorno à base (se circuito fechado)
    if retorno_coords:
        p_fim = sequencia[-1]
        d_ret, t_ret = calcular_custo_trecho(p_fim["id"], retorno_id, matriz, (p_fim["lat"], p_fim["lon"]), retorno_coords)
        dist_total += d_ret
        tempo_total += t_ret

    return dist_total, tempo_total


def contar_transicoes_quadra(seq: List[Dict[str, Any]]) -> int:
    """Conta quantas vezes a rota troca de quadra. Quanto menor, mais coesa a rota."""
    if len(seq) <= 1:
        return 0
    return sum(1 for k in range(len(seq) - 1) if seq[k].get("quadra") != seq[k + 1].get("quadra"))


def nearest_neighbor(
    paradas: List[Dict[str, Any]],
    ponto_inicial_coords: Tuple[float, float],
    ponto_inicial_id: int,
    matriz: Dict[Tuple[int, int], Tuple[float, float]],
    priorizar_mesma_quadra: bool = False
) -> List[Dict[str, Any]]:
    """
    Constrói caminho inicial via vizinho mais próximo a partir do ponto inicial.
    Se priorizar_mesma_quadra for True, esgota paradas da mesma quadra antes de migrar.
    """
    if not paradas:
        return []

    nao_visitadas = list(paradas)
    caminho = []

    pos_atual_coords = ponto_inicial_coords
    id_atual = ponto_inicial_id
    quadra_atual = None

    while nao_visitadas:
        melhor_idx = -1
        menor_custo = float("inf")

        for idx, cand in enumerate(nao_visitadas):
            d, t = calcular_custo_trecho(
                id_atual, cand["id"], matriz,
                pos_atual_coords, (cand["lat"], cand["lon"]),
                quadra_atual, cand.get("quadra")
            )

            custo = d
            # Forte incentivo para esgotar todos os pacotes da mesma quadra antes de sair dela
            if priorizar_mesma_quadra and quadra_atual and cand.get("quadra") == quadra_atual:
                custo *= 0.15

            if custo < menor_custo:
                menor_custo = custo
                melhor_idx = idx

        escolhida = nao_visitadas.pop(melhor_idx)
        caminho.append(escolhida)
        pos_atual_coords = (escolhida["lat"], escolhida["lon"])
        id_atual = escolhida["id"]
        quadra_atual = escolhida.get("quadra")

    return caminho


def otimizar_2opt(
    sequencia: List[Dict[str, Any]],
    origem_coords: Tuple[float, float],
    matriz: Dict[Tuple[int, int], Tuple[float, float]],
    retorno_coords: Optional[Tuple[float, float]] = None,
    origem_id: int = -1,
    retorno_id: int = -1,
    max_iter: int = 50,
    preservar_quadras: bool = False
) -> List[Dict[str, Any]]:
    """
    Refinamento local 2-Opt O(N^2) por iteração (com suporte a matriz assimétrica,
    circuito fechado e preservação de blocos de quadra para evitar ziguezagues).
    """
    n = len(sequencia)
    if n < 4:
        return sequencia

    melhor_seq = list(sequencia)

    def _custo(
        id1: int, c1: Tuple[float, float],
        id2: int, c2: Tuple[float, float],
        q1: Optional[str] = None, q2: Optional[str] = None
    ) -> float:
        return calcular_custo_trecho(id1, id2, matriz, c1, c2, q1, q2)[0]

    def _construir_prefixos(seq: List[Dict[str, Any]]):
        coords = [(p["lat"], p["lon"]) for p in seq]
        ids = [p["id"] for p in seq]
        quadras = [p.get("quadra") for p in seq]
        travada_pref = [0] * (n + 1)
        fwd = [0.0] * n
        rev = [0.0] * n
        fwd[0] = _custo(origem_id, origem_coords, ids[0], coords[0])
        travada_pref[1] = 1 if seq[0].get("travada") else 0
        for k in range(1, n):
            fwd[k] = fwd[k - 1] + _custo(ids[k - 1], coords[k - 1], ids[k], coords[k], quadras[k - 1], quadras[k])
            rev[k] = rev[k - 1] + _custo(ids[k], coords[k], ids[k - 1], coords[k - 1], quadras[k], quadras[k - 1])
            travada_pref[k + 1] = travada_pref[k] + (1 if seq[k].get("travada") else 0)
        ret_tail = _custo(ids[-1], coords[-1], retorno_id, retorno_coords) if retorno_coords else 0.0
        return coords, ids, quadras, travada_pref, fwd, rev, fwd[-1] + ret_tail

    coords, ids, quadras, travada_pref, fwd, rev, melhor_dist = _construir_prefixos(melhor_seq)

    iteracao = 0
    melhorou = True

    while melhorou and iteracao < max_iter:
        melhorou = False
        iteracao += 1

        for i in range(n - 1):
            if melhor_seq[i].get("travada"):
                continue

            for j in range(i + 2, n):
                if melhor_seq[j].get("travada") or (travada_pref[j + 1] - travada_pref[i + 1]) > 0:
                    continue

                if preservar_quadras:
                    old_cuts = 1 if quadras[i] != quadras[i + 1] else 0
                    new_cuts = 1 if quadras[i] != quadras[j] else 0
                    if j + 1 < n:
                        if quadras[j] != quadras[j + 1]:
                            old_cuts += 1
                        if quadras[i + 1] != quadras[j + 1]:
                            new_cuts += 1
                    if new_cuts > old_cuts:
                        continue

                nova_dist = (
                    fwd[i]
                    + _custo(ids[i], coords[i], ids[j], coords[j], quadras[i], quadras[j])
                    + (rev[j] - rev[i + 1])
                )
                if j + 1 < n:
                    nova_dist += _custo(ids[i + 1], coords[i + 1], ids[j + 1], coords[j + 1], quadras[i + 1], quadras[j + 1]) + (melhor_dist - fwd[j + 1])
                elif retorno_coords:
                    nova_dist += _custo(ids[i + 1], coords[i + 1], retorno_id, retorno_coords)

                if nova_dist < melhor_dist - 5.0:  # margem mínima de 5 metros
                    melhor_seq = melhor_seq[:i + 1] + melhor_seq[i + 1:j + 1][::-1] + melhor_seq[j + 1:]
                    coords, ids, quadras, travada_pref, fwd, rev, melhor_dist = _construir_prefixos(melhor_seq)
                    melhorou = True
                    break
            if melhorou:
                break

    return melhor_seq


def otimizar_por_quadras(
    paradas: List[Dict[str, Any]],
    origem_coords: Tuple[float, float],
    origem_id: int,
    retorno_coords: Tuple[float, float],
    retorno_id: int,
    matriz: Dict[Tuple[int, int], Tuple[float, float]]
) -> List[Dict[str, Any]]:
    """
    Otimização Hierárquica em 2 Níveis para Circuito Fechado:
    Nível 1 (Macro): Encontra a melhor ordem das quadras partindo da origem e retornando à base.
    Nível 2 (Micro): Ordena as paradas dentro de cada quadra minimizando percurso e evitando retornos.
    """
    if len(paradas) == 2:
        p0, p1 = paradas[0], paradas[1]
        d01 = (
            calcular_custo_trecho(origem_id, p0["id"], matriz, origem_coords, (p0["lat"], p0["lon"]))[0]
            + calcular_custo_trecho(p0["id"], p1["id"], matriz, (p0["lat"], p0["lon"]), (p1["lat"], p1["lon"]), p0.get("quadra"), p1.get("quadra"))[0]
            + calcular_custo_trecho(p1["id"], retorno_id, matriz, (p1["lat"], p1["lon"]), retorno_coords)[0]
        )
        d10 = (
            calcular_custo_trecho(origem_id, p1["id"], matriz, origem_coords, (p1["lat"], p1["lon"]))[0]
            + calcular_custo_trecho(p1["id"], p0["id"], matriz, (p1["lat"], p0["lon"]), (p0["lat"], p0["lon"]), p1.get("quadra"), p0.get("quadra"))[0]
            + calcular_custo_trecho(p0["id"], retorno_id, matriz, (p0["lat"], p0["lon"]), retorno_coords)[0]
        )
        return [p0, p1] if d01 <= d10 else [p1, p0]
    if len(paradas) <= 1:
        return list(paradas)

    # Agrupa por quadra preservando paradas de cada uma
    grupos_quadras: Dict[str, List[Dict[str, Any]]] = {}
    for p in paradas:
        q = p.get("quadra") or "OUTROS"
        grupos_quadras.setdefault(q, []).append(p)

    quadra_names = list(grupos_quadras.keys())
    if len(quadra_names) <= 1:
        nn = nearest_neighbor(paradas, origem_coords, origem_id, matriz, priorizar_mesma_quadra=True)
        return otimizar_2opt(
            nn, origem_coords, matriz,
            retorno_coords=retorno_coords,
            origem_id=origem_id,
            retorno_id=retorno_id
        )

    # Centroides das quadras para heurística macro
    centroides = {}
    for q_name, plist in grupos_quadras.items():
        c_lat = sum(p["lat"] for p in plist) / len(plist)
        c_lon = sum(p["lon"] for p in plist) / len(plist)
        centroides[q_name] = (c_lat, c_lon)

    # Cacheia micro-sequências de cada quadra a partir do id de entrada (pos_i) para evitar recomputar O(k!) vezes
    cache_sub_quadra: Dict[Tuple[str, int], Tuple[float, List[Dict[str, Any]]]] = {}
    em_deslocamento_rua = haversine_metros(origem_coords[0], origem_coords[1], retorno_coords[0], retorno_coords[1]) > 50.0

    # Avaliador de sequência de quadras
    def avaliar_ordem_quadras(ordem_q: List[str]) -> Tuple[float, List[Dict[str, Any]]]:
        seq_montada = []
        pos_c = origem_coords
        pos_i = origem_id
        dist_acumulada = 0.0
        dist_primeira_perna = 0.0

        for idx_q, q_name in enumerate(ordem_q):
            chave = (q_name, pos_i)
            if chave in cache_sub_quadra:
                d_sub, escolhidas = cache_sub_quadra[chave]
                if idx_q == 0 and escolhidas:
                    dist_primeira_perna = calcular_custo_trecho(origem_id, escolhidas[0]["id"], matriz, origem_coords, (escolhidas[0]["lat"], escolhidas[0]["lon"]))[0]
                dist_acumulada += d_sub
                seq_montada.extend(escolhidas)
                pos_c = (escolhidas[-1]["lat"], escolhidas[-1]["lon"])
                pos_i = escolhidas[-1]["id"]
            else:
                sub = list(grupos_quadras[q_name])
                if len(sub) == 1:
                    escolhidas = sub
                else:
                    sub_nn = nearest_neighbor(sub, pos_c, pos_i, matriz, priorizar_mesma_quadra=True)
                    escolhidas = otimizar_2opt(sub_nn, pos_c, matriz, origem_id=pos_i)

                d_sub = 0.0
                curr_c = pos_c
                curr_i = pos_i
                curr_q = None
                for p in escolhidas:
                    d, _ = calcular_custo_trecho(curr_i, p["id"], matriz, curr_c, (p["lat"], p["lon"]), curr_q, p.get("quadra"))
                    d_sub += d
                    curr_c = (p["lat"], p["lon"])
                    curr_i = p["id"]
                    curr_q = p.get("quadra")

                cache_sub_quadra[chave] = (d_sub, escolhidas)
                if idx_q == 0 and escolhidas:
                    dist_primeira_perna = calcular_custo_trecho(origem_id, escolhidas[0]["id"], matriz, origem_coords, (escolhidas[0]["lat"], escolhidas[0]["lon"]))[0]
                dist_acumulada += d_sub
                seq_montada.extend(escolhidas)
                pos_c = curr_c
                pos_i = curr_i

        # Custo do trecho final de retorno à base
        d_ret, _ = calcular_custo_trecho(pos_i, retorno_id, matriz, pos_c, retorno_coords)
        dist_acumulada += d_ret
        # Se estiver recalculando da rua (GPS != base), penaliza sair de perto do GPS atual
        if em_deslocamento_rua:
            dist_acumulada += 0.35 * dist_primeira_perna
        return dist_acumulada, seq_montada

    # Se forem até 7 quadras (7! = 5.040), testa todas as permutações em frações de segundo
    if len(quadra_names) <= 7:
        melhor_dist = float("inf")
        melhor_dist_primeira = float("inf")
        melhor_seq = []
        for perm in itertools.permutations(quadra_names):
            d_tot, seq = avaliar_ordem_quadras(list(perm))
            if not seq:
                continue
            d_prim = haversine_metros(origem_coords[0], origem_coords[1], seq[0]["lat"], seq[0]["lon"])
            if d_tot < melhor_dist - 2.0:
                melhor_dist = d_tot
                melhor_dist_primeira = d_prim
                melhor_seq = seq
            elif abs(d_tot - melhor_dist) <= 2.0 and d_prim < melhor_dist_primeira:
                melhor_dist = d_tot
                melhor_dist_primeira = d_prim
                melhor_seq = seq
        resultado = melhor_seq
    else:
        # Heurística Multi-Start (Ordem de partida + Ordem de retorno à base) + 2-Opt e Or-Opt nas quadras para m > 7
        def construir_nn_quadras(inicio_c: Tuple[float, float], inverter: bool = False) -> List[str]:
            nao_vis = list(quadra_names)
            ordem_c = []
            pos_m = inicio_c
            while nao_vis:
                best_i = 0
                best_d = float("inf")
                for idx_q, q_c in enumerate(nao_vis):
                    d_c = haversine_metros(pos_m[0], pos_m[1], centroides[q_c][0], centroides[q_c][1])
                    if d_c < best_d:
                        best_d = d_c
                        best_i = idx_q
                esc_q = nao_vis.pop(best_i)
                ordem_c.append(esc_q)
                pos_m = centroides[esc_q]
            return list(reversed(ordem_c)) if inverter else ordem_c

        sementes = [
            construir_nn_quadras(origem_coords, inverter=False),
            construir_nn_quadras(retorno_coords, inverter=True),
        ]
        ordem_q = sementes[0]
        melhor_d_tot, resultado = avaliar_ordem_quadras(ordem_q)
        for sem in sementes[1:]:
            d_sem, seq_sem = avaliar_ordem_quadras(sem)
            if d_sem < melhor_d_tot:
                ordem_q = sem
                melhor_d_tot = d_sem
                resultado = seq_sem

        melhorou_q = True
        it_q = 0
        while melhorou_q and it_q < 25:
            melhorou_q = False
            it_q += 1
            # 1. Movimento 2-Opt (inversão de subsequência de quadras)
            for i in range(-1, len(ordem_q) - 1):
                for j in range(i + 2, len(ordem_q)):
                    cand_ordem = ordem_q[:i + 1] + ordem_q[i + 1:j + 1][::-1] + ordem_q[j + 1:]
                    d_cand, seq_cand = avaliar_ordem_quadras(cand_ordem)
                    if d_cand < melhor_d_tot - 5.0:
                        ordem_q = cand_ordem
                        melhor_d_tot = d_cand
                        resultado = seq_cand
                        melhorou_q = True
                        break
                if melhorou_q:
                    break
            if melhorou_q:
                continue

            # 2. Movimento Or-Opt (realocação de 1 quadra para outra posição)
            for i in range(len(ordem_q)):
                q_mov = ordem_q[i]
                resto = ordem_q[:i] + ordem_q[i + 1:]
                for j in range(len(resto) + 1):
                    if j == i:
                        continue
                    cand_ordem = resto[:j] + [q_mov] + resto[j:]
                    d_cand, seq_cand = avaliar_ordem_quadras(cand_ordem)
                    if d_cand < melhor_d_tot - 5.0:
                        ordem_q = cand_ordem
                        melhor_d_tot = d_cand
                        resultado = seq_cand
                        melhorou_q = True
                        break
                if melhorou_q:
                    break

    # Refinamento final com 2-Opt global preservando a integridade das quadras
    return otimizar_2opt(
        resultado, origem_coords, matriz,
        retorno_coords=retorno_coords,
        origem_id=origem_id,
        retorno_id=retorno_id,
        preservar_quadras=True
    )


def otimizar_sequencia_completa(
    paradas: List[Dict[str, Any]],
    origem_coords: Optional[Tuple[float, float]],
    matriz: Dict[Tuple[int, int], Tuple[float, float]],
    apenas_pendentes: bool = True,
    priorizar_comercios: bool = True,
    retorno_coords: Optional[Tuple[float, float]] = None
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Executa a otimização da rota considerando circuito fechado (retorno à base).
    Se priorizar_comercios for True: Comércios primeiro, depois Casas em circuito fechado.
    Se priorizar_comercios for False: Circuito fechado unificado (com integridade de quadras).
    Garante que as entregas de cada quadra sejam concluídas sem idas e voltas.
    """
    if not paradas:
        return [], {"distancia_km": 0.0, "tempo_min": 0.0}

    # Se retorno_coords não for passado explicitamente, o circuito retorna ao ponto de partida ou à Base de Saída
    if retorno_coords is None:
        retorno_coords = origem_coords if origem_coords else (-15.836000, -47.870000)

    # Separação entre concluídas e pendentes
    concluidas = []
    pendentes = []

    for p in paradas:
        if apenas_pendentes and p.get("status") in ("concluida", "insucesso"):
            concluidas.append(p)
        else:
            pendentes.append(p)

    concluidas.sort(key=lambda x: x.get("ordem", 0))

    # Verifica se há ID -2 na matriz (posição GPS dinâmica separada da base -1)
    tem_id_gps_separado = any(k[0] == -2 for k in matriz)

    # Ponto de partida para as pendentes:
    # Se origem_coords foi fornecido (ex: posição GPS em tempo real), SEMPRE parte de origem_coords
    # para que o botão 'Recalcular do GPS' adapte imediatamente a próxima parada à localização atual do entregador!
    if origem_coords:
        ponto_partida_coords = origem_coords
        ponto_partida_id = -2 if tem_id_gps_separado else -1
    elif concluidas:
        ponto_partida_coords = (concluidas[-1]["lat"], concluidas[-1]["lon"])
        ponto_partida_id = concluidas[-1]["id"]
    else:
        ponto_partida_coords = retorno_coords
        ponto_partida_id = -1

    # Define retorno_id sem colisão com origem dinâmica (-1) caso não haja -2 separado
    if tem_id_gps_separado:
        retorno_id = -1
    elif origem_coords and haversine_metros(origem_coords[0], origem_coords[1], retorno_coords[0], retorno_coords[1]) > 20.0:
        # Se -1 na matriz representa o GPS de partida (diferente da base de retorno), não usa (p, -1) como retorno à base
        retorno_id = -999
    else:
        retorno_id = -1

    comercios = [p for p in pendentes if p.get("is_comercio")]
    casas = [p for p in pendentes if not p.get("is_comercio")]

    if not priorizar_comercios:
        # Modo Unificado em Circuito Fechado com Integridade de Quadra
        resultado_pendentes = otimizar_por_quadras(
            pendentes,
            ponto_partida_coords,
            ponto_partida_id,
            retorno_coords,
            retorno_id,
            matriz
        )
    else:
        # Modo 2 Clusters: Comércios primeiro, depois Casas em circuito fechado
        comercios_ordenados = []
        if comercios:
            # Otimiza comércios mais próximos da origem preservando quadras
            c_nn = nearest_neighbor(comercios, ponto_partida_coords, ponto_partida_id, matriz, priorizar_mesma_quadra=True)
            comercios_ordenados = otimizar_2opt(
                c_nn, ponto_partida_coords, matriz,
                retorno_coords=retorno_coords if not casas else None,
                origem_id=ponto_partida_id,
                retorno_id=retorno_id,
                preservar_quadras=True
            )

        if comercios_ordenados:
            inicio_casas_coords = (comercios_ordenados[-1]["lat"], comercios_ordenados[-1]["lon"])
            inicio_casas_id = comercios_ordenados[-1]["id"]
        else:
            inicio_casas_coords = ponto_partida_coords
            inicio_casas_id = ponto_partida_id

        # Casas organizadas por quadras retornando à base
        casas_ordenadas = []
        if casas:
            casas_ordenadas = otimizar_por_quadras(
                casas,
                inicio_casas_coords,
                inicio_casas_id,
                retorno_coords,
                retorno_id,
                matriz
            )

        resultado_pendentes = comercios_ordenados + casas_ordenadas

    resultado_final = concluidas + resultado_pendentes

    # Atualiza ordem sequencial (1, 2, 3...) e calcula distâncias/tempos perna a perna
    dist_total_m = 0.0
    tempo_total_s = 0.0

    pos_ant = ponto_partida_coords if not concluidas else retorno_coords
    id_ant = ponto_partida_id if not concluidas else -1
    quadra_ant = None

    for idx, p in enumerate(resultado_final, start=1):
        p["ordem"] = idx
        # Para a primeira parada pendente após concluídas em recálculo de GPS, mede a partir de ponto_partida_coords
        if concluidas and resultado_pendentes and p["id"] == resultado_pendentes[0]["id"]:
            pos_ant = ponto_partida_coords
            id_ant = ponto_partida_id
            quadra_ant = None
        d_perna, t_perna = calcular_custo_trecho(
            id_ant, p["id"], matriz, pos_ant, (p["lat"], p["lon"]),
            quadra_ant, p.get("quadra")
        )
        p["distancia_metros"] = round(d_perna, 1)
        p["duracao_segundos"] = round(t_perna, 1)

        dist_total_m += d_perna
        tempo_total_s += t_perna

        pos_ant = (p["lat"], p["lon"])
        id_ant = p["id"]
        quadra_ant = p.get("quadra")

    # Cálculo da rota no padrão sugerido pela Shopee para comparação
    shopee_seq = sorted(
        [p for p in paradas if p.get("seq_shopee") and p.get("seq_shopee") != "-"],
        key=lambda x: int(x.get("seq_shopee")) if str(x.get("seq_shopee", "")).isdigit() else 999
    )
    dist_shopee_m, tempo_shopee_s = calcular_custo_total_rota(shopee_seq, retorno_coords, matriz)

    metricas = {
        "distancia_km": round(dist_total_m / 1000.0, 2),
        "tempo_min": round(tempo_total_s / 60.0, 1),
        "distancia_shopee_km": round(dist_shopee_m / 1000.0, 2) if shopee_seq else None,
        "tempo_shopee_min": round(tempo_shopee_s / 60.0, 1) if shopee_seq else None,
        "economia_km": round((dist_shopee_m - dist_total_m) / 1000.0, 2) if shopee_seq else 0.0,
        "total_comercios": len(comercios),
        "total_casas": len(casas),
    }

    return resultado_final, metricas
