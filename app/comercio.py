"""
Módulo de identificação e memória de comércios no Lago Sul.
Utiliza heurística de pontuação calibrada e histórico persistido no SQLite.
"""

import re
import unicodedata
import sqlite3
from typing import Tuple, Dict, Any, Optional

# Expressões Regulares de Alta Precisão para o Lago Sul
PADROES_FORTES = [
    re.compile(r"\bqi\s*\d+(/\d+)?\s+(bloco|bl)\b", re.IGNORECASE),
    re.compile(r"\b(loja|lj|lojas)\s*\d+", re.IGNORECASE),
    re.compile(r"\b(sala|sl|sal)\s*\d+", re.IGNORECASE),
    re.compile(r"\barea\s+especial\b", re.IGNORECASE),
    re.compile(r"\bposto\s+(ipiranga|shell|br|petrobras|gasolina|conveniencia)\b", re.IGNORECASE),
]

PALAVRAS_COMERCIO = {
    "loja", "sala", "bloco", "quiosque", "quioque", "kiosque", "comercio local",
    "comercial", "shopping", "galeria", "edificio", "edif", "predio", "center",
    "plaza", "clinica", "orthophysio", "ortho", "consultorio", "medical", "odonto",
    "farmacia", "drogaria", "drogasil", "restaurante", "lanchonete", "padaria",
    "pain", "cafe", "buffet", "sushi", "mercado", "supermercado", "conveniencia",
    "escritorio", "salao", "barbearia", "hair", "beleza", "estetica", "podologia",
    "academia", "studio", "estudio", "escola", "mosaic", "colegio", "igreja",
    "hotel", "oficina", "chaveiro", "veterinaria", "pet", "otica", "ltda",
    "eireli", "empresa", "tour", "subsolo", "portaria", "posto", "banco",
    "lavajato", "box", "burguer", "hospital", "laboratorio",
}

PALAVRAS_COMERCIO_FORTE = {
    "clinica", "orthophysio", "ortho", "escola", "mosaic", "colegio",
    "farmacia", "drogaria", "veterinaria", "restaurante", "padaria",
    "academia", "supermercado", "mercado", "hospital", "consultorio",
    "laboratorio", "oficina", "barbearia", "salao", "shopping",
}

PALAVRAS_RESIDENCIA = {"casa", "cs", "residencia", "apto", "apartamento", "chacara"}
PADRAO_RESIDENCIA_FORTE = re.compile(r"\b(conjunto|cj|conj)\s*\d+.*\b(casa|cs)\b", re.IGNORECASE)

MARCADORES_REFERENCIA = [
    "perto", "proximo", "em frente", "frente", "ao lado", "lado", "passando",
    "depois", "antes", "atras", "vizinho", "esquina", "referencia",
]


def normalizar_texto(texto: str) -> str:
    """Remove acentos, converte para minúsculas e simplifica espaçamentos."""
    if not texto:
        return ""
    sem_acento = unicodedata.normalize('NFKD', texto).encode('ascii', 'ignore').decode('ascii')
    return " ".join(sem_acento.lower().split())


def gerar_chave_comercio(endereco: str, lat: float, lon: float) -> str:
    """Gera chave composta para memorização (coordenada com 5 casas decimais)."""
    return f"{lat:.5f},{lon:.5f}"


def remover_trechos_de_referencia(texto: str) -> str:
    """
    Remove até 4 palavras subsequentes a termos de referência
    (ex: 'perto do Supermercado Oba' -> neutraliza termos comerciais puramente referenciais).
    """
    palavras = texto.split()
    indices_para_remover = set()

    for i, p in enumerate(palavras):
        # Verifica termos compostos como 'em frente', 'ao lado'
        termo_2 = f"{p} {palavras[i+1]}" if i + 1 < len(palavras) else ""
        if termo_2 in MARCADORES_REFERENCIA:
            for k in range(i, min(i + 5, len(palavras))):
                indices_para_remover.add(k)
        elif p in MARCADORES_REFERENCIA:
            for k in range(i, min(i + 4, len(palavras))):
                indices_para_remover.add(k)

    resultado = [p for i, p in enumerate(palavras) if i not in indices_para_remover]
    return " ".join(resultado)


def avaliar_endereco(endereco: str) -> Tuple[bool, int, str]:
    """
    Avalia o endereço via heurística de pontuação.
    Retorna (is_comercio, pontuacao, detalhes).
    Critério: pontuacao >= 2 -> Comércio.
    """
    norm = normalizar_texto(endereco)
    score = 0
    detalhes = []

    # 1. Checagem de padrões fortes de comércio (+2)
    for pat in PADROES_FORTES:
        if pat.search(norm):
            score += 2
            detalhes.append(f"padrao_forte({pat.pattern})")
            break

    # 2. Residência forte (-3)
    is_residencia_forte = bool(PADRAO_RESIDENCIA_FORTE.search(norm))
    if is_residencia_forte:
        score -= 3
        detalhes.append("residencia_conjunto_casa")

    # 3. Análise de palavras após limpar marcadores de referência
    texto_sem_ref = remover_trechos_de_referencia(norm)
    palavras_texto = set(re.findall(r"\b[a-z0-9]+\b", texto_sem_ref))

    comercio_forte_encontrados = set(palavras_texto.intersection(PALAVRAS_COMERCIO_FORTE))
    if re.search(r"\bcentro\s+medico\b", texto_sem_ref):
        comercio_forte_encontrados.add("centro medico")

    if comercio_forte_encontrados and not is_residencia_forte:
        score += 2
        detalhes.append(f"palavras_comercio_forte({','.join(sorted(comercio_forte_encontrados))})")

    comercio_encontrados = palavras_texto.intersection(PALAVRAS_COMERCIO)
    if comercio_encontrados:
        pts = min(2, len(comercio_encontrados))
        score += pts
        detalhes.append(f"palavras_comercio({','.join(sorted(comercio_encontrados))})")

    residencia_encontradas = palavras_texto.intersection(PALAVRAS_RESIDENCIA)
    if residencia_encontradas:
        score -= 2
        detalhes.append(f"palavras_residencia({','.join(residencia_encontradas)})")

    is_comercio = score >= 2
    return is_comercio, score, "; ".join(detalhes)


def classificar_parada(endereco: str, lat: float, lon: float, conn: Optional[sqlite3.Connection] = None) -> bool:
    """
    Classifica a parada consultando primeiro o histórico do banco de dados (comercios_conhecidos)
    e, na ausência, aplicando a heurística de pontuação.
    """
    if conn:
        chave = gerar_chave_comercio(endereco, lat, lon)
        row = conn.execute(
            "SELECT is_comercio FROM comercios_conhecidos WHERE chave = ?",
            (chave,)
        ).fetchone()
        if row is not None:
            return bool(row["is_comercio"])

    is_com, _, _ = avaliar_endereco(endereco)
    return is_com


def memorizar_comercio(endereco: str, lat: float, lon: float, is_comercio: bool, conn: sqlite3.Connection):
    """
    Registra ou atualiza a preferência manual do usuário no banco persistente.
    """
    chave = gerar_chave_comercio(endereco, lat, lon)
    from .relogio import agora_iso
    conn.execute("""
        INSERT INTO comercios_conhecidos (chave, endereco, is_comercio, data_registro)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(chave) DO UPDATE SET
            is_comercio = excluded.is_comercio,
            data_registro = excluded.data_registro,
            endereco = excluded.endereco
    """, (chave, endereco, 1 if is_comercio else 0, agora_iso()))
    conn.commit()
