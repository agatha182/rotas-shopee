"""
Utilitarios compartilhados pelos testes: configuracao sintetica isolada,
diretorios temporarios para banco/relatorios e cliente WSGI.
"""

import json
import os
import tempfile
from io import BytesIO
from typing import Any, Dict, Optional, Tuple
from wsgiref.util import setup_testing_defaults

BASE_GENERICA_LAT = -15.836000
BASE_GENERICA_LON = -47.870000
BASE_GENERICA_NOME = "Base de Saída"

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
FIXTURES_DIR = os.path.join(TESTS_DIR, "fixtures")


def fixture_path(nome_arquivo: str) -> str:
    """Retorna o caminho absoluto para uma planilha sintetica em tests/fixtures/."""
    return os.path.join(FIXTURES_DIR, nome_arquivo)


def criar_config_teste(
    pasta_relatorios: str,
    pasta_planilhas: Optional[str] = None,
    pasta_romaneio: Optional[str] = None,
) -> Dict[str, Any]:
    """Cria um dicionario de configuracao autonomo sem depender de config.json."""
    return {
        "servidor": {
            "host": "127.0.0.1",
            "porta": 8090,
        },
        "caminhos": {
            "pasta_romaneio": pasta_romaneio or FIXTURES_DIR,
            "pasta_planilhas": pasta_planilhas or FIXTURES_DIR,
            "pasta_relatorios": pasta_relatorios,
            "banco_padrao": "dev.db",
        },
        "base_inicial": {
            "nome": BASE_GENERICA_NOME,
            "lat": BASE_GENERICA_LAT,
            "lon": BASE_GENERICA_LON,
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
                "centro": {
                    "lat": -15.836,
                    "lon": -47.855,
                },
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


def chamar_api(
    wsgi_app,
    method: str,
    path: str,
    payload: Any = None,
    headers: Optional[Dict[str, str]] = None,
    raw_body: Optional[bytes] = None,
    content_type: Optional[str] = None,
) -> Tuple[int, Any]:
    """Executa uma requisicao WSGI contra o app Bottle e retorna (status_code, body_decodificado)."""
    env: Dict[str, Any] = {}
    setup_testing_defaults(env)
    env["REQUEST_METHOD"] = method
    env["PATH_INFO"] = path

    if headers:
        for chave, valor in headers.items():
            chave_norm = chave.upper().replace("-", "_")
            if chave_norm == "CONTENT_TYPE":
                env["CONTENT_TYPE"] = valor
            elif chave_norm == "CONTENT_LENGTH":
                env["CONTENT_LENGTH"] = valor
            elif chave_norm == "HOST":
                env["HTTP_HOST"] = valor
            else:
                env[f"HTTP_{chave_norm}"] = valor

    if raw_body is not None:
        env["CONTENT_TYPE"] = content_type or env.get("CONTENT_TYPE", "application/octet-stream")
        env["CONTENT_LENGTH"] = str(len(raw_body))
        env["wsgi.input"] = BytesIO(raw_body)
    elif payload is not None:
        raw = json.dumps(payload).encode("utf-8")
        env["CONTENT_TYPE"] = content_type or "application/json"
        env["CONTENT_LENGTH"] = str(len(raw))
        env["wsgi.input"] = BytesIO(raw)

    status_holder: Dict[str, Any] = {}

    def start_response(status, resp_headers, exc_info=None):
        status_holder["status"] = status
        status_holder["headers"] = dict(resp_headers)

    body = b"".join(wsgi_app(env, start_response)).decode("utf-8")
    code = int(status_holder["status"].split()[0])
    if not body:
        return code, None
    try:
        return code, json.loads(body)
    except ValueError:
        return code, body


class AmbienteIsolado:
    """Gerencia diretorio temporario para banco de teste e relatorios."""

    def __init__(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="rotas_shopee_test_")
        self.root = self._tmpdir.name
        self.pasta_relatorios = os.path.join(self.root, "relatorios")
        self.pasta_planilhas = os.path.join(self.root, "planilhas")
        os.makedirs(self.pasta_relatorios, exist_ok=True)
        os.makedirs(self.pasta_planilhas, exist_ok=True)
        self._old_rotas_db = os.environ.get("ROTAS_DB")
        os.environ["ROTAS_DB"] = os.path.join(self.root, "dev.db")
        self.config = criar_config_teste(
            pasta_relatorios=self.pasta_relatorios,
            pasta_planilhas=self.pasta_planilhas,
        )

    def limpar(self):
        if self._old_rotas_db is None:
            os.environ.pop("ROTAS_DB", None)
        else:
            os.environ["ROTAS_DB"] = self._old_rotas_db
        self._tmpdir.cleanup()
