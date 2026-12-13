"""
Limpeza automática de arquivos antigos (retenção em disco/pen drive).

Chamada depois de cada gravação. Apaga, com mais de RETENCAO_DIAS dias:

  * vídeos  -> PASTA_VIDEOS   / video_*.mp4
  * CSVs    -> PASTA_METRICAS / evento_*.csv

Os dois seguem a MESMA regra, então o CSV de um evento some junto com
os vídeos dele (cada evento tem 1 CSV com 1 linha por câmera; ver
recorder.py). CSVs do formato antigo (sistema_*.csv e eventos_*.csv, que
o sistema gerava antes) também entram na limpeza, para não ficarem
órfãos para sempre.

Usa a data de MODIFICAÇÃO do arquivo (os.path.getmtime), não o nome —
assim continua funcionando mesmo se o padrão de nome mudar no futuro.

Exemplo com RETENCAO_DIAS=2: hoje é dia 16/09 -> arquivos do dia 14/09
(e anteriores) são apagados; dos dias 15 e 16 são mantidos.
"""

import os
from datetime import datetime

from . import config

# (pasta, prefixo, sufixo). Só mexe em arquivos gerados por este
# sistema: sem esse filtro, uma pasta configurada errado apagaria
# qualquer arquivo velho que estivesse nela.
def _alvos():
    return (
        (config.PASTA_VIDEOS, "video_", ".mp4"),
        (config.PASTA_METRICAS, "evento_", ".csv"),
        (config.PASTA_METRICAS, "eventos_", ".csv"),   # formato antigo
        (config.PASTA_METRICAS, "sistema_", ".csv"),   # formato antigo
    )


def limpar_videos_antigos(logger):
    """Apaga vídeos E CSVs antigos. (Nome mantido por compatibilidade.)"""
    agora = datetime.now()
    removidos = {"vídeo": 0, "CSV": 0}

    for pasta, prefixo, sufixo in _alvos():
        try:
            arquivos = os.listdir(pasta)
        except FileNotFoundError:
            continue

        tipo = "vídeo" if sufixo == ".mp4" else "CSV"

        for nome_arquivo in arquivos:
            if not (nome_arquivo.startswith(prefixo) and nome_arquivo.endswith(sufixo)):
                continue

            caminho = os.path.join(pasta, nome_arquivo)
            if not os.path.isfile(caminho):
                continue

            data_arquivo = datetime.fromtimestamp(os.path.getmtime(caminho))
            idade_dias = (agora.date() - data_arquivo.date()).days

            if idade_dias < config.RETENCAO_DIAS:
                continue

            try:
                os.remove(caminho)
                removidos[tipo] += 1
                logger.info(
                    "%s antigo removido (retenção de %s dias, %s dia(s) de idade): %s",
                    tipo.capitalize(), config.RETENCAO_DIAS, idade_dias, nome_arquivo,
                )
            except OSError as erro:
                logger.warning("Não foi possível remover %s: %s", nome_arquivo, erro)

    if any(removidos.values()):
        logger.info(
            "Limpeza concluída: %s vídeo(s) e %s CSV(s) antigo(s) removido(s).",
            removidos["vídeo"], removidos["CSV"],
        )
