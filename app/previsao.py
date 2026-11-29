"""
Módulo previsao.py: estimativa de ritmo em tempo real (paradas/h, pacotes/h),
detecção automática de pausas longas (>20 min de inatividade), tempo médio de atendimento
(EWMA recente), aceleração na reta final e projeção precisa de término (ETA).
"""

from datetime import datetime, timedelta
from typing import List, Dict, Any, Tuple, Optional
from .relogio import agora

# Limiar a partir do qual um intervalo sem baixas é considerado pausa operacional (almoço, descanso, deslocamento longo fora de rota)
LIMIAR_PAUSA_AUTO_SEGUNDOS = 20 * 60.0  # 20 minutos


def parse_iso(dt_str: str) -> datetime:
    """Converte string ISO em objeto datetime."""
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(dt_str, fmt)
        except ValueError:
            pass
    return datetime.fromisoformat(dt_str)


def _contar_pacotes_baixados_parada(p: Dict[str, Any]) -> int:
    """Conta quantos pacotes já foram entregues ou tiveram ocorrência registrada na parada."""
    pcts = p.get("pacotes")
    if isinstance(pcts, list) and pcts and isinstance(pcts[0], dict):
        return sum(1 for pct in pcts if pct.get("status") in ("entregue", "insucesso"))
    if p.get("status") in ("concluida", "insucesso"):
        return p.get("total_pacotes", 1)
    return 0


def _contar_pacotes_pendentes_parada(p: Dict[str, Any]) -> int:
    """Conta quantos pacotes ainda estão pendentes na parada."""
    pcts = p.get("pacotes")
    if isinstance(pcts, list) and pcts and isinstance(pcts[0], dict):
        return sum(1 for pct in pcts if pct.get("status") == "pendente")
    if p.get("status") in ("pendente", "parcial"):
        return p.get("total_pacotes", 1)
    return 0


def calcular_pausa_automatica_segundos(
    concluidas_ordenadas: List[Dict[str, Any]],
    inicio_dt: datetime,
    agora_dt: datetime
) -> float:
    """
    Calcula o tempo total (em segundos) de janelas de inatividade/pausa (> 20 min sem entregas).
    Permite descontar automaticamente intervalos de almoço ou paradas longas na rua sem contaminar
    o ritmo ativo nem jogar o ETA para a madrugada.
    """
    if not concluidas_ordenadas:
        delta_ini = (agora_dt - inicio_dt).total_seconds()
        return max(0.0, delta_ini - 300.0) if delta_ini > LIMIAR_PAUSA_AUTO_SEGUNDOS else 0.0

    pausa_auto = 0.0
    # 1. Intervalo entre a largada no app e a 1ª entrega real na rua
    try:
        t_prim = parse_iso(concluidas_ordenadas[0]["concluida_em"])
        gap_largada = (t_prim - inicio_dt).total_seconds()
        if gap_largada > LIMIAR_PAUSA_AUTO_SEGUNDOS:
            pausa_auto += (gap_largada - 300.0)  # preserva 5 min de deslocamento inicial
    except Exception:
        pass

    # 2. Intervalos entre entregas consecutivas (ex: pausa de 4h à tarde)
    for i in range(1, len(concluidas_ordenadas)):
        try:
            t_ant = parse_iso(concluidas_ordenadas[i - 1]["concluida_em"])
            t_atual = parse_iso(concluidas_ordenadas[i]["concluida_em"])
            delta_s = (t_atual - t_ant).total_seconds()
            if delta_s > LIMIAR_PAUSA_AUTO_SEGUNDOS:
                pausa_auto += (delta_s - 240.0)  # preserva 4 min médios da entrega de retomada
        except Exception:
            continue

    # 3. Se o entregador está em pausa neste exato momento (última entrega há > 20 min)
    try:
        t_ult = parse_iso(concluidas_ordenadas[-1]["concluida_em"])
        gap_atual = (agora_dt - t_ult).total_seconds()
        if gap_atual > LIMIAR_PAUSA_AUTO_SEGUNDOS:
            pausa_auto += (gap_atual - 240.0)
    except Exception:
        pass

    return max(0.0, pausa_auto)


def calcular_ritmo_e_eta(
    paradas: List[Dict[str, Any]],
    inicio_em_str: str,
    tempo_pausa_segundos: float = 0.0,
    config: Dict[str, Any] = None,
    cronometro_ativo: Optional[bool] = None,
    cronometro_inicio_em: Optional[str] = None,
    cronometro_ultimo_play_em: Optional[str] = None,
    tempo_ativo_acumulado_s: float = 0.0,
    pausado_em: Optional[str] = None
) -> Dict[str, Any]:
    """
    Calcula as métricas de ritmo ativo, tempo restante e horário estimado de conclusão (ETA).
    Considera paradas 'pendente' e 'parcial' como ativas, respeita o controle manual de Play/Pause
    (ignorando ocorrências registradas antes de iniciar as entregas), desconta pausas automaticamente
    e combina ritmo recente com o perfil da reta final.
    """
    config = config or {}
    cfg_tempos = config.get("tempos_padrao", {})
    t_padrao_comercio = cfg_tempos.get("atendimento_comercio_min", 4.0)
    t_padrao_casa = cfg_tempos.get("atendimento_casa_min", 2.0)
    t_pacote_extra = cfg_tempos.get("pacote_adicional_min", 0.5)

    concluidas = [p for p in paradas if p.get("status") in ("concluida", "insucesso")]
    pendentes = [p for p in paradas if p.get("status") in ("pendente", "parcial")]

    total_paradas = len(paradas)
    total_pacotes = sum(p.get("total_pacotes", len(p.get("pacotes", [1]))) for p in paradas)
    pacotes_entregues = sum(_contar_pacotes_baixados_parada(p) for p in paradas)

    agora_dt = agora()
    usando_cronometro = cronometro_ativo is not None

    if not pendentes:
        ativo_total_s = float(tempo_ativo_acumulado_s or 0.0)
        pausa_total_fim_s = float(tempo_pausa_segundos or 0.0)
        if usando_cronometro and cronometro_inicio_em:
            if cronometro_ativo and cronometro_ultimo_play_em:
                try:
                    ativo_total_s += max(0.0, (agora_dt - parse_iso(cronometro_ultimo_play_em)).total_seconds())
                except Exception:
                    pass
            elif not cronometro_ativo and pausado_em:
                try:
                    pausa_total_fim_s += max(0.0, (agora_dt - parse_iso(pausado_em)).total_seconds())
                except Exception:
                    pass
        elif not usando_cronometro and inicio_em_str:
            try:
                ativo_total_s = max(0.0, (agora_dt - parse_iso(inicio_em_str)).total_seconds() - pausa_total_fim_s)
            except Exception:
                pass
        return {
            "status": "concluido",
            "cronometro_ativo": bool(cronometro_ativo) if usando_cronometro else False,
            "cronometro_iniciado": bool(cronometro_inicio_em) if usando_cronometro else True,
            "paradas_concluidas": len(concluidas),
            "total_paradas": total_paradas,
            "pacotes_entregues": pacotes_entregues,
            "total_pacotes": total_pacotes,
            "ritmo_paradas_hora": 0.0,
            "ritmo_pacotes_hora": 0.0,
            "minutos_restantes": 0,
            "eta_horario": "Finalizado",
            "tendencia": "no_ritmo",
            "tempo_decorrido_min": int(ativo_total_s // 60),
            "tempo_pausa_min": int(pausa_total_fim_s // 60),
        }

    # Se o cronômetro explícito ainda não foi iniciado (motorista ainda em casa/triagem)
    if usando_cronometro and not cronometro_inicio_em:
        return {
            "status": "em_andamento",
            "disponivel": False,
            "cronometro_ativo": False,
            "cronometro_iniciado": False,
            "mensagem": "Aguardando ▶ Iniciar",
            "paradas_concluidas": len(concluidas),
            "total_paradas": total_paradas,
            "pacotes_entregues": pacotes_entregues,
            "total_pacotes": total_pacotes,
            "ritmo_paradas_hora": 0.0,
            "ritmo_pacotes_hora": 0.0,
            "tempo_medio_atendimento_min": 0.0,
            "minutos_restantes": None,
            "eta_horario": None,
            "tendencia": "pausado",
            "tempo_decorrido_min": 0,
            "tempo_pausa_min": 0,
            "horarios_previstos": {},
        }

    if usando_cronometro and cronometro_inicio_em:
        try:
            inicio_dt = parse_iso(cronometro_inicio_em)
        except Exception:
            inicio_dt = agora_dt

        concluidas_ativas = []
        for p in concluidas:
            if not p.get("concluida_em"):
                continue
            try:
                if parse_iso(p["concluida_em"]) >= inicio_dt:
                    concluidas_ativas.append(p)
            except Exception:
                continue

        concluidas_com_data = sorted(concluidas_ativas, key=lambda x: parse_iso(x["concluida_em"]))
        qtd_concluidas_ritmo = len(concluidas_ativas)
        pcts_entregues_ritmo = sum(_contar_pacotes_baixados_parada(p) for p in concluidas_ativas)

        segundos_ativos_crono = float(tempo_ativo_acumulado_s or 0.0)
        if cronometro_ativo and cronometro_ultimo_play_em:
            try:
                segundos_ativos_crono += max(0.0, (agora_dt - parse_iso(cronometro_ultimo_play_em)).total_seconds())
            except Exception:
                pass

        pausa_manual_s = float(tempo_pausa_segundos or 0.0)
        if not cronometro_ativo and pausado_em:
            try:
                pausa_manual_s += max(0.0, (agora_dt - parse_iso(pausado_em)).total_seconds())
            except Exception:
                pass

        pausa_auto_s = calcular_pausa_automatica_segundos(concluidas_com_data, inicio_dt, agora_dt)
        pausa_total_s = max(pausa_manual_s, pausa_auto_s)

        segundos_desde_play = max(1.0, (agora_dt - inicio_dt).total_seconds())
        segundos_sem_auto = max(60.0, segundos_desde_play - pausa_auto_s)
        segundos_efetivos = max(60.0, min(max(60.0, segundos_ativos_crono), segundos_sem_auto))
        horas_efetivas = segundos_efetivos / 3600.0
    else:
        try:
            inicio_dt = parse_iso(inicio_em_str)
        except Exception:
            inicio_dt = agora_dt

        concluidas_com_data = [p for p in concluidas if p.get("concluida_em")]
        concluidas_com_data.sort(key=lambda x: parse_iso(x["concluida_em"]))
        qtd_concluidas_ritmo = len(concluidas)
        pcts_entregues_ritmo = pacotes_entregues

        pausa_auto_s = calcular_pausa_automatica_segundos(concluidas_com_data, inicio_dt, agora_dt)
        pausa_total_s = max(tempo_pausa_segundos, pausa_auto_s)

        segundos_totais = max(1.0, (agora_dt - inicio_dt).total_seconds())
        segundos_efetivos = max(60.0, segundos_totais - pausa_total_s)
        horas_efetivas = segundos_efetivos / 3600.0

    # Exige no mínimo 4 entregas concluídas para ter amostra real de ritmo de campo
    if qtd_concluidas_ritmo < 4:
        return {
            "status": "em_andamento",
            "disponivel": False,
            "cronometro_ativo": bool(cronometro_ativo) if usando_cronometro else True,
            "cronometro_iniciado": True,
            "mensagem": f"Calculando ritmo ({qtd_concluidas_ritmo}/4)",
            "paradas_concluidas": len(concluidas),
            "total_paradas": total_paradas,
            "pacotes_entregues": pacotes_entregues,
            "total_pacotes": total_pacotes,
            "ritmo_paradas_hora": 0.0,
            "ritmo_pacotes_hora": 0.0,
            "tempo_medio_atendimento_min": 0.0,
            "minutos_restantes": None,
            "eta_horario": None,
            "tendencia": "calculando" if (not usando_cronometro or cronometro_ativo) else "pausado",
            "tempo_decorrido_min": int(segundos_efetivos // 60),
            "tempo_pausa_min": int(pausa_total_s // 60),
            "horarios_previstos": {},
        }

    # Ritmo ativo global (descontando pausas)
    ritmo_paradas_global_h = qtd_concluidas_ritmo / horas_efetivas
    ritmo_pacotes_global_h = pcts_entregues_ritmo / horas_efetivas

    # Analisa intervalos ativos individuais (< 20 min) para ritmo recente e EWMA
    deltas_ativos_s = []
    pcts_por_delta = []
    for i in range(1, len(concluidas_com_data)):
        t_ant = parse_iso(concluidas_com_data[i - 1]["concluida_em"])
        t_atual = parse_iso(concluidas_com_data[i]["concluida_em"])
        delta_s = (t_atual - t_ant).total_seconds()
        if 10.0 <= delta_s <= LIMIAR_PAUSA_AUTO_SEGUNDOS:
            deltas_ativos_s.append(delta_s)
            pcts_por_delta.append(max(1, _contar_pacotes_baixados_parada(concluidas_com_data[i])))

    if deltas_ativos_s:
        janela_s = deltas_ativos_s[-10:]
        janela_pcts = pcts_por_delta[-10:]
        # Filtra pico isolado (ex: 10–18 min abastecendo ou aguardando portaria, abaixo do limiar de 20 min)
        if len(janela_s) >= 4:
            ordenados = sorted(janela_s)
            mediana_s = ordenados[len(ordenados) // 2]
            pares_filtrados = [
                (ds, np) for ds, np in zip(janela_s, janela_pcts)
                if not (ds > 600.0 and ds > 2.2 * mediana_s)
            ]
            if pares_filtrados:
                janela_s = [p[0] for p in pares_filtrados]
                janela_pcts = [p[1] for p in pares_filtrados]

        soma_s = sum(janela_s)
        ritmo_paradas_recente_h = (len(janela_s) / soma_s) * 3600.0
        ritmo_pacotes_recente_h = (sum(janela_pcts) / soma_s) * 3600.0
        # Combina ritmo recente (60%) com média ativa do dia (40%) para estabilidade + responsividade
        ritmo_paradas_h = 0.6 * ritmo_paradas_recente_h + 0.4 * ritmo_paradas_global_h
        ritmo_pacotes_h = 0.6 * ritmo_pacotes_recente_h + 0.4 * ritmo_pacotes_global_h

        amostra_min = [d / 60.0 for d in janela_s[-8:]]
        tempo_ciclo_medio_min = sum(amostra_min) / len(amostra_min)
        # O delta entre duas paradas concluídas já inclui deslocamento + atendimento;
        # extrai o tempo líquido estimado de atendimento descontando ~1.5 min médio de rua
        tempo_medio_atendimento_min = max(1.2, min(3.8, tempo_ciclo_medio_min - 1.5))
    else:
        ritmo_paradas_h = ritmo_paradas_global_h
        ritmo_pacotes_h = ritmo_pacotes_global_h
        tempo_medio_atendimento_min = t_padrao_casa

    # Reta final: quando faltam <= 15 paradas (ou <= 20 pacotes), entregas agrupadas na última quadra
    # costumam fluir ~15% mais rápido (conforme observado em campo: ~18 pct/h na reta final)
    fator_reta_final = 0.85 if len(pendentes) <= 15 else 1.0

    # Cálculo da previsão acumulada para as paradas pendentes/parciais
    minutos_acumulados = 0.0
    horarios_previstos = {}
    tempo_atual_proj = agora_dt

    for p in pendentes:
        desloc_s = p.get("duracao_segundos", 90.0)
        # Limita deslocamento unitário irreal em caso de transição longa já vencida
        desloc_min = min(10.0, max(0.3, desloc_s / 60.0))

        n_pacotes_rest = max(1, _contar_pacotes_pendentes_parada(p))
        if p.get("is_comercio"):
            atend_min = t_padrao_comercio + (max(0, n_pacotes_rest - 1) * t_pacote_extra)
        else:
            atend_min = tempo_medio_atendimento_min + (max(0, n_pacotes_rest - 1) * t_pacote_extra)

        tempo_trecho_min = (desloc_min + atend_min) * fator_reta_final
        minutos_acumulados += tempo_trecho_min

        tempo_atual_proj += timedelta(minutes=tempo_trecho_min)
        horarios_previstos[p["id"]] = tempo_atual_proj.strftime("%H:%M")

    minutos_restantes = int(round(minutos_acumulados))
    eta_dt = agora_dt + timedelta(minutes=minutos_acumulados)
    eta_horario = eta_dt.strftime("%H:%M")

    # Classificação realista de tendência (em campo no Lago Sul: ~10–14 paradas/h ou ~13–18 pacotes/h é o ritmo normal)
    if ritmo_pacotes_h >= 16.0 or ritmo_paradas_h >= 13.5:
        tendencia = "adiantada"
    elif ritmo_pacotes_h < 9.5 and ritmo_paradas_h < 7.5:
        tendencia = "atrasada"
    else:
        tendencia = "no_ritmo"

    return {
        "status": "em_andamento",
        "disponivel": True,
        "cronometro_ativo": bool(cronometro_ativo) if usando_cronometro else True,
        "cronometro_iniciado": True,
        "mensagem": None,
        "paradas_concluidas": len(concluidas),
        "total_paradas": total_paradas,
        "pacotes_entregues": pacotes_entregues,
        "total_pacotes": total_pacotes,
        "ritmo_paradas_hora": round(ritmo_paradas_h, 1),
        "ritmo_pacotes_hora": round(ritmo_pacotes_h, 1),
        "tempo_medio_atendimento_min": round(tempo_medio_atendimento_min, 1),
        "minutos_restantes": minutos_restantes,
        "eta_horario": eta_horario,
        "tendencia": tendencia,
        "tempo_decorrido_min": int(segundos_efetivos // 60),
        "tempo_pausa_min": int(pausa_total_s // 60),
        "horarios_previstos": horarios_previstos,
    }
