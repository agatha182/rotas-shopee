"""
Módulo para localização, listagem e cópia segura de planilhas de romaneio da Shopee.
Garante que o arquivo original na pasta de Downloads permaneça 100% intacto.
"""

import os
import glob
import shutil
import hashlib
from typing import List, Dict, Any, Optional

try:
    import openpyxl
except ImportError:
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "vendor"))
    import openpyxl


def calcular_hash_arquivo(caminho: str) -> str:
    """Calcula hash SHA256 do arquivo para conferir duplicidade de conteúdo."""
    hasher = hashlib.sha256()
    with open(caminho, "rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


def obter_pasta_romaneio(config: Dict[str, Any]) -> str:
    """Retorna o caminho resolvido da pasta Romaneio."""
    caminho = config.get("caminhos", {}).get("pasta_romaneio", "~/storage/downloads/Romaneio")
    return os.path.expanduser(caminho)


def obter_pasta_planilhas(config: Dict[str, Any]) -> str:
    """Retorna o caminho resolvido da pasta interna de planilhas."""
    caminho = config.get("caminhos", {}).get("pasta_planilhas", "planilhas")
    caminho = os.path.expanduser(caminho)
    if not os.path.isabs(caminho):
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        caminho = os.path.join(base_dir, caminho)
    return caminho


def inspecionar_metadados_planilha(caminho: str) -> Dict[str, Any]:
    """
    Inspeciona rapidamente o arquivo .xlsx para extrair AT ID, data e número de pacotes.
    """
    resultado = {
        "caminho": caminho,
        "nome_arquivo": os.path.basename(caminho),
        "tamanho_bytes": os.path.getsize(caminho) if os.path.exists(caminho) else 0,
        "modificado_em": os.path.getmtime(caminho) if os.path.exists(caminho) else 0,
        "at_id": None,
        "data_rota": None,
        "total_pacotes": 0,
        "valido": False,
        "erro": None
    }

    wb = None
    try:
        with open(caminho, "rb") as f:
            if f.read(4) != b"PK\x03\x04":
                resultado["erro"] = "Arquivo .xlsx inválido ou corrompido"
                return resultado

        wb = openpyxl.load_workbook(caminho, data_only=True)
        ws = wb.active
        # Leitura rápida da primeira linha (cabeçalhos) e contagem
        rows = ws.iter_rows(values_only=True)
        cabecalho = next(rows, None)
        if not cabecalho:
            resultado["erro"] = "Planilha vazia"
            return resultado

        # Localiza índice do AT ID e SPX TN
        headers_lower = [str(c).strip().lower() if c else "" for c in cabecalho]
        idx_at = next((i for i, h in enumerate(headers_lower) if "at id" in h), None)

        linhas_validas = 0
        at_id_encontrado = None

        for r in rows:
            if not r or all(v is None for v in r):
                continue
            linhas_validas += 1
            if at_id_encontrado is None and idx_at is not None and idx_at < len(r) and r[idx_at]:
                at_id_encontrado = str(r[idx_at]).strip()

        resultado["total_pacotes"] = linhas_validas
        resultado["at_id"] = at_id_encontrado
        if at_id_encontrado and len(at_id_encontrado) >= 10:
            # Ex: AT20260101XXXXX -> data 2026-01-01
            d = at_id_encontrado[2:10]
            if d.isdigit():
                resultado["data_rota"] = f"{d[:4]}-{d[4:6]}-{d[6:8]}"

        resultado["valido"] = linhas_validas > 0
    except Exception:
        resultado["erro"] = "Arquivo .xlsx inválido ou corrompido"
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass

    return resultado


def listar_planilhas_disponiveis(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Lista planilhas encontradas na pasta Romaneio (se existir) e na pasta local planilhas/.
    Ordena do mais recente para o mais antigo.
    """
    pasta_romaneio = obter_pasta_romaneio(config)
    pasta_local = obter_pasta_planilhas(config)

    candidatos = []
    # 1. Pasta Romaneio (Downloads do celular)
    if os.path.exists(pasta_romaneio):
        candidatos.extend(glob.glob(os.path.join(pasta_romaneio, "*.xlsx")))

    # 2. Pasta local planilhas/
    if os.path.exists(pasta_local):
        candidatos.extend(glob.glob(os.path.join(pasta_local, "*.xlsx")))

    # Remove caminhos duplicados
    caminhos_unicos = sorted(list(set(candidatos)), key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)

    lista_info = []
    pasta_romaneio_abs = os.path.abspath(pasta_romaneio)
    for p in caminhos_unicos:
        info = inspecionar_metadados_planilha(p)
        try:
            eh_romaneio = os.path.commonpath([pasta_romaneio_abs, os.path.abspath(p)]) == pasta_romaneio_abs
        except ValueError:
            eh_romaneio = False
        info["origem"] = "romaneio" if eh_romaneio else "local"
        lista_info.append(info)

    return lista_info


def copiar_para_planilhas_local(caminho_origem: str, config: Dict[str, Any]) -> str:
    """
    Copia o arquivo selecionado para a pasta planilhas/ local do app,
    MANTENDO o arquivo original intacto e preservando seu nome.
    Se o arquivo já existir no destino com o mesmo conteúdo, reaproveita.
    """
    pasta_destino = obter_pasta_planilhas(config)
    os.makedirs(pasta_destino, exist_ok=True)
    pasta_destino_real = os.path.realpath(pasta_destino)

    nome_arquivo = os.path.basename(caminho_origem.replace("\\", "/")) or "planilha.xlsx"
    destino_candidato = os.path.join(pasta_destino_real, nome_arquivo)
    if os.path.commonpath([pasta_destino_real, os.path.realpath(destino_candidato)]) != pasta_destino_real:
        raise ValueError("Nome de arquivo inválido")

    # Se já é o mesmo caminho, não precisa copiar
    if os.path.realpath(caminho_origem) == os.path.realpath(destino_candidato):
        return destino_candidato

    if os.path.exists(destino_candidato):
        # Compara hash
        hash_origem = calcular_hash_arquivo(caminho_origem)
        hash_dest = calcular_hash_arquivo(destino_candidato)
        if hash_origem == hash_dest:
            return destino_candidato
        # Se tem o mesmo nome mas conteúdo diferente, cria com sufixo
        base, ext = os.path.splitext(nome_arquivo)
        destino_candidato = os.path.join(pasta_destino, f"{base}_novo{ext}")

    # Copia segura
    shutil.copy2(caminho_origem, destino_candidato)
    return destino_candidato
