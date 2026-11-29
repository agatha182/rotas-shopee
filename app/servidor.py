"""
Módulo servidor.py: rotas REST da API e entrega de arquivos estáticos/PWA via Bottle.
Executa com multithreading nativo da biblioteca padrão (wsgiref / ThreadingHTTPServer).
"""

import os
import re
import sys
import copy
import glob
import hmac
import json
import math
import hashlib
import socket
import threading
import traceback
from datetime import datetime
from typing import Dict, Any, Optional, Tuple
from urllib.parse import urlparse

# Garante acesso aos pacotes vendorizados
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

from bottle import Bottle, request, response, static_file, HTTPResponse, ServerAdapter
from contextlib import closing

from .db import (
    get_db, init_db, is_modo_teste, set_modo_teste,
    descartar_banco_teste
)
from .relogio import (
    agora_iso, ativar_simulacao, desativar_simulacao,
    is_simulando, get_fator
)
from .romaneio import (
    listar_planilhas_disponiveis, copiar_para_planilhas_local,
    obter_pasta_planilhas, obter_pasta_romaneio, calcular_hash_arquivo
)
from .leitor import importar_planilha_para_db, PlanilhaValidationError
from .distancias import obter_matriz_distancias, gerar_polilinha_trajeto
from .otimizador import otimizar_sequencia_completa
from .estado import (
    obter_estado_completo, dar_largada, cancelar_preparacao,
    reordenar_paradas, alternar_comercio, concluir_parada,
    marcar_insucesso_parada, reativar_parada,
    atualizar_status_pacote, desfazer_ultima_acao,
    solicitar_encerramento, voltar_para_em_rota, obter_rota_ativa,
    iniciar_cronometro, pausar_cronometro, atualizar_coordenada_parada,
    limpar_undo, incrementar_versao_rota,
    jogar_parada_para_final, mover_pacote_para_parada
)
from .relatorio import gerar_relatorio_encerramento

app = Bottle()
_CONFIG = {}
_CONFIG_PATH = None
_CONFIG_MTIME = None
_CONFIG_LOCK = threading.Lock()
_POSICAO_SIMULADA = None
_SIM_LOCK = threading.Lock()

DEFAULT_BASE_LAT = -15.836000
DEFAULT_BASE_LON = -47.870000
DEFAULT_BASE_NOME = "Base de Saída"
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
ZIP_MAGIC_BYTES = b"PK\x03\x04"

_DEFAULT_CONFIG: Dict[str, Any] = {
    "servidor": {
        "host": "127.0.0.1",
        "porta": 8090,
    },
    "caminhos": {
        "pasta_romaneio": "~/storage/downloads/Romaneio",
        "pasta_planilhas": "planilhas",
        "pasta_relatorios": "relatorios",
        "banco_padrao": "dev.db",
        "banco_termux": "~/.local/share/rotas/rotas.db",
    },
    "base_inicial": {
        "nome": DEFAULT_BASE_NOME,
        "lat": DEFAULT_BASE_LAT,
        "lon": DEFAULT_BASE_LON,
    },
    "agrupamento": {
        "distancia_max_metros": 15.0,
        "casas_decimais_coord": 5,
    },
    "tempos_padrao": {
        "atendimento_comercio_min": 4.0,
        "atendimento_casa_min": 2.0,
        "pacote_adicional_min": 0.5,
        "velocidade_media_kmh": 30.0,
    },
    "regioes": {
        "lago-sul": {
            "id": "lago-sul",
            "nome": "Lago Sul",
            "centro": {"lat": -15.836, "lon": -47.855},
            "bbox": {
                "min_lat": -15.885,
                "max_lat": -15.785,
                "min_lon": -47.895,
                "max_lon": -47.780,
            },
            "distancia_max_centroide_km": 18.0,
            "arquivo_grafo": "dados/regioes/lago-sul/grafo.json.gz",
        }
    },
}


def log_info(tag: str, msg: str):
    """Emite log formatado no terminal com timestamp para fácil depuração."""
    hora = datetime.now().strftime("%H:%M:%S")
    print(f"[{hora}] [{tag}] {msg}", flush=True)


def log_erro(tag: str, msg: str, exc: Optional[Exception] = None):
    """Emite log de erro e traceback no terminal."""
    hora = datetime.now().strftime("%H:%M:%S")
    print(f"[{hora}] [ERRO-{tag}] {msg}", flush=True)
    if exc:
        traceback.print_exc()


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Combina dicionários recursivamente preservando chaves padrão ausentes."""
    resultado = copy.deepcopy(base)
    for chave, valor in override.items():
        if isinstance(valor, dict) and isinstance(resultado.get(chave), dict):
            resultado[chave] = _deep_merge(resultado[chave], valor)
        else:
            resultado[chave] = copy.deepcopy(valor)
    return resultado


def carregar_config() -> Dict[str, Any]:
    """Carrega config.json com fallback limpo para config.example.json e defaults internos."""
    global _CONFIG, _CONFIG_PATH, _CONFIG_MTIME
    candidatos = [
        os.path.join(BASE_DIR, "config.json"),
        os.path.join(BASE_DIR, "config.example.json"),
    ]
    cfg_path = next((p for p in candidatos if os.path.isfile(p)), None)

    with _CONFIG_LOCK:
        if cfg_path is None:
            if _CONFIG_PATH is not None or not _CONFIG:
                _CONFIG = copy.deepcopy(_DEFAULT_CONFIG)
                _CONFIG_PATH = None
                _CONFIG_MTIME = None
            return _CONFIG

        mtime = os.path.getmtime(cfg_path)
        if _CONFIG_PATH != cfg_path or _CONFIG_MTIME != mtime or not _CONFIG:
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    carregado = json.load(f)
                if not isinstance(carregado, dict):
                    raise ValueError("Arquivo de configuração deve ser um objeto JSON")
                _CONFIG = _deep_merge(_DEFAULT_CONFIG, carregado)
            except Exception as e:
                log_erro("CONFIG", f"Falha ao ler configuração ({os.path.basename(cfg_path)}), usando padrões", e)
                _CONFIG = copy.deepcopy(_DEFAULT_CONFIG)
            _CONFIG_PATH = cfg_path
            _CONFIG_MTIME = mtime
    return _CONFIG


def json_response(dados: Any, status: int = 200):
    response.content_type = "application/json; charset=utf-8"
    response.status = status
    return json.dumps(dados, ensure_ascii=False)


def _aplicar_headers_seguranca():
    """Adiciona cabeçalhos padrão de segurança nas respostas HTTP."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"


def _resposta_json_abort(dados: Dict[str, Any], status: int) -> HTTPResponse:
    """Cria HTTPResponse JSON com headers de segurança para interrupções em hooks."""
    return HTTPResponse(
        body=json.dumps(dados, ensure_ascii=False),
        status=status,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        },
    )


@app.hook("before_request")
def _validar_seguranca_requisicao():
    """Valida Origin vs Host em requisições mutantes e token de API opcional."""
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        origin = request.headers.get("Origin")
        if origin is not None:
            host = (request.headers.get("Host") or "").strip().lower()
            parsed = urlparse(origin.strip())
            if (
                parsed.scheme not in ("http", "https")
                or not parsed.netloc
                or not host
                or parsed.netloc.lower() != host
            ):
                raise _resposta_json_abort({"erro": "Origem da requisição não permitida"}, 403)

    if request.path.startswith("/api/"):
        cfg = carregar_config()
        token_esperado = (cfg.get("servidor") or {}).get("api_token") or cfg.get("api_token")
        if isinstance(token_esperado, str) and token_esperado.strip():
            token_esperado = token_esperado.strip()
            fornecido = None
            auth_header = request.headers.get("Authorization", "")
            if auth_header.lower().startswith("bearer "):
                fornecido = auth_header[7:].strip()
            if not fornecido:
                fornecido = (request.headers.get("X-API-Token") or "").strip()
            if not fornecido:
                fornecido = (request.query.get("token") or "").strip()
            if not fornecido or not hmac.compare_digest(fornecido, token_esperado):
                raise _resposta_json_abort({"erro": "Token de API ausente ou inválido"}, 401)


@app.hook("after_request")
def _injetar_headers_seguranca():
    _aplicar_headers_seguranca()


@app.error(500)
def _erro_500_json(error):
    """Retorna erro interno em JSON sem expor stack trace ao cliente."""
    log_erro("HTTP500", "Erro interno não tratado no servidor", getattr(error, "exception", None))
    response.content_type = "application/json; charset=utf-8"
    _aplicar_headers_seguranca()
    return json.dumps({"erro": "Erro interno no servidor"}, ensure_ascii=False)


def _obter_corpo_json() -> Tuple[Optional[Dict[str, Any]], Optional[Any]]:
    """Lê e valida o corpo JSON como objeto (dict), retornando erro 400 limpo se inválido."""
    try:
        corpo = request.json
    except Exception:
        return None, json_response({"erro": "JSON inválido"}, 400)
    if corpo is None:
        return {}, None
    if not isinstance(corpo, dict):
        return None, json_response({"erro": "Corpo JSON deve ser um objeto"}, 400)
    return corpo, None


def _validar_coordenadas(lat_raw: Any, lon_raw: Any) -> Optional[Tuple[float, float]]:
    """Valida que latitude e longitude são números finitos dentro dos limites geográficos."""
    if isinstance(lat_raw, bool) or isinstance(lon_raw, bool):
        return None
    try:
        lat_f = float(lat_raw)
        lon_f = float(lon_raw)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        return None
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        return None
    return (lat_f, lon_f)


def _validar_regiao(regiao_id: Any, cfg: Dict[str, Any]) -> Optional[str]:
    """Valida se regiao_id possui formato seguro e está cadastrada em cfg['regioes']."""
    if not isinstance(regiao_id, str):
        return None
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", regiao_id):
        return None
    regioes = cfg.get("regioes") or {}
    if regiao_id not in regioes:
        return None
    return regiao_id


def _validar_caminho_planilha(
    caminho: Any,
    cfg: Dict[str, Any],
    permitir_fixtures: bool = True,
) -> Optional[str]:
    """
    Resolve caminho real da planilha e garante que seja um .xlsx dentro dos diretórios permitidos
    (pasta_romaneio, pasta_planilhas ou tests/fixtures).
    """
    if not isinstance(caminho, str) or not caminho.strip():
        return None
    candidato = os.path.expanduser(caminho.strip())
    if not os.path.isabs(candidato):
        candidato = os.path.join(BASE_DIR, candidato)
    caminho_real = os.path.realpath(candidato)

    if not caminho_real.lower().endswith(".xlsx") or not os.path.isfile(caminho_real):
        return None

    diretorios_permitidos = [
        obter_pasta_romaneio(cfg),
        obter_pasta_planilhas(cfg),
    ]
    if permitir_fixtures:
        diretorios_permitidos.append(os.path.join(BASE_DIR, "tests", "fixtures"))

    for pasta in diretorios_permitidos:
        pasta_real = os.path.realpath(os.path.expanduser(pasta))
        try:
            if os.path.commonpath([pasta_real, caminho_real]) == pasta_real:
                return caminho_real
        except ValueError:
            continue
    return None


def _sanitizar_nome_arquivo_xlsx(nome_bruto: Any) -> str:
    """Sanitiza nome de arquivo enviado no upload mantendo extensão .xlsx e caracteres seguros."""
    nome = str(nome_bruto or "").replace("\\", "/").split("/")[-1]
    limpo = re.sub(r"[^A-Za-z0-9._-]", "_", nome).lstrip(".-")
    if not limpo.lower().endswith(".xlsx"):
        limpo = f"{limpo}.xlsx" if limpo else "planilha.xlsx"
    stem = os.path.splitext(limpo)[0].strip("._-") or "planilha"
    return f"{stem[:120]}.xlsx"


def obter_ips_locais():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    if "192.168.43.1" not in ips:
        ips.append("192.168.43.1")
    if "127.0.0.1" not in ips:
        ips.append("127.0.0.1")
    return ips


# =========================================================================
# ROTAS ESTÁTICAS E PWA
# =========================================================================

@app.route("/")
def index():
    return static_file("index.html", root=os.path.join(BASE_DIR, "static"))


@app.route("/manifest.json")
def manifest():
    response.content_type = "application/manifest+json; charset=utf-8"
    return static_file("manifest.json", root=os.path.join(BASE_DIR, "static"))


@app.route("/sw.js")
def service_worker():
    response.content_type = "application/javascript; charset=utf-8"
    return static_file("sw.js", root=os.path.join(BASE_DIR, "static"))


@app.route("/static/<filepath:path>")
def static_assets(filepath):
    return static_file(filepath, root=os.path.join(BASE_DIR, "static"))


@app.route("/dados/regioes/<regiao_id:re:[a-zA-Z0-9_-]+>/mapa.pmtiles")
def dados_mapa_pmtiles(regiao_id):
    cfg = carregar_config()
    if not _validar_regiao(regiao_id, cfg):
        return json_response({"erro": "Região não encontrada"}, 404)
    root_regiao = os.path.join(BASE_DIR, "dados", "regioes", regiao_id)
    return static_file("mapa.pmtiles", root=root_regiao)


@app.route("/api/mapa/<regiao_id>/vias", method="GET")
def api_mapa_vias(regiao_id):
    cfg = carregar_config()
    if not _validar_regiao(regiao_id, cfg):
        return json_response({"erro": "Região inválida"}, 400)
    caminho_gz = os.path.join(BASE_DIR, "dados", "regioes", regiao_id, "malha_viaria.json.gz")
    if os.path.exists(caminho_gz):
        response.content_type = "application/json; charset=utf-8"
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Cache-Control"] = "public, max-age=86400"
        with open(caminho_gz, "rb") as f:
            return f.read()
    caminho_json = os.path.join(BASE_DIR, "dados", "regioes", regiao_id, "malha_viaria.json")
    if os.path.exists(caminho_json):
        return static_file("malha_viaria.json", root=os.path.join(BASE_DIR, "dados", "regioes", regiao_id))
    return json_response({"vias": []})


# =========================================================================
# ROTAS DE INFORMAÇÕES E CONFIGURAÇÃO
# =========================================================================

@app.route("/api/info", method="GET")
def api_info():
    cfg = carregar_config()
    porta = cfg.get("servidor", {}).get("porta", 8090)
    ips = obter_ips_locais()
    urls = [f"http://{ip}:{porta}" for ip in ips]

    return json_response({
        "porta": porta,
        "ips": ips,
        "urls": urls,
        "url_recomendada_celular2": f"http://192.168.43.1:{porta}",
        "modo_teste": is_modo_teste(),
        "simulando_relogio": is_simulando(),
        "fator_relogio": get_fator(),
        "horario_atual": agora_iso()
    })


@app.route("/api/regioes", method="GET")
def api_regioes():
    cfg = carregar_config()
    regioes = cfg.get("regioes", {})
    return json_response(list(regioes.values()))


# =========================================================================
# SELEÇÃO E IMPORTAÇÃO DE PLANILHAS
# =========================================================================

@app.route("/api/romaneio", method="GET")
def api_romaneio_listar():
    cfg = carregar_config()
    planilhas = listar_planilhas_disponiveis(cfg)
    return json_response(planilhas)


def obter_base_retorno_coords(cfg: Dict[str, Any], rota: Optional[Any] = None) -> Tuple[float, float]:
    """
    Retorna coordenadas da base oficial para circuito fechado (retorno à Base de Saída / base_inicial).
    Fixado sempre em cfg['base_inicial'] (-15.836000, -47.870000 por padrão) para manter o circuito consistente.
    """
    base_cfg = (cfg or {}).get("base_inicial") or {}
    lat = base_cfg.get("lat", DEFAULT_BASE_LAT)
    lon = base_cfg.get("lon", DEFAULT_BASE_LON)
    return (float(lat), float(lon))


def _finalizar_importacao_e_otimizar(
    conn,
    cfg: Dict[str, Any],
    at_id: str,
    regiao_id: str,
    origem_lat: Optional[float] = None,
    origem_lon: Optional[float] = None
) -> Dict[str, Any]:
    """Otimiza a rota recém-importada, grava ordem e polilinha em cache e retorna o estado completo."""
    paradas = [dict(r) for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem", (at_id,)).fetchall()]
    retorno_base = obter_base_retorno_coords(cfg)
    conn.execute("UPDATE rotas SET base_lat = ?, base_lon = ? WHERE at_id = ?", (retorno_base[0], retorno_base[1], at_id))
    conn.commit()

    origem = retorno_base
    if origem_lat is not None and origem_lon is not None:
        from .distancias import haversine_metros
        centro = cfg.get("regioes", {}).get(regiao_id, {}).get("centro", {"lat": -15.836, "lon": -47.855})
        if haversine_metros(origem_lat, origem_lon, centro["lat"], centro["lon"]) <= 15000:
            origem = (origem_lat, origem_lon)

    ponto_origem = {"id": -1, "lat": retorno_base[0], "lon": retorno_base[1], "regiao": regiao_id}
    ponto_gps = {"id": -2, "lat": origem[0], "lon": origem[1], "regiao": regiao_id} if origem != retorno_base else None
    matriz = obter_matriz_distancias(paradas, at_id, conn, cfg, ponto_origem=ponto_origem, ponto_gps=ponto_gps)
    paradas_otimizadas, _ = otimizar_sequencia_completa(
        paradas, origem, matriz, apenas_pendentes=True, retorno_coords=retorno_base
    )

    for p in paradas_otimizadas:
        conn.execute("""
            UPDATE paradas SET ordem = ?, distancia_metros = ?, duracao_segundos = ?
            WHERE id = ?
        """, (p["ordem"], p.get("distancia_metros", 0), p.get("duracao_segundos", 0), p["id"]))

    trajeto = gerar_polilinha_trajeto(paradas_otimizadas, cfg, ponto_inicial=origem)
    conn.execute("UPDATE rotas SET trajeto_json = ? WHERE at_id = ?", (json.dumps(trajeto), at_id))
    conn.commit()
    return obter_estado_completo(conn, cfg)


@app.route("/api/romaneio/importar", method="POST")
def api_romaneio_importar():
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro

    regiao_id = _validar_regiao(corpo.get("regiao", "lago-sul"), cfg)
    if not regiao_id:
        return json_response({"erro": "Região inválida"}, 400)

    caminho_validado = _validar_caminho_planilha(corpo.get("caminho"), cfg, permitir_fixtures=True)
    if not caminho_validado:
        return json_response({"erro": "Caminho de arquivo inválido ou não permitido"}, 400)

    origem_dict = corpo.get("origem")
    orig_lat, orig_lon = None, None
    if origem_dict is not None:
        if not isinstance(origem_dict, dict):
            return json_response({"erro": "Coordenadas de origem inválidas"}, 400)
        if "lat" in origem_dict or "lon" in origem_dict:
            coords = _validar_coordenadas(origem_dict.get("lat"), origem_dict.get("lon"))
            if not coords:
                return json_response({"erro": "Coordenadas de origem inválidas"}, 400)
            orig_lat, orig_lon = coords

    # Copia segura para pasta local (mantém original intacto)
    caminho_local = copiar_para_planilhas_local(caminho_validado, cfg)

    with closing(get_db()) as conn:
        try:
            res = importar_planilha_para_db(caminho_local, conn, cfg, regiao_id=regiao_id)
        except PlanilhaValidationError as e:
            return json_response({"erro": str(e)}, 400)
        except Exception as e:
            log_erro("IMPORTAR", "Erro inesperado ao importar planilha de romaneio", e)
            return json_response({"erro": "Não foi possível importar a planilha"}, 400)
        limpar_undo()
        estado = _finalizar_importacao_e_otimizar(conn, cfg, res["at_id"], regiao_id, orig_lat, orig_lon)
        return json_response(estado)


@app.route("/api/importar", method="POST")
def api_upload_importar():
    cfg = carregar_config()
    if request.content_length and request.content_length > MAX_UPLOAD_BYTES:
        return json_response({"erro": "Arquivo excede o limite máximo de 15 MB"}, 413)

    upload = request.files.get("arquivo")
    if not upload:
        return json_response({"erro": "Nenhum arquivo enviado"}, 400)

    regiao_id = _validar_regiao(request.forms.get("regiao", "lago-sul"), cfg)
    if not regiao_id:
        return json_response({"erro": "Região inválida"}, 400)

    nome_bruto = upload.raw_filename or upload.filename or ""
    if not str(nome_bruto).strip().lower().endswith(".xlsx"):
        return json_response({"erro": "Formato inválido. Envie uma planilha .xlsx"}, 400)

    origem_lat_s = request.forms.get("origem_lat")
    origem_lon_s = request.forms.get("origem_lon")
    orig_lat, orig_lon = None, None
    if origem_lat_s or origem_lon_s:
        coords = _validar_coordenadas(origem_lat_s, origem_lon_s)
        if not coords:
            return json_response({"erro": "Coordenadas de origem inválidas"}, 400)
        orig_lat, orig_lon = coords

    try:
        if hasattr(upload.file, "seek"):
            upload.file.seek(0)
        conteudo = upload.file.read(MAX_UPLOAD_BYTES + 1)
    except Exception as e:
        log_erro("UPLOAD", "Erro ao ler arquivo enviado", e)
        return json_response({"erro": "Falha ao ler o arquivo enviado"}, 400)

    if len(conteudo) > MAX_UPLOAD_BYTES:
        return json_response({"erro": "Arquivo excede o limite máximo de 15 MB"}, 413)
    if len(conteudo) < 4 or not conteudo.startswith(ZIP_MAGIC_BYTES):
        return json_response({"erro": "Arquivo .xlsx inválido"}, 400)

    pasta_planilhas = obter_pasta_planilhas(cfg)
    os.makedirs(pasta_planilhas, exist_ok=True)
    pasta_real = os.path.realpath(pasta_planilhas)

    nome_seguro = _sanitizar_nome_arquivo_xlsx(nome_bruto)
    caminho_salvo = os.path.join(pasta_real, nome_seguro)
    criou_arquivo = False

    hash_upload = hashlib.sha256(conteudo).hexdigest()
    if os.path.exists(caminho_salvo):
        try:
            if calcular_hash_arquivo(caminho_salvo) == hash_upload:
                pass
            else:
                stem, ext = os.path.splitext(nome_seguro)
                contador = 1
                while os.path.exists(caminho_salvo):
                    caminho_salvo = os.path.join(pasta_real, f"{stem}_{contador}{ext}")
                    contador += 1
                with open(caminho_salvo, "wb") as f_out:
                    f_out.write(conteudo)
                criou_arquivo = True
        except Exception as e:
            log_erro("UPLOAD", "Erro ao salvar arquivo enviado", e)
            return json_response({"erro": "Erro ao armazenar a planilha"}, 500)
    else:
        try:
            with open(caminho_salvo, "wb") as f_out:
                f_out.write(conteudo)
            criou_arquivo = True
        except Exception as e:
            log_erro("UPLOAD", "Erro ao gravar arquivo enviado", e)
            return json_response({"erro": "Erro ao armazenar a planilha"}, 500)

    with closing(get_db()) as conn:
        try:
            res = importar_planilha_para_db(caminho_salvo, conn, cfg, regiao_id=regiao_id)
        except PlanilhaValidationError as e:
            if criou_arquivo and os.path.exists(caminho_salvo):
                try:
                    os.remove(caminho_salvo)
                except OSError:
                    pass
            return json_response({"erro": str(e)}, 400)
        except Exception as e:
            if criou_arquivo and os.path.exists(caminho_salvo):
                try:
                    os.remove(caminho_salvo)
                except OSError:
                    pass
            log_erro("UPLOAD", "Erro ao processar planilha enviada", e)
            return json_response({"erro": "Não foi possível importar a planilha enviada"}, 400)
        limpar_undo()
        estado = _finalizar_importacao_e_otimizar(conn, cfg, res["at_id"], regiao_id, orig_lat, orig_lon)
        return json_response(estado)


# =========================================================================
# ESTADO GERAL E SINCRONIZAÇÃO (POLLING CONDICIONAL)
# =========================================================================

@app.route("/api/estado", method="GET")
def api_estado():
    cfg = carregar_config()
    versao_cliente_raw = request.query.get("versao")
    versao_cliente = int(versao_cliente_raw) if versao_cliente_raw and versao_cliente_raw.isdigit() else None
    at_id_cliente = request.query.get("at_id")
    fase_cliente = request.query.get("fase")

    with closing(get_db()) as conn:
        estado = obter_estado_completo(
            conn, cfg,
            versao_cliente=versao_cliente,
            at_id_cliente=at_id_cliente,
            fase_cliente=fase_cliente
        )

    if not estado.get("modificado", True):
        response.status = 304
        return ""

    with _SIM_LOCK:
        pos_sim = dict(_POSICAO_SIMULADA) if _POSICAO_SIMULADA else None
    if pos_sim and is_modo_teste():
        estado["posicao_simulada"] = pos_sim

    return json_response(estado)


# =========================================================================
# AÇÕES DA ROTA
# =========================================================================

@app.route("/api/rota/largada", method="POST")
def api_rota_largada():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota em preparação"}, 400)

        dar_largada(conn, rota["at_id"])
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/cronometro/play", method="POST")
def api_rota_cronometro_play():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota ativa"}, 400)
        log_info("CRONOMETRO", f"Play acionado na rota {rota['at_id']}")
        iniciar_cronometro(conn, rota["at_id"])
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/cronometro/pause", method="POST")
def api_rota_cronometro_pause():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota ativa"}, 400)
        log_info("CRONOMETRO", f"Pause acionado na rota {rota['at_id']}")
        pausar_cronometro(conn, rota["at_id"])
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/cancelar", method="POST")
def api_rota_cancelar():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota ativa"}, 400)

        cancelar_preparacao(conn, rota["at_id"])
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/otimizar", method="POST")
def api_otimizar():
    inicio_ts = datetime.now()
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota ativa"}, 400)

        at_id = rota["at_id"]
        retorno_base = obter_base_retorno_coords(cfg, rota)
        origem_dict = corpo.get("origem")
        origem = None
        if origem_dict is not None:
            if not isinstance(origem_dict, dict):
                return json_response({"erro": "Coordenadas de origem inválidas"}, 400)
            if "lat" in origem_dict or "lon" in origem_dict:
                origem = _validar_coordenadas(origem_dict.get("lat"), origem_dict.get("lon"))
                if not origem:
                    return json_response({"erro": "Coordenadas de origem inválidas"}, 400)
        apenas_pendentes = bool(corpo.get("apenas_pendentes", True))

        priorizar_com = corpo.get("priorizar_comercios")
        if priorizar_com is None:
            priorizar_com = bool(rota.get("priorizar_comercios", 1))
        else:
            priorizar_com = bool(priorizar_com)
            conn.execute("UPDATE rotas SET priorizar_comercios = ? WHERE at_id = ?", (1 if priorizar_com else 0, at_id))
            conn.commit()

        log_info("OTIMIZADOR", f"Otimizando rota {at_id} (apenas_pendentes={apenas_pendentes}, priorizar_comercios={priorizar_com})...")

        paradas = [dict(r) for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem", (at_id,)).fetchall()]
        # Destrava paradas pendentes quando o usuário solicita reotimização explícita
        for p in paradas:
            if not apenas_pendentes or p.get("status") not in ("concluida", "insucesso"):
                p["travada"] = 0

        regiao_rota = rota.get("regiao", "lago-sul")
        ponto_origem = {"id": -1, "lat": retorno_base[0], "lon": retorno_base[1], "regiao": regiao_rota}
        ponto_gps = {"id": -2, "lat": origem[0], "lon": origem[1], "regiao": regiao_rota} if (origem and origem != retorno_base) else None
        matriz = obter_matriz_distancias(paradas, at_id, conn, cfg, ponto_origem=ponto_origem, ponto_gps=ponto_gps)
        paradas_otimizadas, metricas = otimizar_sequencia_completa(
            paradas, origem, matriz, apenas_pendentes=apenas_pendentes, priorizar_comercios=priorizar_com, retorno_coords=retorno_base
        )

        for p in paradas_otimizadas:
            conn.execute("""
                UPDATE paradas SET ordem = ?, travada = ?, distancia_metros = ?, duracao_segundos = ?
                WHERE id = ?
            """, (p["ordem"], p.get("travada", 0), p.get("distancia_metros", 0), p.get("duracao_segundos", 0), p["id"]))

        # Atualiza trajeto_json em cache: se estiver recalculando apenas pendentes a partir do GPS,
        # traça a polilinha das paradas ativas partindo diretamente da localização atual (origem) ou última concluída
        paradas_ativas_trajeto = [p for p in paradas_otimizadas if p.get("status") not in ("concluida", "insucesso")] if apenas_pendentes else paradas_otimizadas
        concluidas_traj = [p for p in paradas_otimizadas if p.get("status") in ("concluida", "insucesso")] if apenas_pendentes else []
        if origem:
            ponto_inicial_trajeto = origem
        elif concluidas_traj:
            ponto_inicial_trajeto = (concluidas_traj[-1]["lat"], concluidas_traj[-1]["lon"])
        else:
            ponto_inicial_trajeto = retorno_base
        novo_trajeto = gerar_polilinha_trajeto(paradas_ativas_trajeto or paradas_otimizadas, cfg, ponto_inicial=ponto_inicial_trajeto)
        conn.execute("UPDATE rotas SET trajeto_json = ? WHERE at_id = ?", (json.dumps(novo_trajeto), at_id))
        conn.commit()

        incrementar_versao_rota(conn, at_id)

        delta = (datetime.now() - inicio_ts).total_seconds()
        log_info("OTIMIZADOR", f"Rota otimizada com sucesso em {delta:.2f}s ({len(paradas_otimizadas)} paradas, {metricas.get('distancia_km')}km)")

        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/priorizar-comercios", method="POST")
def api_toggle_priorizar_comercios():
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota ativa"}, 400)

        at_id = rota["at_id"]
        valor = bool(corpo.get("priorizar_comercios", True))
        conn.execute("UPDATE rotas SET priorizar_comercios = ? WHERE at_id = ?", (1 if valor else 0, at_id))
        conn.commit()
        log_info("ROTA", f"Priorizar comércios alterado para: {valor}")

        # Reotimiza com a nova configuração se solicitado
        if corpo.get("reotimizar", True):
            retorno_base = obter_base_retorno_coords(cfg, rota)
            paradas = [dict(r) for r in conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem", (at_id,)).fetchall()]
            for p in paradas:
                if p.get("status") not in ("concluida", "insucesso"):
                    p["travada"] = 0
            ponto_origem = {"id": -1, "lat": retorno_base[0], "lon": retorno_base[1], "regiao": rota.get("regiao", "lago-sul")}
            matriz = obter_matriz_distancias(paradas, at_id, conn, cfg, ponto_origem=ponto_origem)
            paradas_otimizadas, _ = otimizar_sequencia_completa(
                paradas, None, matriz, apenas_pendentes=True, priorizar_comercios=valor, retorno_coords=retorno_base
            )
            for p in paradas_otimizadas:
                conn.execute("""
                    UPDATE paradas SET ordem = ?, travada = ?, distancia_metros = ?, duracao_segundos = ?
                    WHERE id = ?
                """, (p["ordem"], p.get("travada", 0), p.get("distancia_metros", 0), p.get("duracao_segundos", 0), p["id"]))
            paradas_ativas_trajeto = [p for p in paradas_otimizadas if p.get("status") not in ("concluida", "insucesso")]
            concluidas_traj = [p for p in paradas_otimizadas if p.get("status") in ("concluida", "insucesso")]
            ponto_inicial_trajeto = (concluidas_traj[-1]["lat"], concluidas_traj[-1]["lon"]) if concluidas_traj else retorno_base
            novo_trajeto = gerar_polilinha_trajeto(paradas_ativas_trajeto or paradas_otimizadas, cfg, ponto_inicial=ponto_inicial_trajeto)
            conn.execute("UPDATE rotas SET trajeto_json = ? WHERE at_id = ?", (json.dumps(novo_trajeto), at_id))
            conn.commit()

        incrementar_versao_rota(conn, at_id)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/reordenar", method="POST")
def api_reordenar():
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    ordem_ids = corpo.get("ordem", [])
    if (
        not isinstance(ordem_ids, list)
        or not ordem_ids
        or not all(isinstance(x, int) and not isinstance(x, bool) for x in ordem_ids)
    ):
        return json_response({"erro": "Lista de ordem inválida ou vazia"}, 400)

    with closing(get_db()) as conn:
        res = reordenar_paradas(conn, cfg, ordem_ids)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/parada/<parada_id:int>/comercio", method="POST")
def api_alternar_comercio(parada_id):
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    is_com = corpo.get("is_comercio", True)
    fecha_as = corpo.get("fecha_as")

    with closing(get_db()) as conn:
        res = alternar_comercio(conn, cfg, parada_id, is_com, fecha_as)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/parada/<parada_id:int>/concluir", method="POST")
def api_concluir_parada(parada_id):
    cfg = carregar_config()
    with closing(get_db()) as conn:
        log_info("ROTA", f"Parada #{parada_id} concluída com sucesso")
        res = concluir_parada(conn, cfg, parada_id)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/parada/<parada_id:int>/insucesso", method="POST")
def api_insucesso_parada(parada_id):
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    motivo = corpo.get("motivo", "Insucesso registrado")
    with closing(get_db()) as conn:
        log_info("INSUCESSO", f"Marcando parada #{parada_id} como insucesso (motivo: {motivo})")
        res = marcar_insucesso_parada(conn, cfg, parada_id, motivo=motivo)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/pacote/<spx_tn>/status", method="POST")
def api_status_pacote(spx_tn):
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    status = corpo.get("status", "entregue")
    motivo = corpo.get("motivo")

    with closing(get_db()) as conn:
        res = atualizar_status_pacote(conn, cfg, spx_tn, status, motivo)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/parada/<parada_id:int>/jogar-final", method="POST")
def api_jogar_parada_para_final(parada_id):
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    escopo = corpo.get("escopo", "rota")

    with closing(get_db()) as conn:
        log_info("ROTA", f"Jogando parada #{parada_id} para o final (escopo={escopo})")
        res = jogar_parada_para_final(conn, cfg, parada_id, escopo=escopo)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/pacote/<spx_tn>/mover", method="POST")
def api_mover_pacote(spx_tn):
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    destino_ordem = corpo.get("destino_parada_ordem")
    destino_id = corpo.get("destino_parada_id")
    criar_nova = bool(corpo.get("criar_nova_parada", False))

    with closing(get_db()) as conn:
        log_info(
            "ROTA",
            f"Movendo pacote {spx_tn} (destino_ordem={destino_ordem}, destino_id={destino_id}, criar_nova={criar_nova})",
        )
        res = mover_pacote_para_parada(
            conn,
            cfg,
            spx_tn,
            destino_parada_ordem=destino_ordem,
            destino_parada_id=destino_id,
            criar_nova_parada=criar_nova,
        )
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/parada/<parada_id:int>/reativar", method="POST")
def api_reativar_parada(parada_id):
    cfg = carregar_config()
    with closing(get_db()) as conn:
        log_info("ROTA", f"Reativando parada #{parada_id} para pendente")
        res = reativar_parada(conn, cfg, parada_id)
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/parada/<parada_id:int>/coordenada", method="POST")
def api_atualizar_coordenada_parada(parada_id):
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    lat = corpo.get("lat")
    lon = corpo.get("lon")
    if lat is None or lon is None:
        return json_response({"erro": "Latitude e longitude são obrigatórias"}, 400)

    coords = _validar_coordenadas(lat, lon)
    if not coords:
        return json_response({"erro": "Coordenadas inválidas"}, 400)
    lat_f, lon_f = coords

    salvar_memoria = bool(corpo.get("salvar_memoria", True))
    reotimizar = bool(corpo.get("reotimizar", False))

    with closing(get_db()) as conn:
        log_info("COORD", f"Corrigindo pino da parada #{parada_id} para ({lat_f:.6f}, {lon_f:.6f}) [memoria={salvar_memoria}]")
        res = atualizar_coordenada_parada(
            conn, cfg, parada_id, lat_f, lon_f,
            salvar_memoria=salvar_memoria, reotimizar=reotimizar
        )
        if not res.get("sucesso"):
            return json_response(res, 400)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/desfazer", method="POST")
def api_desfazer():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        desfazer_ultima_acao(conn, cfg)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/encerramento", method="POST")
def api_rota_solicitar_encerramento():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        solicitar_encerramento(conn)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/voltar", method="POST")
def api_rota_voltar():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        voltar_para_em_rota(conn)
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/rota/finalizar", method="POST")
def api_rota_finalizar():
    cfg = carregar_config()
    with closing(get_db()) as conn:
        rota = obter_rota_ativa(conn)
        if not rota:
            return json_response({"erro": "Nenhuma rota para finalizar"}, 400)

        resumo = gerar_relatorio_encerramento(conn, cfg, rota["at_id"])
        limpar_undo()
        return json_response({
            "sucesso": True,
            "fase": "SEM_ROTA",
            "rota": None,
            "paradas": [],
            "metricas": {},
            "previsao": {},
            "versao": 0,
            "modificado": True,
            "resumo": resumo
        })


# =========================================================================
# RELATÓRIOS E HISTÓRICO
# =========================================================================

@app.route("/api/relatorios", method="GET")
def api_relatorios_listar():
    cfg = carregar_config()
    pasta_relatorios = os.path.expanduser(cfg.get("caminhos", {}).get("pasta_relatorios", "relatorios"))
    if not os.path.isabs(pasta_relatorios):
        pasta_relatorios = os.path.join(BASE_DIR, pasta_relatorios)

    if not os.path.exists(pasta_relatorios):
        return json_response([])

    relatorios = []
    arquivos = sorted(os.listdir(pasta_relatorios), reverse=True)
    for arq in arquivos:
        if arq.endswith(".json"):
            caminho_json = os.path.join(pasta_relatorios, arq)
            try:
                with open(caminho_json, "r", encoding="utf-8") as f:
                    dados = json.load(f)
                nome_base = os.path.splitext(arq)[0]
                arq_csv = f"{nome_base}.csv"
                tem_csv = os.path.exists(os.path.join(pasta_relatorios, arq_csv))
                dados["arquivo_json"] = arq
                dados["arquivo_csv"] = arq_csv if tem_csv else None
                relatorios.append(dados)
            except Exception:
                continue

    return json_response(relatorios)


@app.route("/api/relatorios/download/<filepath:path>", method="GET")
def api_relatorio_download(filepath):
    cfg = carregar_config()
    pasta_relatorios = os.path.expanduser(cfg.get("caminhos", {}).get("pasta_relatorios", "relatorios"))
    if not os.path.isabs(pasta_relatorios):
        pasta_relatorios = os.path.join(BASE_DIR, pasta_relatorios)
    if not str(filepath or "").lower().endswith((".csv", ".json")):
        return json_response({"erro": "Tipo de arquivo não permitido"}, 400)
    return static_file(filepath, root=pasta_relatorios, download=True)


# =========================================================================
# MODO DE TESTE (SIMULAÇÃO)
# =========================================================================

@app.route("/api/teste/iniciar", method="POST")
def api_teste_iniciar():
    global _POSICAO_SIMULADA
    cfg = carregar_config()
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro

    regiao_id = _validar_regiao(corpo.get("regiao", "lago-sul"), cfg)
    if not regiao_id:
        return json_response({"erro": "Região inválida"}, 400)

    fator_raw = corpo.get("fator", 10.0)
    if isinstance(fator_raw, bool):
        return json_response({"erro": "Fator de simulação inválido"}, 400)
    try:
        fator_relogio = float(fator_raw)
    except (TypeError, ValueError):
        return json_response({"erro": "Fator de simulação inválido"}, 400)
    if not math.isfinite(fator_relogio) or fator_relogio <= 0:
        return json_response({"erro": "Fator de simulação inválido"}, 400)

    arquivo_raw = corpo.get("arquivo")
    if arquivo_raw is not None and str(arquivo_raw).strip() != "":
        arquivo = _validar_caminho_planilha(arquivo_raw, cfg, permitir_fixtures=True)
        if not arquivo:
            return json_response({"erro": "Caminho de arquivo inválido ou não permitido"}, 400)
    else:
        planilhas = listar_planilhas_disponiveis(cfg)
        validas = [p for p in planilhas if p.get("valido")]
        escolhida = validas[0]["caminho"] if validas else (planilhas[0]["caminho"] if planilhas else None)
        if not escolhida:
            fixtures_dir = os.path.join(BASE_DIR, "tests", "fixtures")
            if os.path.isdir(fixtures_dir):
                fixtures = sorted(glob.glob(os.path.join(fixtures_dir, "*.xlsx")))
                if fixtures:
                    escolhida = fixtures[0]
        arquivo = _validar_caminho_planilha(escolhida, cfg, permitir_fixtures=True) if escolhida else None
        if not arquivo:
            return json_response({"erro": "Nenhuma planilha encontrada para teste"}, 400)

    set_modo_teste(True)
    init_db(modo_teste=True)
    ativar_simulacao(fator=fator_relogio)

    try:
        with closing(get_db(modo_teste=True)) as conn:
            orig_lat, orig_lon = obter_base_retorno_coords(cfg)
            with _SIM_LOCK:
                _POSICAO_SIMULADA = {"lat": orig_lat, "lon": orig_lon}

            res = importar_planilha_para_db(arquivo, conn, cfg, regiao_id=regiao_id)
            at_id = res["at_id"]
            limpar_undo()

            conn.execute(
                "UPDATE rotas SET modo_teste = 1, arquivo_origem = ? WHERE at_id = ?",
                (os.path.basename(arquivo), at_id),
            )
            conn.commit()
            _finalizar_importacao_e_otimizar(conn, cfg, at_id, regiao_id, orig_lat, orig_lon)

            # Dá largada para entrar em EM_ROTA e inicia o cronômetro no Modo de Teste para simular ritmo/ETA
            dar_largada(conn, at_id)
            iniciar_cronometro(conn, at_id)

            return json_response(obter_estado_completo(conn, cfg))
    except PlanilhaValidationError as e:
        desativar_simulacao()
        descartar_banco_teste()
        limpar_undo()
        set_modo_teste(False)
        with _SIM_LOCK:
            _POSICAO_SIMULADA = None
        return json_response({"erro": str(e)}, 400)
    except Exception as e:
        log_erro("TESTE", "Erro ao iniciar modo de teste", e)
        desativar_simulacao()
        descartar_banco_teste()
        limpar_undo()
        set_modo_teste(False)
        with _SIM_LOCK:
            _POSICAO_SIMULADA = None
        return json_response({"erro": "Erro ao iniciar modo de teste"}, 500)


@app.route("/api/teste/sair", method="POST")
def api_teste_sair():
    global _POSICAO_SIMULADA
    desativar_simulacao()
    descartar_banco_teste()
    limpar_undo()
    set_modo_teste(False)
    with _SIM_LOCK:
        _POSICAO_SIMULADA = None

    cfg = carregar_config()
    with closing(get_db(modo_teste=False)) as conn:
        return json_response(obter_estado_completo(conn, cfg))


@app.route("/api/teste/posicao", method="POST")
def api_teste_posicao():
    global _POSICAO_SIMULADA
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    lat = corpo.get("lat")
    lon = corpo.get("lon")
    if lat is not None or lon is not None:
        coords = _validar_coordenadas(lat, lon)
        if not coords:
            return json_response({"erro": "Coordenadas inválidas"}, 400)
        with _SIM_LOCK:
            _POSICAO_SIMULADA = {"lat": coords[0], "lon": coords[1]}
            pos_copia = dict(_POSICAO_SIMULADA)
    else:
        with _SIM_LOCK:
            pos_copia = dict(_POSICAO_SIMULADA) if _POSICAO_SIMULADA else None
    return json_response({"posicao": pos_copia})


@app.route("/api/teste/relogio", method="POST")
def api_teste_relogio():
    corpo, erro = _obter_corpo_json()
    if erro is not None:
        return erro
    fator_raw = corpo.get("fator", 1.0)
    if isinstance(fator_raw, bool):
        return json_response({"erro": "Fator de simulação inválido"}, 400)
    try:
        fator = float(fator_raw)
    except (TypeError, ValueError):
        return json_response({"erro": "Fator de simulação inválido"}, 400)
    if not math.isfinite(fator) or fator <= 0:
        return json_response({"erro": "Fator de simulação inválido"}, 400)
    ativar_simulacao(fator=fator)
    return json_response({"fator": get_fator(), "horario": agora_iso()})


class ThreadedWSGIServerAdapter(ServerAdapter):
    """Adaptador WSGI multithread nativo da biblioteca padrão (socketserver + wsgiref)."""
    def run(self, handler):
        from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server
        import socketserver

        class ThreadedWSGIServer(socketserver.ThreadingMixIn, WSGIServer):
            daemon_threads = True

        class CustomHandler(WSGIRequestHandler):
            def log_message(self, format, *args):
                msg = format % args
                # Não polui o terminal com 304 de polling sem alterações
                if "/api/estado" in msg and " 304 " in msg:
                    return
                hora = datetime.now().strftime("%H:%M:%S")
                sys.stdout.write(f"[{hora}] [HTTP] {self.address_string()} - {msg}\n")
                sys.stdout.flush()

        server = make_server(self.host, self.port, handler, server_class=ThreadedWSGIServer, handler_class=CustomHandler)
        server.serve_forever()


def iniciar_servidor(lan: Optional[bool] = None):
    """Inicializa o banco de dados e roda o servidor multithread nativo com logs em tempo real."""
    cfg = carregar_config()
    lan_ativo = lan if lan is not None else ("--lan" in sys.argv[1:])
    servidor_cfg = cfg.get("servidor") or {}
    host = "0.0.0.0" if lan_ativo else str(servidor_cfg.get("host", "127.0.0.1"))
    porta = int(servidor_cfg.get("porta", 8090))

    init_db(modo_teste=False)

    print(f"==================================================")
    print(f"  Roteirizador Shopee (Offline-First / PWA)")
    print(f"  Servidor iniciado em http://{host}:{porta}")
    print(f"  Acesso local: http://localhost:{porta}")
    if host == "0.0.0.0":
        log_info("AVISO", "Servidor exposto na rede local (0.0.0.0). Use apenas em Wi-Fi/hotspot confiável.")
        if not servidor_cfg.get("api_token"):
            log_info("AVISO", "Nenhum 'api_token' configurado em config.json; recomenda-se configurar em redes compartilhadas.")
        for ip in obter_ips_locais():
            if ip != "127.0.0.1":
                print(f"  Acesso celular 2: http://{ip}:{porta}")
    else:
        print(f"  Modo local apenas ({host}). Use --lan para expor na rede local.")
    print(f"  Modo multithread ativo com logs de depuração")
    print(f"==================================================")

    app.run(host=host, port=porta, server=ThreadedWSGIServerAdapter, quiet=True)
