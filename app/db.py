"""
Módulo de banco de dados SQLite local.
Gerencia esquema, conexões e isolamento completo entre banco de produção e banco de testes.
"""

import os
import sqlite3
import threading
from typing import Optional

_MODO_TESTE_GLOBAL = False
_DB_INIT_LOCK = threading.Lock()


def set_modo_teste(ativo: bool):
    """Alterna globalmente o direcionamento de banco para o modo de teste."""
    global _MODO_TESTE_GLOBAL
    _MODO_TESTE_GLOBAL = ativo


def is_modo_teste() -> bool:
    """Verifica se está em modo de teste."""
    return _MODO_TESTE_GLOBAL


def get_caminho_banco(modo_teste: Optional[bool] = None) -> str:
    """
    Retorna o caminho do banco de dados apropriado.
    Em modo de teste, usa sempre rotas_teste.db.
    Em produção, usa a variável ROTAS_DB ou dev.db.
    """
    teste = _MODO_TESTE_GLOBAL if modo_teste is None else modo_teste
    if teste:
        diretorio_base = os.path.dirname(os.environ.get("ROTAS_DB", "dev.db")) or "."
        return os.path.join(diretorio_base, "rotas_teste.db")

    caminho = os.environ.get("ROTAS_DB", "dev.db")
    # Expande ~ caso exista
    caminho = os.path.expanduser(caminho)
    # Garante que o diretório pai existe
    pai = os.path.dirname(caminho)
    if pai:
        os.makedirs(pai, exist_ok=True)
    return caminho


_DBS_INITIALIZED = set()


def _criar_tabelas(conn: sqlite3.Connection):
    """Executa a criação de tabelas diretamente na conexão."""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS rotas (
        at_id TEXT PRIMARY KEY,
        data TEXT NOT NULL,
        fase TEXT NOT NULL DEFAULT 'SEM_ROTA',
        importado_em TEXT,
        inicio_em TEXT,
        finalizado_em TEXT,
        base_lat REAL,
        base_lon REAL,
        regiao TEXT DEFAULT 'lago-sul',
        versao INTEGER DEFAULT 1,
        arquivo_origem TEXT,
        modo_teste INTEGER DEFAULT 0,
        trajeto_json TEXT,
        priorizar_comercios INTEGER DEFAULT 1,
        cronometro_ativo INTEGER DEFAULT 0,
        cronometro_inicio_em TEXT,
        cronometro_ultimo_play_em TEXT,
        tempo_ativo_acumulado_s REAL DEFAULT 0,
        pausado_em TEXT,
        tempo_pausa_segundos REAL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS paradas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at_id TEXT NOT NULL,
        ordem INTEGER NOT NULL,
        lat REAL NOT NULL,
        lon REAL NOT NULL,
        endereco TEXT NOT NULL,
        quadra TEXT,
        is_comercio INTEGER DEFAULT 0,
        fecha_as TEXT,
        travada INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pendente',
        concluida_em TEXT,
        seq_shopee TEXT,
        stop_shopee TEXT,
        motivo_insucesso TEXT,
        fora_da_area INTEGER DEFAULT 0,
        suspeito INTEGER DEFAULT 0,
        alerta_inconsistencia TEXT,
        distancia_metros REAL DEFAULT 0,
        duracao_segundos REAL DEFAULT 0,
        horario_previsto TEXT,
        FOREIGN KEY(at_id) REFERENCES rotas(at_id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS pacotes (
        spx_tn TEXT PRIMARY KEY,
        at_id TEXT NOT NULL,
        parada_id INTEGER NOT NULL,
        endereco_original TEXT NOT NULL,
        bairro TEXT,
        cidade TEXT,
        cep TEXT,
        stop_shopee TEXT,
        status TEXT DEFAULT 'pendente',
        motivo_insucesso TEXT,
        suspeito INTEGER DEFAULT 0,
        alerta_inconsistencia TEXT,
        atualizado_em TEXT,
        FOREIGN KEY(parada_id) REFERENCES paradas(id) ON DELETE CASCADE,
        FOREIGN KEY(at_id) REFERENCES rotas(at_id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS comercios_conhecidos (
        chave TEXT PRIMARY KEY,
        endereco TEXT,
        is_comercio INTEGER DEFAULT 1,
        data_registro TEXT
    );

    CREATE TABLE IF NOT EXISTS historico_paradas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at_id TEXT,
        tipo TEXT,
        duracao_segundos REAL,
        distancia_metros REAL,
        data_registro TEXT
    );

    CREATE TABLE IF NOT EXISTS estado_app (
        chave TEXT PRIMARY KEY,
        valor TEXT
    );

    CREATE TABLE IF NOT EXISTS matriz_cache (
        at_id TEXT NOT NULL,
        origem_id INTEGER NOT NULL,
        destino_id INTEGER NOT NULL,
        distancia_m REAL NOT NULL,
        tempo_s REAL NOT NULL,
        PRIMARY KEY (at_id, origem_id, destino_id)
    );

    CREATE TABLE IF NOT EXISTS enderecos_corrigidos (
        chave_endereco TEXT PRIMARY KEY,
        endereco_exemplo TEXT,
        lat REAL NOT NULL,
        lon REAL NOT NULL,
        atualizado_em TEXT
    );

    CREATE INDEX IF NOT EXISTS idx_paradas_at_id ON paradas(at_id);
    CREATE INDEX IF NOT EXISTS idx_paradas_ordem ON paradas(at_id, ordem);
    CREATE INDEX IF NOT EXISTS idx_pacotes_parada_id ON pacotes(parada_id);
    CREATE INDEX IF NOT EXISTS idx_pacotes_at_id ON pacotes(at_id);
    """)
    conn.commit()
    _migrar_colunas(conn)


def _migrar_colunas(conn: sqlite3.Connection):
    """Garante que colunas adicionadas em novas versões existam mesmo em bancos legados."""
    try:
        # Colunas em paradas
        cols_p = {r["name"] for r in conn.execute("PRAGMA table_info(paradas);").fetchall()}
        if "suspeito" not in cols_p:
            conn.execute("ALTER TABLE paradas ADD COLUMN suspeito INTEGER DEFAULT 0;")
        if "alerta_inconsistencia" not in cols_p:
            conn.execute("ALTER TABLE paradas ADD COLUMN alerta_inconsistencia TEXT;")
        if "stop_shopee" not in cols_p:
            conn.execute("ALTER TABLE paradas ADD COLUMN stop_shopee TEXT;")

        # Colunas em pacotes
        cols_pct = {r["name"] for r in conn.execute("PRAGMA table_info(pacotes);").fetchall()}
        if "suspeito" not in cols_pct:
            conn.execute("ALTER TABLE pacotes ADD COLUMN suspeito INTEGER DEFAULT 0;")
        if "alerta_inconsistencia" not in cols_pct:
            conn.execute("ALTER TABLE pacotes ADD COLUMN alerta_inconsistencia TEXT;")
        if "stop_shopee" not in cols_pct:
            conn.execute("ALTER TABLE pacotes ADD COLUMN stop_shopee TEXT;")

        # Colunas em rotas
        cols_r = {r["name"] for r in conn.execute("PRAGMA table_info(rotas);").fetchall()}
        if "modo_teste" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN modo_teste INTEGER DEFAULT 0;")
        if "trajeto_json" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN trajeto_json TEXT;")
        if "priorizar_comercios" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN priorizar_comercios INTEGER DEFAULT 1;")
        if "cronometro_ativo" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN cronometro_ativo INTEGER DEFAULT 0;")
        if "cronometro_inicio_em" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN cronometro_inicio_em TEXT;")
        if "cronometro_ultimo_play_em" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN cronometro_ultimo_play_em TEXT;")
        if "tempo_ativo_acumulado_s" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN tempo_ativo_acumulado_s REAL DEFAULT 0;")
        if "pausado_em" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN pausado_em TEXT;")
        if "tempo_pausa_segundos" not in cols_r:
            conn.execute("ALTER TABLE rotas ADD COLUMN tempo_pausa_segundos REAL DEFAULT 0;")

        conn.commit()
    except Exception as e:
        print(f"Aviso de migração de colunas: {e}")



def get_db(modo_teste: Optional[bool] = None) -> sqlite3.Connection:
    """
    Retorna uma conexão ativa com o banco SQLite.
    Garante inicialização das tabelas na primeira chamada.
    """
    caminho = get_caminho_banco(modo_teste)
    caminho_abs = os.path.abspath(caminho)
    precisa_init = (not os.path.exists(caminho)) or (os.path.getsize(caminho) == 0)

    conn = sqlite3.connect(caminho, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
    except Exception:
        pass

    with _DB_INIT_LOCK:
        if precisa_init or caminho_abs not in _DBS_INITIALIZED:
            _DBS_INITIALIZED.add(caminho_abs)
            _criar_tabelas(conn)

    return conn


def init_db(modo_teste: Optional[bool] = None):
    """Garante explicitamente a inicialização do banco."""
    conn = get_db(modo_teste)
    try:
        with _DB_INIT_LOCK:
            _DBS_INITIALIZED.add(os.path.abspath(get_caminho_banco(modo_teste)))
            _criar_tabelas(conn)
    finally:
        conn.close()


def descartar_banco_teste():
    """
    Remove o banco rotas_teste.db completamente ao encerrar a simulação.
    """
    caminho = get_caminho_banco(modo_teste=True)
    with _DB_INIT_LOCK:
        _DBS_INITIALIZED.discard(os.path.abspath(caminho))
    for sufixo in ["", "-wal", "-shm"]:
        f = caminho + sufixo
        if os.path.exists(f):
            try:
                os.remove(f)
            except Exception:
                pass
