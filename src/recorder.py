"""
Gravação dos frames dos buffers em arquivos .mp4 (um por câmera) e
registro do evento em CSV.

CSV: UM ARQUIVO POR EVENTO (metricas/evento_<timestamp>.csv), com uma
linha por câmera. Ele só é criado quando um evento acontece — não existe
mais CSV gravado de 1 em 1 segundo. Como o nome carrega o timestamp do
evento, a limpeza (limpeza.py) apaga o CSV junto com os vídeos dele.

CODEC DO .mp4
-------------
Padrão: H.264 (yuv420p) via `ffmpeg` externo, recebendo os frames por
pipe. Toca em qualquer player/celular/e-mail e fica bem menor que o
formato anterior. O `mp4v` do OpenCV (MPEG-4 parte 2) é o fallback, usado
só se o binário `ffmpeg` não existir. Ver config.VIDEO_CODEC.
"""

import csv
import os
import shutil
import subprocess
import threading
import time

import cv2

from . import config
from .email_sender import enviar_email_videos
from .limpeza import limpar_videos_antigos
from .metrics import coletar_metricas, iniciar_medicao_cpu

CABECALHO_CSV = [
    "timestamp_evento",
    "camera",
    "arquivo",
    "qtd_frames",
    "duracao_video_s",
    "latencia_gravacao_s",
    "frames_perdidos_estimado",
    "fps_gravacao",
    "cpu_percent_durante_gravacao",
    "ram_mb",
    "ram_percent",
]


def caminho_csv_evento(timestamp_evento):
    return os.path.join(config.PASTA_METRICAS, f"evento_{timestamp_evento}.csv")


def registrar_evento_csv(caminho_csv, linha):
    """Acrescenta uma linha; cria o arquivo (com cabeçalho) se ainda não existir."""
    novo = not os.path.exists(caminho_csv)
    with open(caminho_csv, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if novo:
            writer.writerow(CABECALHO_CSV)
        writer.writerow(linha)


def calcular_fps_gravacao(tempos, fps_max):
    """
    FPS REAL com que os frames entraram no buffer.

    Se o loop principal não aguenta o FPS alvo (CPU saturada), entram
    menos frames por segundo do que `fps_max`. Gravar esse buffer com
    `fps_max` faria o vídeo tocar ACELERADO (ex.: 19 fps reais gravados
    como 30 fps -> 1,6x mais rápido). Usando o ritmo medido, o vídeo
    dura o tempo real que foi capturado.
    """
    if len(tempos) < 2:
        return float(fps_max)

    intervalo = tempos[-1] - tempos[0]
    if intervalo <= 0:
        return float(fps_max)

    fps = (len(tempos) - 1) / intervalo
    return max(1.0, min(float(fps_max), fps))


# ---------------------------------------------------------------------
# Escritores de vídeo (mesma interface: write(frame) / release())
# ---------------------------------------------------------------------

class _EscritorFFmpeg:
    """Codifica H.264 via `ffmpeg` externo (frames BGR crus pelo stdin)."""

    def __init__(self, caminho, fps, largura, altura):
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{largura}x{altura}", "-r", f"{fps:.3f}", "-i", "-",
            "-an",
            "-c:v", "libx264", "-preset", config.VIDEO_PRESET,
            "-crf", str(config.VIDEO_CRF),
            "-pix_fmt", "yuv420p",
            # moov no começo do arquivo: abre/pré-visualiza sem baixar tudo.
            "-movflags", "+faststart",
            caminho,
        ]
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.erro = None

    def isOpened(self):
        return self._proc.poll() is None

    def write(self, frame):
        try:
            self._proc.stdin.write(frame.tobytes())
        except (BrokenPipeError, OSError):
            self.erro = self._ler_stderr()
            raise

    def _ler_stderr(self):
        try:
            return self._proc.stderr.read().decode("utf-8", "replace").strip()
        except Exception:
            return ""

    def release(self):
        try:
            self._proc.stdin.close()
        except Exception:
            pass
        try:
            self._proc.wait(timeout=120)
        except subprocess.TimeoutExpired:
            self._proc.kill()
        if self._proc.returncode not in (0, None) and not self.erro:
            self.erro = self._ler_stderr()


def _abrir_escritor(caminho, fps, logger, nome_camera):
    """Retorna (escritor, codec_usado) ou (None, None)."""
    l, a = config.FRAME_WIDTH, config.FRAME_HEIGHT

    if config.VIDEO_CODEC == "h264":
        if shutil.which("ffmpeg"):
            escritor = _EscritorFFmpeg(caminho, fps, l, a)
            time.sleep(0.2)  # dá tempo de o ffmpeg falhar cedo (ex.: sem libx264)
            if escritor.isOpened():
                return escritor, "h264"
            logger.warning("[%s] ffmpeg não iniciou (%s) — usando mp4v.", nome_camera, escritor._ler_stderr())
        else:
            logger.warning("[%s] 'ffmpeg' não encontrado no PATH — usando mp4v. "
                           "Instale com: sudo apt install ffmpeg", nome_camera)

    out = cv2.VideoWriter(caminho, cv2.VideoWriter_fourcc(*"mp4v"), fps, (l, a))
    if out.isOpened():
        return out, "mp4v"
    return None, None


def _gravar_video(itens, nome_camera, timestamp_evento, caminho_csv, frames_perdidos, logger):
    """
    Grava o .mp4 de UMA câmera. `itens` é a lista [(t_amostra, frame), ...]
    do buffer. Retorna o caminho do arquivo ou None se falhou.
    """
    if not itens:
        logger.warning("[%s] Buffer vazio — nada para gravar.", nome_camera)
        return None

    inicio = time.time()
    iniciar_medicao_cpu()

    tempos = [t for t, _ in itens]
    fps_video = calcular_fps_gravacao(tempos, config.FPS)

    nome_arquivo = f"video_{timestamp_evento}_{nome_camera}.mp4"
    caminho_arquivo = os.path.join(config.PASTA_VIDEOS, nome_arquivo)

    out, codec = _abrir_escritor(caminho_arquivo, fps_video, logger, nome_camera)
    if out is None:
        logger.error("[%s] Não foi possível iniciar o gravador de vídeo para %s.", nome_camera, nome_arquivo)
        return None

    logger.info("[%s] Gravando %s frames em %s (%.1f fps, %s)...",
                nome_camera, len(itens), nome_arquivo, fps_video, codec)

    comprimido = config.BUFFER_JPEG_QUALIDADE > 0
    gravados = 0

    try:
        for indice, (_, frame) in enumerate(itens):
            if comprimido:
                # No buffer o frame está em JPEG (ver main.py); decodifica
                # um por vez para não estourar a memória aqui.
                frame = cv2.imdecode(frame, cv2.IMREAD_COLOR)
                if frame is None:
                    continue

            out.write(frame)
            gravados += 1

            # Cede o GIL de vez em quando para as threads de captura rodarem.
            if indice % 30 == 0:
                time.sleep(0)
    except (BrokenPipeError, OSError):
        logger.error("[%s] O ffmpeg encerrou durante a gravação: %s",
                     nome_camera, getattr(out, "erro", "") or "sem detalhes")
    finally:
        out.release()

    erro = getattr(out, "erro", None)
    if erro:
        logger.error("[%s] ffmpeg reportou erro ao gravar %s: %s", nome_camera, nome_arquivo, erro)

    if gravados == 0:
        # Não deixa um arquivo vazio/quebrado e não registra evento falso.
        try:
            os.remove(caminho_arquivo)
        except OSError:
            pass
        return None

    latencia = time.time() - inicio
    duracao_video = gravados / fps_video if fps_video > 0 else 0
    metricas = coletar_metricas()

    registrar_evento_csv(
        caminho_csv,
        [
            timestamp_evento,
            nome_camera,
            nome_arquivo,
            gravados,
            round(duracao_video, 3),
            round(latencia, 3),
            frames_perdidos,
            round(fps_video, 2),
            metricas["cpu_percent"],
            metricas["ram_mb"],
            metricas["ram_percent"],
        ],
    )

    logger.info(
        "[%s] Vídeo salvo: %s | frames=%s | duração=%.2fs | latência=%.3fs | CPU=%.1f%% | RAM=%.1f MB",
        nome_camera, caminho_arquivo, gravados, duracao_video, latencia,
        metricas["cpu_percent"], metricas["ram_mb"],
    )

    return caminho_arquivo


def salvar_videos(frames_por_camera, timestamp_evento, perdidos_por_camera, logger):
    """
    Salva um .mp4 por câmera (todos com o MESMO timestamp_evento, já que
    os snapshots foram tirados no mesmo instante), registra o evento em
    metricas/evento_<timestamp>.csv e depois dispara UM único e-mail com
    todos os vídeos.

    frames_por_camera:   {camera_id: [(t_amostra, frame), ...]}
    perdidos_por_camera: {camera_id: int}  (frames repetidos DESTE evento)

    A gravação é sequencial (uma câmera por vez) de propósito: codificar
    dois .mp4 em paralelo sobrecarrega a CPU.
    """
    caminhos = []
    caminho_csv = caminho_csv_evento(timestamp_evento)

    for camera_id, itens in frames_por_camera.items():
        caminho = _gravar_video(
            itens,
            f"cam{camera_id}",
            timestamp_evento,
            caminho_csv,
            perdidos_por_camera.get(camera_id, 0),
            logger,
        )
        if caminho:
            caminhos.append(caminho)

    if not caminhos:
        return []

    # E-mail e limpeza são I/O (rede/disco) e só rodam depois dos vídeos
    # já estarem salvos; se falharem, a gravação em si não é afetada.
    threading.Thread(
        target=_pos_processamento,
        args=(caminhos, timestamp_evento, logger),
        daemon=True,
    ).start()

    return caminhos


def _pos_processamento(caminhos, timestamp_evento, logger):
    try:
        enviar_email_videos(caminhos, timestamp_evento, logger)
    except Exception as erro:
        logger.warning("Erro inesperado no envio de e-mail: %s", erro)
    try:
        limpar_videos_antigos(logger)
    except Exception as erro:
        logger.warning("Erro inesperado na limpeza de arquivos: %s", erro)
