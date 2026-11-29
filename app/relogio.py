"""
Módulo de abstração temporal.
Permite alternar entre o relógio real do sistema e o relógio simulado acelerado (para o Modo de Teste).
"""

from datetime import datetime, timezone, timedelta
import time

_simulando = False
_inicio_real = None
_inicio_simulado = None
_fator_aceleracao = 1.0


def agora() -> datetime:
    """
    Retorna o horário atual (real ou projetado pela simulação).
    """
    global _simulando, _inicio_real, _inicio_simulado, _fator_aceleracao
    if not _simulando or _inicio_real is None or _inicio_simulado is None:
        return datetime.now()

    tempo_decorrido_real = time.time() - _inicio_real
    tempo_projetado = tempo_decorrido_real * _fator_aceleracao
    return _inicio_simulado + timedelta(seconds=tempo_projetado)


def agora_iso() -> str:
    """Retorna o horário atual em formato ISO-8601 (YYYY-MM-DDTHH:MM:SS)."""
    return agora().strftime("%Y-%m-%dT%H:%M:%S")


def ativar_simulacao(fator: float = 1.0, horario_inicial: datetime | None = None):
    """Ativa o relógio simulado com um fator multiplicador (1x, 10x, 60x)."""
    global _simulando, _inicio_real, _inicio_simulado, _fator_aceleracao
    _simulando = True
    _inicio_real = time.time()
    _inicio_simulado = horario_inicial or datetime.now()
    _fator_aceleracao = max(0.1, float(fator))


def desativar_simulacao():
    """Desativa o modo simulado e retorna ao relógio real."""
    global _simulando, _inicio_real, _inicio_simulado, _fator_aceleracao
    _simulando = False
    _inicio_real = None
    _inicio_simulado = None
    _fator_aceleracao = 1.0


def is_simulando() -> bool:
    """Indica se o relógio está em modo de simulação."""
    return _simulando


def get_fator() -> float:
    """Retorna o fator de aceleração atual."""
    return _fator_aceleracao
