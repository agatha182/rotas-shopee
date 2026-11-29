"""
Módulo leitor.py: extração de dados do Excel (.xlsx), sanitização de coordenadas,
agrupamento de múltiplos pacotes em paradas únicas e detecção de anomalias/outliers.
"""

import re
import math
import unicodedata
from typing import Dict, Any, List, Tuple, Optional
import sqlite3

try:
    import openpyxl
except ImportError:
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "vendor"))
    import openpyxl

from .comercio import classificar_parada
from .relogio import agora_iso
from .validador import (
    validar_coerencia_endereco,
    refinar_coordenada_malha_local,
    normalizar_chave_endereco,
)


class PlanilhaValidationError(ValueError):
    """Erro de validação seguro para exibição ao cliente durante leitura de planilhas."""


def sanitizar_at_id(raw_at: Any) -> str:
    """Mantém apenas caracteres seguros [A-Za-z0-9_-]+ no identificador da rota."""
    texto = re.sub(r"[^A-Za-z0-9_-]", "", str(raw_at or "").strip())
    return texto or "ROTA_DESCONHECIDA"


def haversine_metros(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calcula a distância em metros entre dois pontos geográficos."""
    R = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = math.sin(delta_phi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def _normalizar_num_quadra(num_str: str) -> str:
    """Remove zeros à esquerda de números de quadra (ex: '09' -> '9', '09/11' -> '9/11')."""
    partes = [str(int(p)) if p.isdigit() else p for p in num_str.split("/")]
    return "/".join(partes)


def extrair_quadra(endereco: str) -> str:
    """
    Extrai a identificação da quadra no padrão de Brasília/Lago Sul (ex: 'QI 11', 'QL 24', 'SMDB 12').
    """
    if not endereco:
        return "Geral"
    sem_acento = unicodedata.normalize('NFKD', endereco).encode('ascii', 'ignore').decode('ascii').upper()

    # Trata conjuntos do SMDB explicitamente (ex: 'SMDB Conjunto 12', 'SMDB Cj 28-A')
    m_smdb = re.search(r"\bSMDB\s+(?:CONJUNTO|CJ|CONJ\.?)?\s*(\d+)\b", sem_acento)
    if m_smdb:
        return f"SMDB {int(m_smdb.group(1))}"

    # Busca padrões: SHIS QI 11, QI 9/11, QL 24, SMDB 12, etc.
    m = re.search(r"\b(QI|QL|SMDB|SHIS|SHDB)\s*(\d+(?:/\d+)?)\b", sem_acento)
    if m:
        tipo = m.group(1)
        if tipo in ("SHIS", "SHDB"):
            # Tenta pegar se há QI ou QL depois
            m2 = re.search(r"\b(?:SHIS|SHDB)\s+(QI|QL)\s*(\d+(?:/\d+)?)\b", sem_acento)
            if m2:
                return f"{m2.group(1)} {_normalizar_num_quadra(m2.group(2))}"
        return f"{tipo} {_normalizar_num_quadra(m.group(2))}"

    if "VILLAGES ALVORADA" in sem_acento or "VILAGES ALVORADA" in sem_acento:
        return "QL 32"

    if "AREA ESPECIAL" in sem_acento or "ÁREA ESPECIAL" in endereco.upper():
        m_ae = re.search(r"\bQI\s*(\d+)\b", sem_acento)
        if m_ae:
            return f"Área Especial QI {int(m_ae.group(1))}"
        return "Área Especial"

    return "Lago Sul"


def sanitizar_coordenada(valor: Any) -> Optional[float]:
    """Converte valores decimais (com ponto ou vírgula) para float finito válido."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        num = float(valor)
        return num if math.isfinite(num) else None
    texto = str(valor).strip().replace(",", ".")
    try:
        num = float(texto)
        return num if math.isfinite(num) else None
    except ValueError:
        return None


def _formatar_num_planilha(val: Any) -> str:
    """Formata valores numéricos/texto de Sequence e Stop evitando 'None' ou sufixo '.0'."""
    if val is None:
        return "-"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    texto = str(val).strip()
    return texto if texto else "-"


def ler_e_validar_planilha(caminho_xlsx: str, regiao_id: str = "lago-sul") -> Tuple[str, List[Dict[str, Any]]]:
    """
    Lê a planilha da Shopee, valida os cabeçalhos e retorna (at_id, lista_de_pacotes).
    Usa data_only=True (sem read_only=True, pois as planilhas da Shopee contêm tags de dimensão truncadas).
    """
    try:
        wb = openpyxl.load_workbook(caminho_xlsx, data_only=True)
    except Exception:
        raise PlanilhaValidationError("Arquivo .xlsx inválido ou corrompido.")

    pacotes = []
    at_id_encontrado = None
    try:
        ws = wb.active
        if ws is None:
            raise PlanilhaValidationError("A planilha está vazia.")
        rows = ws.iter_rows(values_only=True)

        cabecalho = next(rows, None)
        if not cabecalho:
            raise PlanilhaValidationError("A planilha está vazia.")

        # Mapeamento case-insensitive de colunas
        col_map = {}
        for idx, c in enumerate(cabecalho):
            if not c:
                continue
            nome = str(c).strip().lower()
            if "at id" in nome:
                col_map["at_id"] = idx
            elif "spx tn" in nome:
                col_map["spx_tn"] = idx
            elif "sequence" in nome:
                col_map["sequence"] = idx
            elif "stop" in nome:
                col_map["stop"] = idx
            elif "destination address" in nome or "address" in nome:
                col_map["endereco"] = idx
            elif "bairro" in nome:
                col_map["bairro"] = idx
            elif "city" in nome or "cidade" in nome:
                col_map["cidade"] = idx
            elif "zipcode" in nome or "cep" in nome:
                col_map["cep"] = idx
            elif "latitude" in nome or "lat" in nome:
                col_map["lat"] = idx
            elif "longitude" in nome or "lon" in nome:
                col_map["lon"] = idx

        obrigatorias = ["at_id", "spx_tn", "endereco", "lat", "lon"]
        faltantes = [c for c in obrigatorias if c not in col_map]
        if faltantes:
            raise PlanilhaValidationError(
                f"Colunas obrigatórias não encontradas na planilha: {', '.join(faltantes)}"
            )

        for num_linha, r in enumerate(rows, start=2):
            if not r or all(v is None for v in r):
                continue

            raw_at = r[col_map["at_id"]]
            raw_tn = r[col_map["spx_tn"]]
            raw_end = r[col_map["endereco"]]
            raw_lat = r[col_map["lat"]]
            raw_lon = r[col_map["lon"]]

            if not raw_tn or not raw_end:
                continue

            lat = sanitizar_coordenada(raw_lat)
            lon = sanitizar_coordenada(raw_lon)

            if (
                lat is None
                or lon is None
                or not math.isfinite(lat)
                or not math.isfinite(lon)
                or not (-90 <= lat <= 90)
                or not (-180 <= lon <= 180)
            ):
                continue

            at_id = sanitizar_at_id(raw_at)
            if at_id_encontrado is None and at_id != "ROTA_DESCONHECIDA":
                at_id_encontrado = at_id

            raw_seq_val = r[col_map["sequence"]] if "sequence" in col_map and col_map["sequence"] < len(r) else None
            seq_str = _formatar_num_planilha(raw_seq_val)
            raw_stop_val = r[col_map["stop"]] if "stop" in col_map and col_map["stop"] < len(r) else None
            stop_str = _formatar_num_planilha(raw_stop_val)
            bairro = str(r[col_map["bairro"]]).strip() if "bairro" in col_map and col_map["bairro"] < len(r) and r[col_map["bairro"]] else ""
            cidade = str(r[col_map["cidade"]]).strip() if "cidade" in col_map and col_map["cidade"] < len(r) and r[col_map["cidade"]] else "Brasília"
            cep = str(r[col_map["cep"]]).strip() if "cep" in col_map and col_map["cep"] < len(r) and r[col_map["cep"]] else ""

            pacotes.append({
                "at_id": at_id,
                "spx_tn": str(raw_tn).strip(),
                "endereco": str(raw_end).strip(),
                "bairro": bairro,
                "cidade": cidade,
                "cep": cep,
                "lat": lat,
                "lon": lon,
                "seq_shopee": seq_str,
                "stop_shopee": stop_str,
            })
            # Refina coordenada caso o pino da Shopee esteja em rua/conjunto errado na malha do Lago Sul
            n_lat, n_lon, nota_corr = refinar_coordenada_malha_local(pacotes[-1]["endereco"], lat, lon, regiao_id=regiao_id)
            if nota_corr:
                pacotes[-1]["lat"] = n_lat
                pacotes[-1]["lon"] = n_lon
                pacotes[-1]["nota_correcao_coord"] = nota_corr
    except PlanilhaValidationError:
        raise
    except Exception:
        raise PlanilhaValidationError("Arquivo .xlsx inválido ou corrompido.")
    finally:
        try:
            wb.close()
        except Exception:
            pass

    if not pacotes:
        raise PlanilhaValidationError("Nenhum pacote válido com coordenadas válidas foi encontrado na planilha.")

    return at_id_encontrado or pacotes[0]["at_id"], pacotes


def _normalizar_token_num(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    v = val.strip().upper()
    if v == "ZERO":
        return "0"
    v = re.sub(r"[\s-]+", "", v)
    if v.isdigit():
        return str(int(v))
    v = re.sub(r"^0+(\d)", r"\1", v)
    return v or None


def _extrair_assinatura_endereco(endereco: str) -> Dict[str, Optional[str]]:
    """
    Extrai assinatura estrutural do endereço:
    - quadra: ex. 'QI 15', 'QL 32', 'SMDB 12'
    - conjunto: ex. '1', '12B', '0'
    - bloco: ex. 'G', 'G1', 'J', 'E' (distinguindo 'Bloco G' de 'Bloco G 1')
    - casa_lote: número da casa/lote após Conjunto/Cj/Casa/Lote, ignorando sala/apto
    """
    quadra = extrair_quadra(endereco)
    if not endereco:
        return {"quadra": quadra, "conjunto": None, "bloco": None, "casa_lote": None}

    sem_acento = unicodedata.normalize("NFKD", endereco).encode("ascii", "ignore").decode("ascii").upper()

    conjunto = None
    m_cj = re.search(r"\b(?:CONJUNTO|CONJ\.?|CJ\.?)\s*[,:\-]?\s*(\d+(?:\s*-?\s*[A-Z])?|ZERO|[A-Z])\b", sem_acento)
    if m_cj:
        conjunto = _normalizar_token_num(m_cj.group(1))

    bloco = None
    m_bl = re.search(r"\b(?:BLOCO|BL\.?)\s*\.?\s*([A-Z](?:\s*-?\s*\d+)?|\d+(?:\s*-?\s*[A-Z])?)\b", sem_acento)
    if m_bl:
        bloco = _normalizar_token_num(m_bl.group(1))

    casa_lote = None
    m_casa = re.search(r"\b(?:CASA|CS)\s*[,:\-]?\s*(\d+(?:\s*-?\s*[A-Z])?|[A-Z]\d+|[A-Z])\b", sem_acento)
    if m_casa:
        casa_lote = _normalizar_token_num(m_casa.group(1))
    else:
        m_c = re.search(r",\s*C\s+(\d+(?:\s*-?\s*[A-Z])?)\b", sem_acento)
        if m_c:
            casa_lote = _normalizar_token_num(m_c.group(1))
        else:
            m_lote = re.search(r"\b(?:LOTE|LT\.?)\s*[,:\-]?\s*(\d+(?:\s*-?\s*[A-Z])?|[A-Z]\d+|[A-Z])\b", sem_acento)
            if m_lote:
                casa_lote = _normalizar_token_num(m_lote.group(1))
            else:
                m_cj_num = re.search(
                    r"\b(?:CONJUNTO|CONJ\.?|CJ\.?)\s*[,:\-]?\s*(?:\d+(?:\s*-?\s*[A-Z])?|ZERO|[A-Z])\s*[,:\-\s]+\s*(\d+(?:\s*-?\s*[A-Z])?)\b",
                    sem_acento,
                )
                if m_cj_num:
                    casa_lote = _normalizar_token_num(m_cj_num.group(1))
                elif bloco is None:
                    m_cond = re.search(r"\b(?:CONDOMINIO|COND\.?)\b[^,]*,\s*([A-Z0-9]+)\b", sem_acento)
                    if m_cond and m_cond.group(1) not in ("S", "SN"):
                        casa_lote = _normalizar_token_num(m_cond.group(1))

    return {
        "quadra": quadra,
        "conjunto": conjunto,
        "bloco": bloco,
        "casa_lote": casa_lote,
    }


def _assinaturas_conflitam(sig1: Dict[str, Optional[str]], sig2: Dict[str, Optional[str]]) -> bool:
    """
    Verifica se duas assinaturas de endereço conflitam em bloco, conjunto ou casa_lote.
    """
    for campo in ("bloco", "conjunto", "casa_lote"):
        if sig1.get(campo) != sig2.get(campo):
            return True
    return False


def _escolher_num_shopee(atual: Optional[str], novo: Optional[str]) -> str:
    """Mantém o identificador Shopee (seq/stop) consistente por parada, priorizando o menor número válido."""
    def _norm(v: Any) -> str:
        if v in (None, "", "None"):
            return "-"
        s = _formatar_num_planilha(v)
        if s.endswith(".0") and s[:-2].isdigit():
            return s[:-2]
        return s

    a = _norm(atual)
    n = _norm(novo)
    if a == "-":
        return n
    if n == "-":
        return a
    if a.isdigit() and n.isdigit():
        return n if int(n) < int(a) else a
    return a


def agrupar_pacotes_em_paradas(pacotes: List[Dict[str, Any]], config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Agrupa pacotes no mesmo endereço/coordenada em uma única parada geográfica.
    """
    dist_max = config.get("agrupamento", {}).get("distancia_max_metros", 15.0)
    paradas = []

    for pct in pacotes:
        lat, lon = pct["lat"], pct["lon"]
        assinatura_pct = _extrair_assinatura_endereco(pct["endereco"])
        quadra_pct = assinatura_pct["quadra"]

        # Tenta encontrar uma parada existente compatível
        parada_encontrada = None
        for p in paradas:
            if _assinaturas_conflitam(p["assinatura"], assinatura_pct):
                continue

            # Critério 1: mesma coordenada arredondada a 5 casas (~1m)
            if round(p["lat"], 5) == round(lat, 5) and round(p["lon"], 5) == round(lon, 5):
                parada_encontrada = p
                break
            # Critério 2: distância física <= dist_max E proximidade de endereço
            d = haversine_metros(p["lat"], p["lon"], lat, lon)
            if d <= dist_max:
                # Se compartilham a mesma quadra/conjunto básico
                if p["quadra"] == quadra_pct:
                    parada_encontrada = p
                    break

        if parada_encontrada:
            parada_encontrada["pacotes"].append(pct)
            # Preserva a ordem/parada da Shopee mais prioritária se existir
            parada_encontrada["seq_shopee"] = _escolher_num_shopee(
                parada_encontrada.get("seq_shopee"), pct.get("seq_shopee")
            )
            parada_encontrada["stop_shopee"] = _escolher_num_shopee(
                parada_encontrada.get("stop_shopee"), pct.get("stop_shopee")
            )
        else:
            nova_parada = {
                "id_temp": len(paradas) + 1,
                "lat": lat,
                "lon": lon,
                "endereco": pct["endereco"],
                "quadra": quadra_pct,
                "assinatura": assinatura_pct,
                "seq_shopee": _escolher_num_shopee("-", pct.get("seq_shopee")),
                "stop_shopee": _escolher_num_shopee("-", pct.get("stop_shopee")),
                "pacotes": [pct],
            }
            paradas.append(nova_parada)

    return paradas


def importar_planilha_para_db(
    caminho_xlsx: str,
    conn: sqlite3.Connection,
    config: Dict[str, Any],
    regiao_id: str = "lago-sul"
) -> Dict[str, Any]:
    """
    Processa e insere os dados da planilha no SQLite via UPSERT (não duplica pacotes).
    Garante a integridade do banco e associa pacotes a paradas.
    """
    at_id, lista_pacotes = ler_e_validar_planilha(caminho_xlsx, regiao_id=regiao_id)
    at_id = sanitizar_at_id(at_id)

    # Informações da região para detecção de fora da área
    regiao_cfg = config.get("regioes", {}).get(regiao_id, {})
    centro_lat = regiao_cfg.get("centro", {}).get("lat", -15.836)
    centro_lon = regiao_cfg.get("centro", {}).get("lon", -47.855)
    raio_max_km = regiao_cfg.get("distancia_max_centroide_km", 18.0)

    # Data da rota a partir do AT ID
    data_rota = agora_iso()[:10]
    if at_id.startswith("AT") and len(at_id) >= 10:
        d_str = at_id[2:10]
        if d_str.isdigit():
            data_rota = f"{d_str[:4]}-{d_str[4:6]}-{d_str[6:8]}"

    # Aplica coordenadas corrigidas manualmente pelo motorista em rotas anteriores
    try:
        rows_corr = conn.execute("SELECT chave_endereco, lat, lon FROM enderecos_corrigidos").fetchall()
        mapa_corr = {r["chave_endereco"]: (r["lat"], r["lon"]) for r in rows_corr}
    except Exception:
        mapa_corr = {}

    if mapa_corr:
        for pct in lista_pacotes:
            chave = normalizar_chave_endereco(pct["endereco"])
            if chave in mapa_corr:
                pct["lat"], pct["lon"] = mapa_corr[chave]
                pct["corrigido_pelo_motorista"] = True
                pct["nota_correcao_coord"] = "Coordenada corrigida salva pelo motorista"

    # Agrupa pacotes em paradas físicas
    paradas_agrupadas = agrupar_pacotes_em_paradas(lista_pacotes, config)

    agora = agora_iso()

    # Verifica se a rota já existia e estava finalizada ou cancelada
    rota_existente = conn.execute("SELECT fase FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
    foi_concluida_ou_cancelada = rota_existente and rota_existente["fase"] in ("FINALIZADA", "CANCELADA", "ENCERRAMENTO")

    # Cria ou atualiza a rota (sempre redefine a fase para PREPARACAO ao importar)
    conn.execute("""
        INSERT INTO rotas (
            at_id, data, fase, importado_em, base_lat, base_lon, regiao, versao, arquivo_origem,
            cronometro_ativo, cronometro_inicio_em, cronometro_ultimo_play_em,
            tempo_ativo_acumulado_s, pausado_em, tempo_pausa_segundos
        )
        VALUES (?, ?, 'PREPARACAO', ?, ?, ?, ?, 1, ?, 0, NULL, NULL, 0, NULL, 0)
        ON CONFLICT(at_id) DO UPDATE SET
            fase = 'PREPARACAO',
            finalizado_em = NULL,
            inicio_em = NULL,
            cronometro_ativo = 0,
            cronometro_inicio_em = NULL,
            cronometro_ultimo_play_em = NULL,
            tempo_ativo_acumulado_s = 0,
            pausado_em = NULL,
            tempo_pausa_segundos = 0,
            versao = rotas.versao + 1,
            importado_em = excluded.importado_em,
            arquivo_origem = excluded.arquivo_origem
    """, (
        at_id,
        data_rota,
        agora,
        (config.get("base_inicial") or {}).get("lat", -15.836000),
        (config.get("base_inicial") or {}).get("lon", -47.870000),
        regiao_id,
        caminho_xlsx
    ))

    # Remove paradas anteriores para recriar com a nova consolidação
    # Mantém status anterior de pacotes apenas se for atualização de rota em andamento (não finalizada/cancelada)
    status_anteriores = {}
    if not foi_concluida_ou_cancelada:
        rows_ant = conn.execute("SELECT spx_tn, status, motivo_insucesso FROM pacotes WHERE at_id = ?", (at_id,)).fetchall()
        for r in rows_ant:
            status_anteriores[r["spx_tn"]] = (r["status"], r["motivo_insucesso"])

    conn.execute("DELETE FROM paradas WHERE at_id = ?", (at_id,))
    conn.execute("DELETE FROM matriz_cache WHERE at_id = ?", (at_id,))

    total_paradas = 0
    total_pacotes = 0
    total_comércios = 0
    total_fora_da_area = 0
    total_suspeitos = 0

    for ordem_idx, p in enumerate(paradas_agrupadas, start=1):
        # Verifica se está fora da área
        dist_centro_km = haversine_metros(p["lat"], p["lon"], centro_lat, centro_lon) / 1000.0
        fora_da_area = 1 if dist_centro_km > raio_max_km else 0
        if fora_da_area:
            total_fora_da_area += 1

        # Classificação de comércio (com memória histórica)
        is_com = classificar_parada(p["endereco"], p["lat"], p["lon"], conn)
        if is_com:
            total_comércios += 1

        # Validação de coerência da parada (analisa todos os pacotes da parada)
        alertas_parada = []
        is_parada_suspeita = False

        for pct in p["pacotes"]:
            is_susp, motivos = validar_coerencia_endereco(
                pct["endereco"], pct["bairro"], pct["cep"], pct["lat"], pct["lon"], regiao_id,
                ignorar_sem_quadra_local=bool(pct.get("corrigido_pelo_motorista")),
            )
            pct["_suspeito"] = 1 if is_susp else 0
            pct["_alerta"] = " | ".join(motivos) if motivos else None
            if is_susp:
                is_parada_suspeita = True
                alertas_parada.extend(motivos)

        if is_parada_suspeita:
            total_suspeitos += 1

        alerta_parada_str = " | ".join(sorted(list(set(alertas_parada)))) if alertas_parada else None

        cursor = conn.execute("""
            INSERT INTO paradas (
                at_id, ordem, lat, lon, endereco, quadra,
                is_comercio, travada, status, seq_shopee, stop_shopee, fora_da_area,
                suspeito, alerta_inconsistencia
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'pendente', ?, ?, ?, ?, ?)
        """, (
            at_id,
            ordem_idx,
            p["lat"],
            p["lon"],
            p["endereco"],
            p["quadra"],
            1 if is_com else 0,
            p["seq_shopee"],
            p.get("stop_shopee", "-"),
            fora_da_area,
            1 if is_parada_suspeita else 0,
            alerta_parada_str
        ))
        parada_id = cursor.lastrowid
        total_paradas += 1

        # Insere/atualiza cada pacote vinculado
        for pct in p["pacotes"]:
            spx = pct["spx_tn"]
            st, mot = status_anteriores.get(spx, ("pendente", None))
            conn.execute("""
                INSERT INTO pacotes (
                    spx_tn, at_id, parada_id, endereco_original,
                    bairro, cidade, cep, stop_shopee, status, motivo_insucesso,
                    suspeito, alerta_inconsistencia, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(spx_tn) DO UPDATE SET
                    parada_id = excluded.parada_id,
                    endereco_original = excluded.endereco_original,
                    bairro = excluded.bairro,
                    cidade = excluded.cidade,
                    cep = excluded.cep,
                    stop_shopee = excluded.stop_shopee,
                    status = excluded.status,
                    motivo_insucesso = excluded.motivo_insucesso,
                    suspeito = excluded.suspeito,
                    alerta_inconsistencia = excluded.alerta_inconsistencia,
                    atualizado_em = excluded.atualizado_em
            """, (
                spx,
                at_id,
                parada_id,
                pct["endereco"],
                pct["bairro"],
                pct["cidade"],
                pct["cep"],
                pct.get("stop_shopee", "-"),
                st,
                mot,
                pct.get("_suspeito", 0),
                pct.get("_alerta"),
                agora
            ))
            total_pacotes += 1

    conn.commit()

    return {
        "at_id": at_id,
        "data_rota": data_rota,
        "total_paradas": total_paradas,
        "total_pacotes": total_pacotes,
        "total_comercios": total_comércios,
        "total_fora_da_area": total_fora_da_area,
        "total_suspeitos": total_suspeitos,
    }
