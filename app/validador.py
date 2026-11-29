"""
Módulo validador.py: detecção de incoerências entre endereço, CEP, bairro e coordenadas,
além de geocodificação / correção local offline na malha viária do Lago Sul quando a Shopee
envia coordenadas na rua errada (ex: QI na QL, ou Lote residencial do SMDB jogado no comércio).
"""

import os
import re
import json
import gzip
import math
import threading
import unicodedata
from typing import Dict, Any, List, Tuple, Optional


# Faixa de CEP válida para a Região Administrativa do Lago Sul (SHIS, SHDB, SMDB)
PREFIXO_CEP_LAGO_SUL = "716"

# Cidades / Regiões Administrativas que costumam entrar por engano na rota
BAIRROS_EXTERNOS_CONHECIDOS = [
    "planaltina", "jardim roriz", "setor residencial leste", "ceilandia",
    "taguatinga", "samambaia", "gama", "sobradinho", "vicente pires",
    "aguas claras", "recanto das emas", "riacho fundo", "santa maria",
    "brazlandia", "paranoa", "itapoa", "sao sebastiao"
]

TERMOS_ACESSO_RESTRITO_OU_ESPECIAL = [
    "area militar", "área militar", "base aerea", "base aérea",
    "aeroporto", "cindacta", "setor aeronautico", "hangar"
]

PADRAO_ENDERECO_LAGO_SUL = re.compile(
    r"\b(shis|shdb|smdb|qi|ql|lago sul|dom bosco|alvorada|villages|deck brasil|polo 3)\b",
    re.IGNORECASE
)

_MALHA_VIAS_CACHE: Dict[str, List[Dict[str, Any]]] = {}
_MALHA_VIAS_LOCK = threading.Lock()

# Bounding box do Condomínio Villages Alvorada / SHDB QL 32 no Lago Sul
_VILLAGES_BBOX = (-15.8065, -15.7975, -47.8165, -47.8015)


def normalizar_chave_endereco(endereco: str) -> str:
    """Normaliza um endereço para chave estável de memória de coordenadas."""
    if not endereco:
        return ""
    sem_acento = unicodedata.normalize("NFKD", str(endereco)).encode("ascii", "ignore").decode("ascii").lower()
    sem_acento = re.sub(r"\b(?:cj|conj)\b\.?", "conjunto", sem_acento)
    sem_acento = re.sub(r"\bcs\b\.?", "casa", sem_acento)
    sem_acento = re.sub(r"\blt\b\.?", "lote", sem_acento)
    sem_acento = re.sub(r"\bqd\b\.?", "quadra", sem_acento)
    sem_acento = re.sub(r"[^a-z0-9]+", " ", sem_acento)
    # Remove zeros à esquerda em tokens numéricos puros (ex: '01' -> '1', '09' -> '9')
    tokens = [str(int(t)) if t.isdigit() else t for t in sem_acento.split()]
    return " ".join(tokens)


def _carregar_vias_regiao(regiao_id: str = "lago-sul") -> List[Dict[str, Any]]:
    """Carrega e cacheia as vias com nome da malha viária offline da região."""
    with _MALHA_VIAS_LOCK:
        if regiao_id in _MALHA_VIAS_CACHE:
            return _MALHA_VIAS_CACHE[regiao_id]

    base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    caminho_gz = os.path.join(base_dir, "dados", "regioes", regiao_id, "malha_viaria.json.gz")
    vias = []
    if os.path.exists(caminho_gz):
        try:
            with gzip.open(caminho_gz, "rt", encoding="utf-8") as f:
                dados = json.load(f)
                vias = [v for v in dados.get("vias", []) if v.get("nome") and v.get("coords")]
        except Exception:
            vias = []

    with _MALHA_VIAS_LOCK:
        _MALHA_VIAS_CACHE.setdefault(regiao_id, vias)
        return _MALHA_VIAS_CACHE[regiao_id]


def _dist_ponto_segmento_m(lat: float, lon: float, lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distância planar aproximada em metros de um ponto (lat, lon) a um segmento."""
    cos_lat = math.cos(math.radians(lat))
    R = 6371000.0
    x = math.radians(lon - lon1) * R * cos_lat
    y = math.radians(lat - lat1) * R
    dx = math.radians(lon2 - lon1) * R * cos_lat
    dy = math.radians(lat2 - lat1) * R
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq == 0.0:
        return math.hypot(x, y)
    t = max(0.0, min(1.0, (x * dx + y * dy) / seg_len_sq))
    return math.hypot(x - t * dx, y - t * dy)


def _dist_ponto_polilinha_m(lat: float, lon: float, coords: List[List[float]]) -> float:
    """Menor distância em metros de (lat, lon) a uma polilinha."""
    if not coords:
        return float("inf")
    if len(coords) == 1:
        return _dist_ponto_segmento_m(lat, lon, coords[0][0], coords[0][1], coords[0][0], coords[0][1])
    return min(
        _dist_ponto_segmento_m(lat, lon, coords[i][0], coords[i][1], coords[i + 1][0], coords[i + 1][1])
        for i in range(len(coords) - 1)
    )


def _via_contem_conjunto(nome_via: str, q_tipo: str, q_num: str, cj_num: int) -> bool:
    """Verifica se o nome da via no OSM corresponde exatamente à quadra (QI/QL) e conjunto."""
    vn_low = nome_via.lower()
    if not re.search(rf"\b{q_tipo.lower()}\s*0*{re.escape(q_num)}\b", vn_low):
        return False
    for m in re.finditer(r"conjunto[s]?\s+0*(\d+)(?:\s*(?:a|e|/|-)\s*0*(\d+))?", vn_low):
        c1 = int(m.group(1))
        c2 = int(m.group(2)) if m.group(2) else c1
        if min(c1, c2) <= cj_num <= max(c1, c2):
            return True
    return False


def _via_na_bbox(via: Dict[str, Any], bbox: Tuple[float, float, float, float]) -> bool:
    min_lat, max_lat, min_lon, max_lon = bbox
    return any(min_lat <= pt[0] <= max_lat and min_lon <= pt[1] <= max_lon for pt in via.get("coords", []))


def _faixa_casas_via(nome_via: str) -> Optional[Tuple[int, int]]:
    """Extrai faixa numérica de casas em nomes como 'Conjunto 01 Casas 18 a 40' ou 'Conjunto 10 Casas 09 a 05'."""
    m = re.search(r"casas?\s+(.+)$", nome_via.lower())
    if not m:
        return None
    nums = [int(n) for n in re.findall(r"\d+", m.group(1))]
    if not nums:
        return None
    return min(nums), max(nums)


def _extrair_numero_casa_apos_conjunto(end_s: str, match_end: int) -> Optional[int]:
    """Extrai o número principal da casa/lote após o conjunto no endereço."""
    trecho = end_s[match_end:]
    m_casa = re.search(r"\b(?:casa|cs|apto|apartamento)\s*0*(\d+)\b", trecho, re.IGNORECASE)
    if m_casa:
        return int(m_casa.group(1))
    m_num = re.search(r"^\s*[,.\-]?\s*0*(\d+)\b", trecho)
    if m_num:
        return int(m_num.group(1))
    return None


def _remover_sufixo_referencia(end_s: str) -> str:
    """Remove observações de referência no fim do endereço para não confundir quadra/conjunto."""
    m = re.search(r"\b(?:perto|pr[oó]ximo|prox|ao\s+lado|em\s+frente|refer[eê]ncia|atrás|depois)\b", end_s, re.IGNORECASE)
    return end_s[:m.start()].strip() if m else end_s


def refinar_coordenada_malha_local(
    endereco: str,
    lat: float,
    lon: float,
    regiao_id: str = "lago-sul"
) -> Tuple[float, float, Optional[str]]:
    """
    Verifica se a coordenada da planilha para um endereço com conjunto/lote explícito
    (ex: 'SHIS QI 26 Conjunto 4', 'SHIS QI 23 Conjunto 8', 'SMDB Conjunto 12 Lote 12',
    'SHDB QL 32 Conjunto 1, 32') está deslocada para outra rua na malha offline.
    Se estiver na rua errada, corrige a coordenada para o centro da via correta na malha
    e retorna (nova_lat, nova_lon, nota_correcao).
    """
    if regiao_id != "lago-sul" or not endereco:
        return lat, lon, None

    vias = _carregar_vias_regiao(regiao_id)
    if not vias:
        return lat, lon, None

    end_s = _remover_sufixo_referencia(str(endereco).strip())

    # Caso 1: SMDB Conjunto X Lote Y (ex: 'SMDB Conjunto 12 Lote 12, Casa E')
    m_smdb = re.search(
        r"\bSMDB\s+(?:CONJUNTO|CJ|CONJ\.?)\s*(\d+[A-Z]?)\s*[,.\-]?\s*(?:LOTE|LT\.?)\s*(\d+)\b",
        end_s,
        re.IGNORECASE
    )
    if m_smdb:
        cj_str = m_smdb.group(1).upper()
        lt_str = str(int(m_smdb.group(2))) if m_smdb.group(2).isdigit() else m_smdb.group(2)
        padrao_smdb = re.compile(
            rf"\bsmdb\s+conjunto[s]?\s*{re.escape(cj_str.lower())}\s*,?\s*lote\s*0*{re.escape(lt_str.lower())}\b"
        )
        vias_alvo = [v for v in vias if padrao_smdb.search(v["nome"].lower())]
        if vias_alvo:
            dist_min = min(_dist_ponto_polilinha_m(lat, lon, v["coords"]) for v in vias_alvo)
            if dist_min > 115.0:
                pts = [pt for v in vias_alvo for pt in v["coords"]]
                c_lat = round(sum(pt[0] for pt in pts) / len(pts), 6)
                c_lon = round(sum(pt[1] for pt in pts) / len(pts), 6)
                return c_lat, c_lon, f"Coordenada ajustada p/ SMDB Cj {cj_str} Lt {lt_str} (estava a {int(dist_min)}m)"

    # Caso 2: SHIS/SHDB QI/QL X ... Conjunto Y
    # Permite vírgula ou nome do condomínio entre a quadra e o conjunto (ex: 'SHDB QL 32 Condomínio Villages Alvorada Conjunto 18')
    m_qiql = re.search(
        r"\b(QI|QL)\s*(\d+)(?:\s*,\s*|\s+(?:(?!(?:QI|QL|SMDB)\b)[^\n,]{1,40}\s+)?)(?:CONJUNTO|CJ|CONJ\.?)\s*(\d+)\b",
        end_s,
        re.IGNORECASE
    )
    if m_qiql:
        q_tipo = m_qiql.group(1).upper()
        q_num = str(int(m_qiql.group(2)))
        cj_num = int(m_qiql.group(3))
        vias_alvo = [v for v in vias if _via_contem_conjunto(v["nome"], q_tipo, q_num, cj_num)]
        if vias_alvo:
            dist_min = min(_dist_ponto_polilinha_m(lat, lon, v["coords"]) for v in vias_alvo)
            if dist_min > 115.0:
                pts = [pt for v in vias_alvo for pt in v["coords"]]
                c_lat = round(sum(pt[0] for pt in pts) / len(pts), 6)
                c_lon = round(sum(pt[1] for pt in pts) / len(pts), 6)
                return c_lat, c_lon, f"Coordenada ajustada p/ {q_tipo} {q_num} Conj. {cj_num} (estava a {int(dist_min)}m)"

        # Caso 2B: Condomínio Villages Alvorada (SHDB QL 32) — vias no OSM têm nome "Conjunto XX Casas Y a Z" sem prefixo "QL 32"
        if q_tipo == "QL" and q_num == "32":
            padrao_cj_villages = re.compile(rf"\bconjunto\s+0*{cj_num}\b", re.IGNORECASE)
            vias_villages = [
                v for v in vias
                if _via_na_bbox(v, _VILLAGES_BBOX) and padrao_cj_villages.search(v["nome"])
            ]
            if vias_villages:
                casa_num = _extrair_numero_casa_apos_conjunto(end_s, m_qiql.end())
                vias_compat = []
                tem_faixa_explicita = False
                for v in vias_villages:
                    faixa = _faixa_casas_via(v["nome"])
                    if faixa is None:
                        vias_compat.append(v)
                    elif casa_num is not None and (faixa[0] - 3) <= casa_num <= (faixa[1] + 3):
                        vias_compat.append(v)
                        tem_faixa_explicita = True

                vias_escolhidas = vias_compat if vias_compat else vias_villages
                if tem_faixa_explicita:
                    limiar_m = 115.0
                elif vias_compat:
                    limiar_m = 250.0
                else:
                    limiar_m = 350.0
                dist_min = min(_dist_ponto_polilinha_m(lat, lon, v["coords"]) for v in vias_escolhidas)
                if dist_min > limiar_m:
                    pts = [pt for v in vias_escolhidas for pt in v["coords"]]
                    c_lat = round(sum(pt[0] for pt in pts) / len(pts), 6)
                    c_lon = round(sum(pt[1] for pt in pts) / len(pts), 6)
                    return c_lat, c_lon, f"Coordenada ajustada p/ QL 32 Conj. {cj_num} (estava a {int(dist_min)}m)"

    return lat, lon, None


def validar_coerencia_endereco(
    endereco: str,
    bairro: str,
    cep: str,
    lat: float,
    lon: float,
    regiao_id: str = "lago-sul",
    ignorar_sem_quadra_local: bool = False
) -> Tuple[bool, List[str]]:
    """
    Avalia se os dados do pacote são coerentes com o Lago Sul.
    Retorna (is_suspeito, lista_de_motivos).
    """
    motivos = []
    end_s = str(endereco or "").strip()
    bairro_s = str(bairro or "").strip()
    cep_limpo = re.sub(r"\D", "", str(cep or ""))

    # 1. Checagem de CEP (Lago Sul sempre começa com 716)
    if regiao_id == "lago-sul" and cep_limpo:
        if not cep_limpo.startswith(PREFIXO_CEP_LAGO_SUL):
            cep_fmt = f"{cep_limpo[:5]}-{cep_limpo[5:]}" if len(cep_limpo) == 8 else cep_limpo
            motivos.append(f"CEP fora do Lago Sul ({cep_fmt})")

    # 2. Checagem de Bairro Externo
    texto_combinado = f"{bairro_s} {end_s}".lower()
    for be in BAIRROS_EXTERNOS_CONHECIDOS:
        if be in texto_combinado:
            motivos.append(f"Menciona {be.title()} no endereço/bairro")
            break

    # 3. Locais de Acesso Restrito / Base Aérea
    for ar in TERMOS_ACESSO_RESTRITO_OU_ESPECIAL:
        if ar in texto_combinado:
            motivos.append("Área Militar / Aeroporto (acesso restrito)")
            break

    # 4. Falta total de identificação de Lago Sul (QI/QL/SHIS/SMDB)
    # Apenas se não tiver sido pego pelos critérios acima (e não tiver sido corrigido manualmente antes)
    if regiao_id == "lago-sul" and not ignorar_sem_quadra_local and not PADRAO_ENDERECO_LAGO_SUL.search(end_s):
        if not motivos:
            motivos.append("Endereço sem indicação de QI/QL ou quadra do Lago Sul")

    is_suspeito = len(motivos) > 0
    return is_suspeito, motivos
