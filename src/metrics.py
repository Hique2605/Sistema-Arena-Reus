"""
Métricas do sistema, coletadas SOMENTE no momento do evento.

Antes existia uma thread que, a cada 1 s, escrevia uma linha no CSV de
sistema e uma linha no log. Isso foi removido: agora o sistema só mede
(CPU, RAM) quando um evento é gravado, e o resultado vai para o CSV
daquele evento (ver recorder.py).

CPU: `psutil.cpu_percent(interval=None)` devolve o uso médio desde a
chamada anterior. Por isso `iniciar_medicao_cpu()` é chamada no começo
da gravação e `coletar_metricas()` no fim: o valor representa a CPU
média DURANTE a gravação do evento (que é o que importa medir).
"""

import os

import psutil

_processo = psutil.Process(os.getpid())


def iniciar_medicao_cpu():
    """Marca o ponto de partida (a 1ª leitura do psutil sempre vale 0)."""
    psutil.cpu_percent(interval=None)


def coletar_metricas():
    """CPU média desde `iniciar_medicao_cpu()` e RAM do processo agora."""
    return {
        "cpu_percent": round(psutil.cpu_percent(interval=None), 1),
        "ram_mb": round(_processo.memory_info().rss / (1024 * 1024), 1),
        "ram_percent": round(_processo.memory_percent(), 2),
    }
