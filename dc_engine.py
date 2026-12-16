"""Motor de conversión y grabación para Dreamcast Movie Burner.

Convierte cualquier vídeo a Sofdec (SFD), lo empaqueta en una imagen .cdi
autoarrancable (SFD_Player + método data/data) y la graba en CD-R.

Herramientas usadas (carpeta tools/, procedentes de Video2DreamcastDisc 1.1.4
de Alex Free): ffmpeg, ffprobe, adxencd, legaladx, sfdmux, mkisofs, cdi4dc,
cdirip y cdrecord.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Callable, Optional

if getattr(sys, "frozen", False):          # ejecutable creado con PyInstaller
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
TOOLS_DIR = BASE_DIR / "tools"

TOOLS_ZIP_URL = (
    "https://github.com/alex-free/video2dreamcastdisc/releases/download/"
    "v1.1.4/video2dreamcastdisc-1.1.4-windows-x86.zip"
)
REQUIRED_TOOLS = [
    "ffmpeg.exe", "ffprobe.exe", "adxencd.exe", "legaladx.exe", "sfdmux.exe",
    "Sfdmux.dll", "mkisofs.exe", "cdi4dc.exe", "cdirip.exe", "cdrecord.exe",
    "cygwin1.dll", "IP.BIN", "sfd_player/1ST_READ.BIN",
]

# --- Parámetros del formato -------------------------------------------------
FRAME_W, FRAME_H = 352, 240          # máximo que admite SFD_Player
AUDIO_KBPS = 396.9                   # ADX estéreo 44,1 kHz
MUX_OVERHEAD = 1.03                  # sobrecarga del contenedor SFD (medida ~2,5 %)
MAX_VIDEO_KBPS = 2800                # por encima puede dar tirones
GOOD_VIDEO_KBPS = 1000               # mínimo recomendado
MIN_VIDEO_KBPS = 600                 # por debajo no lo permitimos
DISC_OVERLAP_S = 3.0                 # cada disco repite 3 s del final del anterior

MIB = 1024 * 1024
CD_TYPES = {
    "80 min / 700 MB (recomendado)": 650 * MIB,
    "74 min / 650 MB": 600 * MIB,
}

IMAGE_MODES = [
    "Bandas negras (recomendado)",
    "Llenar pantalla (recorta los lados)",
    "Estirar",
]

SPEEDS = {
    "Mínima (la más fiable)": 1,
    "4x": 4,
    "8x": 8,
    "16x": 16,
}

# Sonido de cine -> tele: las películas vienen mezcladas a -23..-27 LUFS con mucha
# diferencia entre diálogos y explosiones, y al pasar 5.1 a estéreo ffmpeg baja aún
# más el nivel. Se mezcla a estéreo con el canal central (diálogos) a nivel completo
# y los traseros (a menudo la música) solo 2 dB por debajo, y se normaliza a -16
# LUFS comprimiendo algo el rango (LRA 9). Medido con Terminator 2 (min 30-40):
# de -23 LUFS / LRA 17,9 a -15,6 LUFS / LRA 9,7.
# (clev/slev son ganancias lineales, NO dB: clev=0 silenciaría los diálogos)
AUDIO_FILTER = ("aresample=ocl=stereo:clev=1.0:slev=0.79,"
                "loudnorm=I=-16:LRA=9:TP=-2.5")   # el MP2 sube el pico ~1,5 dB

TEXT_SUB_CODECS ={"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
IMAGE_SUB_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}

CREATE_NO_WINDOW = 0x08000000


class Cancelled(Exception):
    pass


class EngineError(Exception):
    pass


# --- Utilidades --------------------------------------------------------------

def tool(name: str) -> str:
    p = TOOLS_DIR / name
    if p.exists():
        return str(p)
    if name in ("ffmpeg.exe", "ffprobe.exe"):
        found = shutil.which(name)
        if found:
            return found
    raise EngineError(f"Falta la herramienta {name} en la carpeta tools.")


def missing_tools() -> list[str]:
    return [t for t in REQUIRED_TOOLS if not (TOOLS_DIR / t).exists()]


def fmt_time(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def quality_label(video_kbps: float) -> str:
    if video_kbps >= 2400:
        return "excelente"
    if video_kbps >= 1800:
        return "muy buena"
    if video_kbps >= 1300:
        return "buena"
    if video_kbps >= GOOD_VIDEO_KBPS:
        return "aceptable"
    if video_kbps >= 800:
        return "justa"
    if video_kbps >= 450:
        return "baja"
    if video_kbps >= 200:
        return "muy baja"
    return "mínima"


def ascii_work_root() -> Path:
    """Carpeta de trabajo con ruta solo ASCII (las herramientas cygwin lo agradecen)."""
    candidates = [Path(tempfile.gettempdir()) / "dcmb_trabajo",
                  BASE_DIR / "_trabajo",
                  Path(os.environ.get("SystemDrive", "C:") + "\\") / "dcmb_trabajo"]
    for c in candidates:
        if str(c).isascii():
            return c
    return candidates[0]


# --- Análisis del vídeo ------------------------------------------------------

@dataclass
class Track:
    index: int          # índice absoluto del stream en el archivo
    codec: str
    label: str


@dataclass
class MediaInfo:
    path: Path
    duration: float
    width: int
    height: int
    dar: float
    fps: Fraction
    video_index: int
    audio: list[Track] = field(default_factory=list)
    subs: list[Track] = field(default_factory=list)

    def summary(self) -> str:
        return (f"Duración {fmt_time(self.duration)} · {self.width}×{self.height} · "
                f"{float(self.fps):.3g} fps · {len(self.audio)} pista(s) de audio · "
                f"{len(self.subs)} de subtítulos")


def _parse_ratio(text: Optional[str]) -> Optional[Fraction]:
    if not text or text in ("0:1", "0/0", "N/A"):
        return None
    try:
        a, b = re.split(r"[:/]", text)
        a, b = int(a), int(b)
        if a <= 0 or b <= 0:
            return None
        return Fraction(a, b)
    except (ValueError, ZeroDivisionError):
        return None


def probe(path: Path) -> MediaInfo:
    cmd = [tool("ffprobe.exe"), "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    r = subprocess.run(cmd, capture_output=True, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0:
        raise EngineError("No se pudo leer el vídeo:\n" + r.stderr.decode("utf-8", "replace"))
    data = json.loads(r.stdout.decode("utf-8", "replace"))
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise EngineError("El archivo no tiene pista de vídeo.")

    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise EngineError("No se pudo saber la duración del vídeo.")

    w, h = int(video["width"]), int(video["height"])
    dar = _parse_ratio(video.get("display_aspect_ratio"))
    if dar is None:
        sar = _parse_ratio(video.get("sample_aspect_ratio")) or Fraction(1)
        dar = Fraction(w, h) * sar
    fps = (_parse_ratio(video.get("avg_frame_rate"))
           or _parse_ratio(video.get("r_frame_rate")) or Fraction(24000, 1001))

    def label(s, n):
        tags = s.get("tags", {})
        parts = [f"{n}."]
        if tags.get("language"):
            parts.append(tags["language"])
        if tags.get("title"):
            parts.append(tags["title"])
        parts.append(f"({s.get('codec_name', '?')})")
        return " ".join(parts)

    audio, subs = [], []
    for s in streams:
        if s.get("codec_type") == "audio":
            audio.append(Track(s["index"], s.get("codec_name", ""), label(s, len(audio) + 1)))
        elif s.get("codec_type") == "subtitle":
            codec = s.get("codec_name", "")
            if codec in TEXT_SUB_CODECS or codec in IMAGE_SUB_CODECS:
                subs.append(Track(s["index"], codec, label(s, len(subs) + 1)))

    return MediaInfo(path, duration, w, h, float(dar), fps, video["index"], audio, subs)


# --- Planificación de discos -------------------------------------------------

def adx_kbps(rate: int, channels: int) -> float:
    """ADX guarda 32 muestras en 18 bytes por canal (4,5 bits por muestra)."""
    return rate * channels * 4.5 / 1000


@dataclass
class Smoothing:
    """Cómo preparar la imagen para que con pocos kbps salga suave y no en bloques.

    MPEG-1 con pocos bits no puede guardar el detalle fino y lo convierte en
    cuadraditos de 8x8. Si antes se quita ese detalle (menos resolución interna,
    menos ruido) y, cuando hace falta, se repiten fotogramas para que cada imagen
    distinta tenga más bits, la película se ve algo borrosa pero limpia.
    """
    scale: float = 1.0           # resolución interna (1 = completa)
    denoise: str = ""            # filtro hqdn3d de reducción de ruido
    fps_div: int = 1             # 2 = 1 de cada 2 fotogramas distintos (se repiten)
    gop: int = 12                # fotogramas entre imágenes completas
    buf_mult: float = 1.0        # búfer de vídeo, en segundos de bitrate


def smoothing_for(video_kbps: float, fps: float) -> Smoothing:
    """Ajustes según los kbits que tocan a cada fotograma (medido con una película real)."""
    per_frame = video_kbps / fps
    if per_frame >= 40:          # ~1000 kbps o más: igual que la versión 1
        return Smoothing()
    if per_frame >= 25:
        return Smoothing(0.85, "hqdn3d=2:1.5:3:2.25", 1, 18, 2)
    if per_frame >= 16:
        return Smoothing(0.7, "hqdn3d=3:2:4:3", 1, 24, 3)
    if per_frame >= 10:
        return Smoothing(0.55, "hqdn3d=4:3:6:4", 1, 36, 3)
    if per_frame >= 8:
        return Smoothing(0.5, "hqdn3d=5:3.5:7:5", 1, 36, 3)
    # Muy pocos bits: se repiten fotogramas hasta que cada imagen distinta
    # tenga al menos ~14 kbits (con menos salen bloques).
    div = next((d for d in (2, 3, 4) if video_kbps / (fps / d) >= 14), 4)
    return Smoothing(0.5 if div < 4 else 0.45, "hqdn3d=6:4:8:6", div, 48, 3)


@dataclass
class Plan:
    discs: int
    seg_seconds: float
    video_kbps: int
    est_bytes: int
    audio_rate: int = 44100
    audio_ch: int = 2
    smooth: Smoothing = field(default_factory=Smoothing)
    level: int = 0               # escalón de reducción (solo en «un solo CD»)
    fit: bool = False            # plan de «meter la película en un solo CD»
    fmt: str = "sfd"             # "sfd" (SFD_Player) o "mpg" (reproductor propio)
    mp2_kbps: int = 0            # bitrate del audio MP2 (solo "mpg")
    qkbps: int = 0               # kbps equivalentes para la etiqueta de calidad

    @property
    def audio_kbps(self) -> float:
        if self.fmt == "mpg":
            return self.mp2_kbps
        return adx_kbps(self.audio_rate, self.audio_ch)

    @property
    def quality(self) -> str:
        return quality_label(self.qkbps or self.video_kbps)

    def audio_text(self) -> str:
        ch = "estéreo" if self.audio_ch == 2 else "mono"
        khz = {44100: "44,1", 22050: "22", 16000: "16", 11025: "11"}.get(
            self.audio_rate, f"{self.audio_rate / 1000:g}")
        quality = {22050: " (calidad radio)", 16000: " (calidad radio AM)",
                   11025: " (calidad teléfono)"}
        return f"audio {ch} {khz} kHz{quality.get(self.audio_rate, '')}"

    def image_text(self) -> str:
        s = self.smooth
        parts = []
        if s.scale < 1:
            parts.append("imagen suavizada para que no se vean cuadraditos")
        if s.fps_div > 1:
            parts.append(f"menos fluida (1 de cada {s.fps_div} fotogramas)")
        return " · ".join(parts)

    def describe(self) -> str:
        if not self.fit:
            text = (f"{self.discs} disco(s) de ~{fmt_time(self.seg_seconds)} · vídeo a "
                    f"{self.video_kbps} kbps (calidad {self.quality}) · "
                    f"~{self.est_bytes / MIB:.0f} MB por disco")
            return text + (f" · {self.image_text()}" if self.image_text() else "")
        parts = [f"1 solo disco de {fmt_time(self.seg_seconds)}",
                 f"vídeo a {self.video_kbps} kbps (calidad {self.quality})",
                 self.audio_text()]
        if self.image_text():
            parts.append(self.image_text())
        parts.append(f"~{self.est_bytes / MIB:.0f} MB")
        return " · ".join(parts)


def plan_for(duration: float, discs: int, budget_bytes: int, fps: float = 24.0) -> Plan:
    seg = duration / discs + (DISC_OVERLAP_S if discs > 1 else 0)
    total_kbps = budget_bytes * 8 / 1000 / seg / MUX_OVERHEAD
    video = int(min(MAX_VIDEO_KBPS, total_kbps - AUDIO_KBPS))
    est = int((video + AUDIO_KBPS) * 1000 / 8 * seg * MUX_OVERHEAD)
    return Plan(discs, seg, video, est, smooth=smoothing_for(video, fps))


# --- «Meter la película en un solo CD» ----------------------------------------
# Escalones de reducción del audio, de menos a más. Se usa el primero en el que
# el vídeo se queda con al menos «mín. vídeo» kbps; la imagen se adapta sola a
# los kbps que queden (smoothing_for). Medido con una película real: con pocos
# kbps, repitiendo fotogramas y suavizando, sale borrosa pero sin bloques.
#             (Hz,    canales, mín. vídeo kbps)
FIT_LEVELS = [(44100, 2, 600),
              (44100, 1, 500),
              (22050, 1, 250),
              (16000, 1, 150),
              (11025, 1, 0)]
FIT_ABS_MIN_VIDEO = 60


def plan_fit(duration: float, budget_bytes: int, start_level: int = 0,
             scale: float = 1.0, fps: float = 24.0) -> Plan:
    """Plan para que toda la película quepa en un CD, bajando calidad si hace falta.

    scale < 1 reduce el bitrate (se usa al reintentar si el disco salió grande).
    """
    total_kbps = budget_bytes * 8 / 1000 / duration / MUX_OVERHEAD * scale
    for level in range(start_level, len(FIT_LEVELS)):
        rate, ch, min_video = FIT_LEVELS[level]
        audio = adx_kbps(rate, ch)
        video = int(min(MAX_VIDEO_KBPS, total_kbps - audio))
        if video >= max(min_video, FIT_ABS_MIN_VIDEO):
            est = int((video + audio) * 1000 / 8 * duration * MUX_OVERHEAD)
            return Plan(1, duration, video, est, rate, ch, smoothing_for(video, fps), level, True)
    max_h = budget_bytes * 8 / 1000 / MUX_OVERHEAD / (FIT_ABS_MIN_VIDEO + adx_kbps(11025, 1)) / 3600
    raise EngineError(f"La película es demasiado larga para un solo CD incluso con la calidad "
                      f"más baja (el límite es de unas {max_h:.0f} horas). Usa varios discos.")


def min_discs(duration: float, budget_bytes: int, fmt: str = "sfd", dar: float = 16 / 9) -> int:
    n = 1
    if fmt == "mpg":
        while plan_mpg(duration, n, budget_bytes, dar=dar).video_kbps < MPG_MIN_VIDEO_KBPS:
            n += 1
        return n
    while plan_for(duration, n, budget_bytes).video_kbps < MIN_VIDEO_KBPS:
        n += 1
    return n


def recommended_discs(duration: float, budget_bytes: int, fmt: str = "sfd",
                      dar: float = 16 / 9) -> int:
    n = 1
    if fmt == "mpg":
        while plan_mpg(duration, n, budget_bytes, dar=dar).video_kbps < MPG_GOOD_VIDEO_KBPS:
            n += 1
        return n
    while plan_for(duration, n, budget_bytes).video_kbps < GOOD_VIDEO_KBPS:
        n += 1
    return n


# --- Reproductor propio (DC Movie Player) -------------------------------------
# MPEG-1 + MP2 en un MPEG-PS normal, con índice .IDX para saltar, reproducido por
# nuestro 1ST_READ.BIN (tools/dcmp). La imagen se guarda sin bandas negras ni
# márgenes: el reproductor la coloca en pantalla según sus ajustes (4:3, 16:9,
# zoom, estirar, margen) y la proporción real va en DCMP.INI.
PLAYERS = [
    "Reproductor propio con menú (recomendado)",
    "SFD_Player clásico (sin menú)",
]
DCMP_DIR = "dcmp"                    # tools/dcmp/1ST_READ.BIN e IP.BIN
MPG_OVERHEAD = 1.03                  # cabeceras de pack/PES del MPEG-PS (~2 %)
MPG_MAX_VIDEO_KBPS = 1200            # más bitrate = más trabajo para la CPU (medido)
MPG_PEAK_KBPS = 1800                 # tope de los picos en escenas con mucho movimiento
MPG_GOOD_VIDEO_KBPS = 700            # a 320x176 equivale a ~1000 kbps a 352x240
MPG_MIN_VIDEO_KBPS = 400
MPG_FRAME_W, MPG_FRAME_H = 320, 240  # tamaño máximo (probado en consola real)
SFD_PIXELS = FRAME_W * FRAME_H
#                 (Hz,    canales, kbps MP2, mín. vídeo kbps)
MPG_AUDIO_LEVELS = [(44100, 2, 160, 500),     # medido en Flycast: igual de CPU que a 22 kHz
                    (32000, 2, 112, 350),     # aún con agudos (hasta 16 kHz)
                    (22050, 2, 96, 250),
                    (22050, 1, 64, 300),
                    (22050, 1, 48, 150),
                    (16000, 1, 32, 0)]
MPG_ABS_MIN_VIDEO = 60


def is_own_player(player: str) -> bool:
    return not player.startswith("SFD")


def make_plan(media: "MediaInfo", discs: int, budget_bytes: int, fit: bool, player: str) -> Plan:
    """Plan según el reproductor elegido (lanza EngineError si no cabe)."""
    if is_own_player(player):
        fps = float(player_fps(media.fps))
        if fit:
            return plan_mpg_fit(media.duration, budget_bytes, fps=fps, dar=media.dar)
        return plan_mpg(media.duration, discs, budget_bytes, fps, media.dar)
    fps = float(target_fps(media.fps))
    if fit:
        return plan_fit(media.duration, budget_bytes, fps=fps)
    return plan_for(media.duration, discs, budget_bytes, fps)


def disc_counts(media: "MediaInfo", budget_bytes: int, player: str) -> tuple[int, int]:
    """(mínimo, recomendado) de discos para ese reproductor."""
    fmt = "mpg" if is_own_player(player) else "sfd"
    return (min_discs(media.duration, budget_bytes, fmt, media.dar),
            recommended_discs(media.duration, budget_bytes, fmt, media.dar))


def mpg_frame(dar: float, canvas: bool = False) -> tuple[int, int]:
    """Tamaño del fotograma: 320 de ancho (o 240 de alto si es vertical), múltiplo
    de 16 y sin bandas. canvas=True: lienzo 320x240 (para incrustar subtítulos)."""
    if canvas:
        return MPG_FRAME_W, MPG_FRAME_H

    def r16(x: float, lo: int, hi: int) -> int:
        return max(lo, min(hi, int(round(x / 16)) * 16))
    if dar >= MPG_FRAME_W / MPG_FRAME_H:
        return MPG_FRAME_W, r16(MPG_FRAME_W / dar, 96, MPG_FRAME_H)
    return r16(MPG_FRAME_H * dar, 96, MPG_FRAME_W), MPG_FRAME_H


def player_fps(src: Fraction) -> Fraction:
    """Velocidad para el reproductor propio: 30 fps va justo de CPU, así que lo que
    pase de 25 se convierte a 23,976."""
    f = target_fps(src)
    return Fraction(24000, 1001) if float(f) > 25.5 else f


def _mpg_plan(seg: float, discs: int, total_kbps: float, level: int, dar: float, fps: float,
              fit: bool) -> Optional[Plan]:
    rate, ch, akbps, min_video = MPG_AUDIO_LEVELS[level]
    video = int(min(MPG_MAX_VIDEO_KBPS, total_kbps - akbps))
    if fit and video < max(min_video, MPG_ABS_MIN_VIDEO):
        return None
    w, h = mpg_frame(dar)
    equiv = video * SFD_PIXELS / (w * h)       # kbps equivalentes a un fotograma 352x240
    est = int((video + akbps) * 1000 / 8 * seg * MPG_OVERHEAD)
    return Plan(discs, seg, video, est, rate, ch, smoothing_for(min(equiv, 4000), fps), level, fit,
                fmt="mpg", mp2_kbps=akbps, qkbps=int(equiv))


def plan_mpg(duration: float, discs: int, budget_bytes: int, fps: float = 24.0,
             dar: float = 16 / 9) -> Plan:
    seg = duration / discs + (DISC_OVERLAP_S if discs > 1 else 0)
    total_kbps = budget_bytes * 8 / 1000 / seg / MPG_OVERHEAD
    return _mpg_plan(seg, discs, total_kbps, 0, dar, fps, False)


def plan_mpg_fit(duration: float, budget_bytes: int, start_level: int = 0, scale: float = 1.0,
                 fps: float = 24.0, dar: float = 16 / 9) -> Plan:
    total_kbps = budget_bytes * 8 / 1000 / duration / MPG_OVERHEAD * scale
    for level in range(start_level, len(MPG_AUDIO_LEVELS)):
        plan = _mpg_plan(duration, 1, total_kbps, level, dar, fps, True)
        if plan:
            return plan
    raise EngineError("La película es demasiado larga para un solo CD incluso con la calidad "
                      "más baja. Usa varios discos.")


# --- Ajustes de imagen -------------------------------------------------------

STANDARD_FPS = [Fraction(24000, 1001), Fraction(24), Fraction(25),
                Fraction(30000, 1001), Fraction(30)]


def target_fps(src: Fraction) -> Fraction:
    f = src
    while f > Fraction(61, 2):       # 50 -> 25, 59.94 -> 29.97, 120 -> 30...
        f = f / 2
    return min(STANDARD_FPS, key=lambda s: abs(float(s) - float(f)))


def even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


# SFD_Player solo muestra los 320 píxeles centrales de cada fila de 352 (píxel
# NTSC SIF de proporción 10:11): la zona visible es 320x240 con píxeles cuadrados
# y ocupa la pantalla 4:3 entera. Los 16 px de cada lado nunca se ven.
VISIBLE_W = 320
TV_MARGIN = 0.94   # deja ~3 % por lado para el sobrebarrido de las teles de tubo


def geometry_filters(dar: float, mode: str, tv_margin: bool = True,
                     soften: float = 1.0) -> tuple[list[str], list[str]]:
    """Devuelve (filtros hasta el lienzo visible, filtros hasta el fotograma 352x240).

    Entre ambos se pueden incrustar subtítulos, que así quedan dentro de la zona visible.
    """
    def off(total: int, size: int) -> int:     # desplazamiento par (croma 4:2:0)
        return (total - size) // 4 * 2

    k = TV_MARGIN if tv_margin else 1.0
    vw, vh = even(VISIBLE_W * k), even(FRAME_H * k)   # lienzo visible (píxeles cuadrados)
    canvas = vw / vh
    if mode.startswith("Estirar"):
        inner = [f"scale={vw}:{vh}"]
    elif mode.startswith("Llenar"):
        if dar > canvas:
            inner = [f"scale={even(vh * dar)}:{vh}", f"crop={vw}:{vh}"]
        else:
            inner = [f"scale={vw}:{even(vw / dar)}", f"crop={vw}:{vh}"]
    else:  # Bandas negras: toda la imagen a la vista
        if dar > canvas:
            w, h = vw, min(vh, even(vw / dar))
        else:
            w, h = min(vw, even(vh * dar)), vh
        inner = [f"scale={w}:{h}", f"pad={vw}:{vh}:{off(vw, w)}:{off(vh, h)}:black"]
    if soften < 1:   # menos detalle fino = menos cuadraditos cuando hay pocos kbps
        inner += [f"scale={even(vw * soften)}:{even(vh * soften)}:flags=area",
                  f"scale={vw}:{vh}:flags=lanczos"]
    inner.append("setsar=1")
    outer = [f"pad={FRAME_W}:{FRAME_H}:{off(FRAME_W, vw)}:{off(FRAME_H, vh)}:black",
             "setsar=10/11"]
    return inner, outer


# --- Trabajo -----------------------------------------------------------------

@dataclass
class JobOptions:
    media: MediaInfo
    discs: int
    budget_bytes: int
    image_mode: str = IMAGE_MODES[0]
    tv_margin: bool = True                 # margen para el sobrebarrido de la tele
    audio_track: Optional[int] = None      # índice absoluto o None (sin audio)
    sub_track: Optional[int] = None        # índice absoluto de sub incrustado
    sub_file: Optional[Path] = None        # subtítulos externos
    out_name: str = "pelicula"
    fit_one_cd: bool = False               # toda la película en 1 CD, bajando calidad
    player: str = PLAYERS[0]               # reproductor que llevará el disco

    @property
    def fmt(self) -> str:
        return "mpg" if is_own_player(self.player) else "sfd"


Logger = Callable[[str], None]
Progress = Callable[[float, str], None]   # (0..1 dentro del paso, texto)


class Runner:
    """Ejecuta herramientas externas permitiendo cancelar."""

    def __init__(self, log: Logger):
        self.log = log
        self.cancel_event = threading.Event()
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def cancel(self):
        self.cancel_event.set()
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.kill()
                except OSError:
                    pass

    def check(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def run(self, cmd: list[str], cwd: Path, on_line: Optional[Callable[[str], None]] = None,
            quiet_re: Optional[re.Pattern] = None, what: str = "") -> int:
        self.check()
        self.log(f"> {Path(cmd[0]).name} {' '.join(cmd[1:])}")
        with self._lock:
            self._proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        proc = self._proc
        buf = b""
        tail: list[str] = []
        while True:
            chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]+", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode("utf-8", "replace").rstrip()
                if not line:
                    continue
                if on_line:
                    on_line(line)
                if quiet_re and quiet_re.search(line):
                    continue
                tail.append(line)
                tail[:] = tail[-40:]
                self.log("  " + line)
        if buf.strip() and on_line:
            on_line(buf.decode("utf-8", "replace"))
        code = proc.wait()
        with self._lock:
            self._proc = None
        self.check()
        if code != 0:
            raise EngineError(f"{what or Path(cmd[0]).name} falló (código {code}).\n"
                              + "\n".join(tail[-8:]))
        return code


def build_pidx(mpg: Path, out: Path) -> tuple[int, int]:
    """Índice de saltos (.pidx de dc-libavmpeg/pl_mpeg) de un MPEG-PS.

    Formato (little-endian): uint32 n; n × {double pts_s; uint32 offset}; 'PCNT' +
    uint32 nº de fotogramas. offset = justo después del código 00 00 01 E0 del
    paquete de vídeo que contiene el I-frame. Misma lógica que
    tools/build_pidx.py del proyecto, pero buscando con find() (rápido en archivos
    grandes) y contando fotogramas sin unir todo el vídeo en memoria.
    Devuelve (entradas, fotogramas).
    """
    import mmap
    import struct

    def bits(data, pos):
        """Lector de bits como el de pl_mpeg."""
        state = [pos * 8]

        def read(n):
            v = 0
            for _ in range(n):
                b = state[0]
                v = (v << 1) | ((data[b >> 3] >> (7 - (b & 7))) & 1)
                state[0] = b + 1
            return v
        return read, state

    index: list[tuple[float, int]] = []
    pictures = 0
    with open(mpg, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        n = len(data)
        i = 0
        last_pts = 0.0
        tail = b""
        while True:
            i = data.find(b"\x00\x00\x01\xe0", i)
            if i < 0 or i + 6 > n:
                break
            packet_start = i + 4
            length = (data[packet_start] << 8) | data[packet_start + 1]
            payload = packet_start + 2
            end = min(n, payload + length)
            p = payload
            while p < end and data[p] == 0xFF:
                p += 1
            read, st = bits(data, p)
            if read(2) == 0x01:              # P-STD
                read(16)
            marker = read(2)
            pts = None
            if marker in (2, 3):
                a = read(3); read(1); b = read(15); read(1); c = read(15); read(1)
                pts = ((a << 30) | (b << 15) | c) / 90000.0
                if marker == 3:
                    read(40)                 # DTS
            elif marker == 0:
                read(4)
            if pts is not None:
                last_pts = pts
            es = st[0] >> 3
            chunk = data[es:end]
            j = chunk.find(b"\x00\x00\x01\x00")
            if 0 <= j and j + 6 <= len(chunk) and ((chunk[j + 5] >> 3) & 7) == 1:
                index.append((last_pts, packet_start))
            joined = tail + chunk                # un código puede quedar partido entre paquetes
            pictures += joined.count(b"\x00\x00\x01\x00")
            tail = joined[-3:]
            i = end if end > i else i + 4
    with open(out, "wb") as f:
        f.write(struct.pack("<I", len(index)))
        for t, off in index:
            f.write(struct.pack("<dI", t, off))
        f.write(b"PCNT" + struct.pack("<I", pictures))
    return len(index), pictures


def _expect(path: Path, what: str):
    if not path.exists() or path.stat().st_size == 0:
        raise EngineError(f"{what}: no se generó {path.name}.")


class Converter:
    def __init__(self, runner: Runner, opts: JobOptions, work_root: Path,
                 progress: Progress):
        self.r = runner
        self.o = opts
        self.work_root = work_root
        self.progress = progress
        self.final_plan: Optional[Plan] = None   # plan usado de verdad en «un solo CD»

    # -- subtítulos --
    def prepare_subs(self, work: Path) -> Optional[tuple]:
        """Devuelve ('text', 'subs.ass', aplicar_estilo) o ('image', None, False) o None."""
        o = self.o
        if o.sub_file:
            src = o.sub_file
            ext = src.suffix.lower()
            tmp_in = work / f"subs_in{ext}"
            raw = src.read_bytes()
            if ext in (".srt", ".vtt", ".ass", ".ssa", ".sub", ".txt"):
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("cp1252", "replace")
                tmp_in.write_text(text, encoding="utf-8")
            else:
                tmp_in.write_bytes(raw)
            self.r.run([tool("ffmpeg.exe"), "-hide_banner", "-loglevel", "error", "-y",
                        "-i", tmp_in.name, "subs.ass"], work, what="Conversión de subtítulos")
            _expect(work / "subs.ass", "Subtítulos")
            return ("text", "subs.ass", ext not in (".ass", ".ssa"))
        if o.sub_track is not None:
            track = next(t for t in o.media.subs if t.index == o.sub_track)
            if track.codec in IMAGE_SUB_CODECS:
                return ("image", None, False)
            self.r.run([tool("ffmpeg.exe"), "-hide_banner", "-loglevel", "error", "-y",
                        "-i", str(o.media.path), "-map", f"0:{track.index}", "subs.ass"],
                       work, what="Extracción de subtítulos")
            _expect(work / "subs.ass", "Subtítulos")
            return ("text", "subs.ass", track.codec not in ("ass", "ssa"))
        return None

    def _ffmpeg_progress(self, seg: float, base: float, span: float, label: str):
        def on_line(line: str):
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m:
                t = int(m.group(1)) / 1_000_000
                self.progress(base + span * min(1.0, t / seg), label)
        return on_line

    def build_disc(self, i: int, subs_info, sub_work: Path,
                   keep_files: bool = False) -> tuple[Path, Optional[Path]]:
        """Crea la imagen .cdi del disco i (0-based).

        Devuelve (ruta del .cdi, carpeta con los archivos sueltos del disco o None).
        """
        o = self.o
        n = o.discs
        part = o.media.duration / n
        start = max(0.0, i * part - (DISC_OVERLAP_S if i > 0 else 0))
        end = min(o.media.duration, (i + 1) * part)
        seg = end - start
        tag = f"Disco {i + 1} de {n}"
        work = self.work_root / f"disco{i + 1}"
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)

        if o.fmt == "mpg":
            self._build_mpg(work, start, seg, subs_info, sub_work, tag)
            title = o.out_name if n == 1 else f"{o.out_name} (disco {i + 1} de {n})"
            return self._make_image_mpg(i, work, keep_files, tag, title)

        if not o.fit_one_cd:
            plan = plan_for(o.media.duration, n, o.budget_bytes, float(target_fps(o.media.fps)))
            self.r.log(f"\n=== {tag}: {fmt_time(start)} → {fmt_time(end)} · vídeo {plan.video_kbps} kbps ===")
            self._encode_sfd(work, plan, start, seg, subs_info, sub_work, tag)
        else:
            # Un solo CD: se comprueba el tamaño real y, si se pasa, se repite
            # con menos calidad hasta que quepa.
            fps = float(target_fps(o.media.fps))
            plan = plan_fit(o.media.duration, o.budget_bytes, fps=fps)
            scale = 1.0
            for attempt in range(1, 7):
                self.r.log(f"\n=== Un solo CD (intento {attempt}): {plan.describe()} ===")
                label = tag if attempt == 1 else f"{tag} (reajustando tamaño, intento {attempt})"
                video_bytes = self._encode_sfd(work, plan, start, seg, subs_info, sub_work, label)
                size = (work / "BUMPER.SFD").stat().st_size
                self.r.log(f"Tamaño de la película: {size / MIB:.1f} MB de {o.budget_bytes / MIB:.0f} MB")
                if size <= o.budget_bytes:
                    break
                real_kbps = video_bytes * 8 / 1000 / seg
                if real_kbps > plan.video_kbps * 1.08:
                    # El codificador no pudo bajar tanto: se pide menos, con lo que
                    # la imagen se suaviza más y se repiten más fotogramas.
                    self.r.log(f"El vídeo salió a {real_kbps:.0f} kbps en vez de {plan.video_kbps}: "
                               "se baja un poco más la calidad.")
                    scale *= min(0.85, o.budget_bytes / size * 0.95)
                else:
                    scale *= o.budget_bytes / size * 0.98
                try:
                    plan = plan_fit(o.media.duration, o.budget_bytes, plan.level, scale, fps)
                except EngineError:
                    break
            size = (work / "BUMPER.SFD").stat().st_size
            if size > o.budget_bytes:
                raise EngineError(f"No se consiguió que la película quepa en un CD "
                                  f"({size / MIB:.0f} MB de {o.budget_bytes / MIB:.0f} MB).")
            self.r.log(f"Cabe en el CD: {size / MIB:.0f} MB · {plan.describe()}")
            self.final_plan = plan

        return self._make_image(i, work, keep_files, tag)

    def build_preview(self, plan: Plan, start: float, length: float, subs_info,
                      sub_work: Path) -> tuple[Path, Path]:
        """Convierte solo un trozo con los mismos ajustes que la película completa.

        Devuelve (vídeo .mp4 para verlo en el PC, imagen .cdi para Flycast/consola).
        """
        length = min(length, self.o.media.duration - start)
        work = self.work_root / "vista_previa"
        if work.exists():
            shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        tag = "Vista previa"
        self.r.log(f"\n=== Vista previa: {fmt_time(start)} → {fmt_time(start + length)} · "
                   f"{plan.describe()} ===")
        base = self.progress
        self.progress = lambda v, t: base(v * 0.85, t)
        if self.o.fmt == "mpg":
            aspect = self._encode_mpg(work, plan, start, length, subs_info, sub_work, tag)[1]
            base(0.86, f"{tag}: creando el vídeo para verlo en el PC")
            h = even(640 / aspect)
            vf = f"scale=640:{h}:flags=bicubic:in_range=pc:out_range=tv,setsar=1"
            self.r.run([tool("ffmpeg.exe"), "-hide_banner", "-loglevel", "error", "-y",
                        "-i", "MOVIE.MPG", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                        "-movflags", "+faststart", "preview.mp4"], work, what="Vista previa (PC)")
            _expect(work / "preview.mp4", "Vista previa")
            self.progress = lambda v, t: base(0.9 + v * 0.1, t)
            cdi, _ = self._make_image_mpg(0, work, False, tag, f"{self.o.out_name} (vista previa)")
            self.progress = base
            return work / "preview.mp4", cdi
        self._encode_sfd(work, plan, start, length, subs_info, sub_work, tag, keep_parts=True)

        # Versión para el PC: se recorta la zona que enseña la Dreamcast (320x240
        # centrales), se deshace el rango completo de color y se amplía a 640x480.
        base(0.86, f"{tag}: creando el vídeo para verlo en el PC")
        ff = tool("ffmpeg.exe")
        off = (FRAME_W - VISIBLE_W) // 2
        vf = (f"crop={VISIBLE_W}:{FRAME_H}:{off}:0,scale=640:480:flags=bicubic:"
              "in_range=pc:out_range=tv,setsar=1")
        common = ["-map", "0:v", "-map", "1:a", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                  "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                  "-ar", "44100", "-ac", "2", "-shortest", "-movflags", "+faststart", "preview.mp4"]
        try:   # el audio ADX decodificado suena exactamente como en la consola
            self.r.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", "video.m1v",
                        "-f", "adx", "-i", "audio.adx"] + common, work, what="Vista previa (PC)")
        except EngineError:
            self.r.log("No se pudo leer el ADX; se usa el audio sin comprimir.")
            self.r.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", "video.m1v",
                        "-i", "audio.wav"] + common, work, what="Vista previa (PC)")
        _expect(work / "preview.mp4", "Vista previa")
        for f in ("video.m1v", "audio.adx", "audio.wav"):
            (work / f).unlink(missing_ok=True)

        self.progress = lambda v, t: base(0.9 + v * 0.1, t)
        cdi, _ = self._make_image(0, work, False, tag)
        self.progress = base
        return work / "preview.mp4", cdi

    def _encode_sfd(self, work: Path, plan: Plan, start: float, seg: float,
                    subs_info, sub_work: Path, tag: str, keep_parts: bool = False) -> int:
        """Crea work/BUMPER.SFD. Devuelve el tamaño del vídeo MPEG-1 en bytes.

        keep_parts conserva video.m1v, audio.wav y audio.adx (para la vista previa).
        """
        o = self.o
        ff = tool("ffmpeg.exe")
        src = str(o.media.path)
        kb = f"{plan.video_kbps}k"
        fps = target_fps(o.media.fps)

        # 1) Vídeo MPEG-1 352x240
        # SFD_Player interpreta el vídeo como rango completo (0-255): si se deja en
        # rango TV (16-235) el negro sale gris y la imagen apagada. Se expande al final.
        full_range = "scale=out_range=pc"
        sm = plan.smooth
        inner, outer = geometry_filters(o.media.dar, o.image_mode, o.tv_margin, sm.scale)
        if sm.denoise:
            inner = [sm.denoise] + inner
        if sm.fps_div > 1:
            # Menos fotogramas distintos; se repiten para mantener la velocidad
            # estándar, y los repetidos casi no ocupan.
            outer = outer + [f"fps={fps.numerator}/{fps.denominator * sm.fps_div}",
                             f"fps={fps.numerator}/{fps.denominator}"]
        vcmd = [ff, "-hide_banner", "-loglevel", "error", "-nostats", "-y",
                "-ss", f"{start:.3f}", "-t", f"{seg:.3f}", "-i", src]
        if subs_info and subs_info[0] == "text":
            shutil.copy(sub_work / "subs.ass", work / "subs.ass")
            style = ("FontName=Arial,FontSize=20,PrimaryColour=&H00FFFFFF,"
                     "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,MarginV=6")
            subf = "subtitles=subs.ass" + (f":force_style='{style}'" if subs_info[2] else "")
            # Los subtítulos se dibujan en el lienzo visible, antes del relleno final
            chain = ([f"setpts=PTS+{start:.3f}/TB"] + inner
                     + [subf, "setpts=PTS-STARTPTS"] + outer + [full_range])
            vcmd += ["-map", f"0:{o.media.video_index}", "-vf", ",".join(chain)]
        elif subs_info and subs_info[0] == "image":
            chain = (f"[0:{o.media.video_index}][0:{o.sub_track}]overlay=(W-w)/2:(H-h),"
                     + ",".join(inner + outer + [full_range]) + "[v]")
            vcmd += ["-filter_complex", chain, "-map", "[v]"]
        else:
            vcmd += ["-map", f"0:{o.media.video_index}", "-vf", ",".join(inner + outer + [full_range])]
        vcmd += ["-r", f"{fps.numerator}/{fps.denominator}", "-pix_fmt", "yuv420p",
                 "-c:v", "mpeg1video", "-b:v", kb, "-minrate", kb, "-maxrate", kb,
                 "-bufsize", f"{int(min(MAX_VIDEO_KBPS, plan.video_kbps * sm.buf_mult))}k",
                 "-mbd", "rd", "-trellis", "1", "-g", str(sm.gop)]
        if sm.scale < 1:
            # Búsqueda de movimiento más fina: aprovecha mejor los pocos bits
            vcmd += ["-cmp", "satd", "-subcmp", "satd", "-mbcmp", "satd",
                     "-dia_size", "2", "-last_pred", "2", "-mpv_flags", "+mv0"]
        vcmd += ["-an", "-sn", "-progress", "pipe:1", "video.m1v"]
        quiet = re.compile(r"^[a-z_0-9]+=")
        self.r.run(vcmd, work, self._ffmpeg_progress(seg, 0.0, 0.80, f"{tag}: convirtiendo vídeo"),
                   quiet, "Conversión de vídeo")
        _expect(work / "video.m1v", "Vídeo")
        video_bytes = (work / "video.m1v").stat().st_size

        # 2) Audio WAV (44,1 kHz estéreo, o menos si hay que ahorrar espacio)
        self.progress(0.80, f"{tag}: convirtiendo audio")
        if o.audio_track is not None:
            acmd = [ff, "-hide_banner", "-loglevel", "error", "-nostats", "-y",
                    "-ss", f"{start:.3f}", "-t", f"{seg:.3f}", "-i", src,
                    "-map", f"0:{o.audio_track}"]
        else:
            acmd = [ff, "-hide_banner", "-loglevel", "error", "-nostats", "-y",
                    "-f", "lavfi", "-t", f"{seg:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
        if o.audio_track is not None:
            acmd += ["-af", AUDIO_FILTER]
        acmd += ["-vn", "-sn", "-ac", str(plan.audio_ch), "-ar", str(plan.audio_rate),
                 "-c:a", "pcm_s16le", "-progress", "pipe:1", "audio.wav"]
        self.r.run(acmd, work, self._ffmpeg_progress(seg, 0.80, 0.05, f"{tag}: convirtiendo audio"),
                   quiet, "Conversión de audio")
        _expect(work / "audio.wav", "Audio")

        # 3) ADX -> SFA -> SFD
        self.progress(0.86, f"{tag}: codificando audio ADX")
        self.r.run([tool("adxencd.exe"), "audio.wav", "audio.adx"], work, what="adxencd")
        _expect(work / "audio.adx", "ADX")
        if not keep_parts:
            (work / "audio.wav").unlink(missing_ok=True)
        self.r.run([tool("legaladx.exe"), "audio.adx", "audio.sfa"], work, what="legaladx")
        _expect(work / "audio.sfa", "SFA")
        self.progress(0.89, f"{tag}: montando el archivo Sofdec")
        self.r.run([tool("sfdmux.exe"), "-V=video.m1v", "-A=audio.sfa", "-S=BUMPER.SFD"],
                   work, what="sfdmux")
        _expect(work / "BUMPER.SFD", "SFD")
        for f in (("audio.sfa",) if keep_parts else ("video.m1v", "audio.adx", "audio.sfa")):
            (work / f).unlink(missing_ok=True)
        return video_bytes

    # -- reproductor propio ------------------------------------------------------
    def mpg_plan(self) -> Plan:
        o = self.o
        fps = float(player_fps(o.media.fps))
        if o.fit_one_cd:
            return plan_mpg_fit(o.media.duration, o.budget_bytes, fps=fps, dar=o.media.dar)
        return plan_mpg(o.media.duration, o.discs, o.budget_bytes, fps, o.media.dar)

    def _build_mpg(self, work: Path, start: float, seg: float, subs_info, sub_work: Path,
                   tag: str):
        """Crea work/MOVIE.MPG y MOVIE.IDX comprobando que quepan en el CD; si el
        archivo sale grande, repite con menos bitrate."""
        o = self.o
        plan = self.mpg_plan()
        fps = float(player_fps(o.media.fps))
        scale = 1.0
        for attempt in range(1, 7):
            label = tag if attempt == 1 else f"{tag} (reajustando tamaño, intento {attempt})"
            self.r.log(f"\n=== {tag}: {fmt_time(start)} → {fmt_time(start + seg)} · {plan.describe()} ===")
            self._encode_mpg(work, plan, start, seg, subs_info, sub_work, label)
            size = (work / "MOVIE.MPG").stat().st_size + (work / "MOVIE.IDX").stat().st_size
            self.r.log(f"Tamaño de la película: {size / MIB:.1f} MB de {o.budget_bytes / MIB:.0f} MB")
            if size <= o.budget_bytes:
                break
            scale *= o.budget_bytes / size * 0.97
            total_kbps = o.budget_bytes * 8 / 1000 / seg / MPG_OVERHEAD * scale
            if o.fit_one_cd:
                try:
                    plan = plan_mpg_fit(o.media.duration, o.budget_bytes, plan.level, scale, fps,
                                        o.media.dar)
                except EngineError:
                    break
            else:
                plan = _mpg_plan(seg, o.discs, total_kbps, 0, o.media.dar, fps, False)
        size = (work / "MOVIE.MPG").stat().st_size
        if size > o.budget_bytes:
            raise EngineError(f"No se consiguió que la película quepa en un CD "
                              f"({size / MIB:.0f} MB de {o.budget_bytes / MIB:.0f} MB).")
        self.final_plan = plan

    def _encode_mpg(self, work: Path, plan: Plan, start: float, seg: float, subs_info,
                    sub_work: Path, tag: str) -> tuple[int, float]:
        """MPEG-1 + MP2 en MPEG-PS (work/MOVIE.MPG) y su índice (MOVIE.IDX).

        Devuelve (bytes del archivo, proporción de la imagen)."""
        o = self.o
        ff = tool("ffmpeg.exe")
        src = str(o.media.path)
        fps = player_fps(o.media.fps)
        sm = plan.smooth
        kb = plan.video_kbps
        # El conversor YUV del PVR trata el vídeo como rango completo (0-255): sin
        # esto el negro saldría gris.
        full_range = "scale=out_range=pc"
        canvas = subs_info is not None
        if canvas:
            # Con subtítulos incrustados: lienzo 4:3 con bandas, y los subtítulos
            # dentro del lienzo (así no tapan la imagen si cabe en las bandas).
            inner, _ = geometry_filters(o.media.dar, IMAGE_MODES[0], False, sm.scale)
            aspect = MPG_FRAME_W / MPG_FRAME_H
        else:
            w, h = mpg_frame(o.media.dar)
            inner = [f"scale={w}:{h}:flags=lanczos"]
            if sm.scale < 1:
                inner += [f"scale={even(w * sm.scale)}:{even(h * sm.scale)}:flags=area",
                          f"scale={w}:{h}:flags=lanczos"]
            inner.append("setsar=1")
            aspect = o.media.dar
        if sm.denoise:
            inner = [sm.denoise] + inner
        outer = []
        if sm.fps_div > 1:
            outer = [f"fps={fps.numerator}/{fps.denominator * sm.fps_div}",
                     f"fps={fps.numerator}/{fps.denominator}"]

        cmd = [ff, "-hide_banner", "-loglevel", "error", "-nostats", "-y",
               "-ss", f"{start:.3f}", "-t", f"{seg:.3f}", "-i", src]
        if o.audio_track is None:
            cmd += ["-f", "lavfi", "-t", f"{seg:.3f}", "-i",
                    f"anullsrc=r={plan.audio_rate}:cl={'stereo' if plan.audio_ch == 2 else 'mono'}"]
        amap = ["-map", f"0:{o.audio_track}"] if o.audio_track is not None else ["-map", "1:a"]
        if subs_info and subs_info[0] == "text":
            shutil.copy(sub_work / "subs.ass", work / "subs.ass")
            style = ("FontName=Arial,FontSize=20,PrimaryColour=&H00FFFFFF,"
                     "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,MarginV=6")
            subf = "subtitles=subs.ass" + (f":force_style='{style}'" if subs_info[2] else "")
            chain = ([f"setpts=PTS+{start:.3f}/TB"] + inner + [subf, "setpts=PTS-STARTPTS"]
                     + outer + [full_range])
            cmd += ["-map", f"0:{o.media.video_index}", "-vf", ",".join(chain)]
        elif subs_info and subs_info[0] == "image":
            chain = (f"[0:{o.media.video_index}][0:{o.sub_track}]overlay=(W-w)/2:(H-h),"
                     + ",".join(inner + outer + [full_range]) + "[v]")
            cmd += ["-filter_complex", chain, "-map", "[v]"]
        else:
            cmd += ["-map", f"0:{o.media.video_index}", "-vf", ",".join(inner + outer + [full_range])]
        cmd += amap
        maxrate = int(min(MPG_PEAK_KBPS, kb * 1.4))
        cmd += ["-r", f"{fps.numerator}/{fps.denominator}", "-pix_fmt", "yuv420p",
                "-c:v", "mpeg1video", "-b:v", f"{kb}k", "-maxrate", f"{maxrate}k",
                "-bufsize", f"{maxrate}k", "-mbd", "rd", "-trellis", "1",
                # GOP cerrado y sin I-frames por cambio de plano: cada I-frame es un
                # punto de salto limpio (el índice los usa)
                "-g", str(min(sm.gop, 36)), "-bf", "2", "-flags", "+cgop",
                "-sc_threshold", "1000000000"]
        if sm.scale < 1:
            cmd += ["-cmp", "satd", "-subcmp", "satd", "-mbcmp", "satd",
                    "-dia_size", "2", "-last_pred", "2", "-mpv_flags", "+mv0"]
        if o.audio_track is not None:
            cmd += ["-af", AUDIO_FILTER]
        cmd += ["-c:a", "mp2", "-ar", str(plan.audio_rate), "-ac", str(plan.audio_ch),
                "-b:a", f"{plan.mp2_kbps}k", "-sn", "-f", "mpeg", "-progress", "pipe:1", "MOVIE.MPG"]
        quiet = re.compile(r"^[a-z_0-9]+=")
        self.r.run(cmd, work, self._ffmpeg_progress(seg, 0.0, 0.88, f"{tag}: convirtiendo"),
                   quiet, "Conversión")
        _expect(work / "MOVIE.MPG", "Película")
        self.progress(0.89, f"{tag}: creando el índice para avanzar y retroceder")
        entries, pictures = build_pidx(work / "MOVIE.MPG", work / "MOVIE.IDX")
        self.r.log(f"Índice: {entries} puntos de salto, {pictures} fotogramas "
                   f"(esperados ~{int(seg * float(fps))})")
        if entries == 0:
            raise EngineError("No se pudo crear el índice de la película (sin I-frames).")
        self._mpg_aspect = aspect
        return (work / "MOVIE.MPG").stat().st_size, aspect

    def _make_image_mpg(self, i: int, work: Path, keep_files: bool, tag: str,
                        title: str) -> tuple[Path, Optional[Path]]:
        o = self.o
        self.progress(0.92, f"{tag}: creando imagen del disco")
        dcmp = TOOLS_DIR / DCMP_DIR
        for f in ("1ST_READ.BIN", "IP.BIN"):
            if not (dcmp / f).exists():
                raise EngineError(f"Falta tools/{DCMP_DIR}/{f} (el reproductor propio).")
        root = work / "root"
        if root.exists():
            shutil.rmtree(root)
        root.mkdir()
        shutil.copy(dcmp / "1ST_READ.BIN", root / "1ST_READ.BIN")
        shutil.move(str(work / "MOVIE.MPG"), str(root / "MOVIE.MPG"))
        shutil.move(str(work / "MOVIE.IDX"), str(root / "MOVIE.IDX"))
        fit = 2 if o.image_mode.startswith("Estirar") else 1 if o.image_mode.startswith("Llenar") else 0
        # La fuente de la consola solo tiene Latin-1: «｜» -> «|», comillas tipográficas...
        import unicodedata
        title = unicodedata.normalize("NFKC", title)
        title = (title.replace("‘", "'").replace("’", "'").replace("“", '"')
                 .replace("”", '"').replace("–", "-").replace("—", "-")
                 .replace("…", "..."))
        title = "".join(c if ord(c) < 256 and c.isprintable() else "?" for c in title).strip()
        ini = (f"# DC Movie Player\ntitle={title}\nvideo=MOVIE.MPG\nindex=MOVIE.IDX\n"
               f"aspect={getattr(self, '_mpg_aspect', 4 / 3):.4f}\n"
               f"# ajustes iniciales (los de la VMU tienen prioridad)\n"
               f"fit={fit}\nmargin={3 if o.tv_margin else 0}\n")
        (root / "DCMP.INI").write_text(ini, encoding="utf-8", newline="\n")
        shutil.copy(dcmp / "IP.BIN", work / "IP.BIN")
        self.r.run([tool("mkisofs.exe"), "-V", "DCMP", "-G", "IP.BIN", "-joliet",
                    "-rock", "-l", "-o", "video.iso", "root"], work,
                   quiet_re=re.compile(r"done, estimate|-rock has same effect"), what="mkisofs")
        _expect(work / "video.iso", "ISO")
        if keep_files:
            files_dir = work / "archivos del disco"
            root.rename(files_dir)
            shutil.copy(dcmp / "IP.BIN", files_dir / "IP.BIN")
        else:
            files_dir = None
            shutil.rmtree(root, ignore_errors=True)
        cdi_name = f"disco{i + 1}.cdi"
        self.r.run([tool("cdi4dc.exe"), "video.iso", cdi_name, "-d"], work,
                   on_line=self._cdi4dc_progress(tag),
                   quiet_re=re.compile(r"^\[\d+/\d+\]|^Writing datas track"), what="cdi4dc")
        _expect(work / cdi_name, "CDI")
        for f in ("video.iso", "IP.BIN", "subs.ass"):
            (work / f).unlink(missing_ok=True)
        size = (work / cdi_name).stat().st_size
        self.r.log(f"Imagen creada: {cdi_name} ({size / MIB:.0f} MB)")
        self.progress(1.0, f"{tag}: listo")
        return work / cdi_name, files_dir

    def _make_image(self, i: int, work: Path, keep_files: bool, tag: str) -> tuple[Path, Optional[Path]]:
        # 4) ISO con SFD_Player + IP.BIN
        self.progress(0.92, f"{tag}: creando imagen del disco")
        root = work / "root"
        shutil.copytree(TOOLS_DIR / "sfd_player", root)
        (root / "movie").mkdir(exist_ok=True)
        shutil.move(str(work / "BUMPER.SFD"), str(root / "movie" / "BUMPER.SFD"))
        shutil.copy(TOOLS_DIR / "IP.BIN", work / "IP.BIN")
        self.r.run([tool("mkisofs.exe"), "-V", "SFDVIDEO", "-G", "IP.BIN", "-joliet",
                    "-rock", "-l", "-o", "video.iso", "root"], work,
                   quiet_re=re.compile(r"done, estimate|-rock has same effect"), what="mkisofs")
        _expect(work / "video.iso", "ISO")
        if keep_files:
            files_dir = work / "archivos del disco"
            root.rename(files_dir)
            shutil.copy(TOOLS_DIR / "IP.BIN", files_dir / "IP.BIN")
        else:
            files_dir = None
            shutil.rmtree(root, ignore_errors=True)

        # 5) CDI autoarrancable (data/data)
        cdi_name = f"disco{i + 1}.cdi"
        self.r.run([tool("cdi4dc.exe"), "video.iso", cdi_name, "-d"], work,
                   on_line=self._cdi4dc_progress(tag),
                   quiet_re=re.compile(r"^\[\d+/\d+\]|^Writing datas track"), what="cdi4dc")
        _expect(work / cdi_name, "CDI")
        (work / "video.iso").unlink(missing_ok=True)
        (work / "IP.BIN").unlink(missing_ok=True)
        (work / "subs.ass").unlink(missing_ok=True)
        size = (work / cdi_name).stat().st_size
        self.r.log(f"Imagen creada: {cdi_name} ({size / MIB:.0f} MB)")
        self.progress(1.0, f"{tag}: listo")
        return work / cdi_name, files_dir

    def _cdi4dc_progress(self, tag: str):
        def on_line(line: str):
            m = re.search(r"\[(\d+)/(\d+)\]", line)
            if m and int(m.group(2)):
                self.progress(0.93 + 0.07 * int(m.group(1)) / int(m.group(2)),
                              f"{tag}: creando imagen .cdi")
        return on_line


# --- Grabación ---------------------------------------------------------------

@dataclass
class Burner:
    dev: str
    name: str

    def __str__(self):
        return f"{self.name}  [{self.dev}]"


def scan_burners() -> list[Burner]:
    r = subprocess.run([tool("cdrecord.exe"), "-scanbus"], capture_output=True,
                       cwd=str(TOOLS_DIR), creationflags=CREATE_NO_WINDOW)
    out = (r.stdout + r.stderr).decode("latin-1", "replace")
    burners = []
    for line in out.splitlines():
        m = re.match(r"\s*(\d+,\d+,\d+)\s+\d+\)\s+'([^']*)'\s+'([^']*)'\s+'[^']*'\s+(.*)", line)
        if m and "CD-ROM" in m.group(4):
            name = f"{m.group(2).strip()} {m.group(3).strip()}".strip()
            burners.append(Burner(m.group(1), name))
    # Las grabadoras reales (RW) primero; las unidades virtuales al final
    burners.sort(key=lambda b: (0 if re.search(r"RW|DVD|BD|WRITER", b.name, re.I) else 1))
    return burners


class SessionTwoFailed(EngineError):
    """La sesión 1 (la película) se grabó, pero falló la sesión 2 (arranque).

    El CD sigue abierto: se puede terminar con finish_disc() sin tirarlo.
    """


# cdrecord (versión cygwin) a veces no consigue crear su proceso auxiliar del
# búfer FIFO ("fork ... couldn't allocate heap"). Se evita con fs=0 y, por si
# acaso, se reintenta: ese fallo ocurre antes de escribir nada en el disco.
_FORK_ERR = re.compile(r"fork:|couldn't allocate heap|died waiting for longjmp|"
                       r"Resource temporarily unavailable", re.I)
_NO_MEDIA = re.compile(r"Cannot load media|No disk|medium not present", re.I)


def _cdrecord(runner: Runner, args: list[str], work: Path, on_line, quiet, what: str):
    for attempt in range(3):
        try:
            return runner.run(args, work, on_line, quiet, what)
        except EngineError as e:
            if _FORK_ERR.search(str(e)) and attempt < 2:
                runner.log("Error interno de cdrecord al arrancar (fork); reintentando en 3 s…")
                runner.cancel_event.wait(3)
                runner.check()
                continue
            if _NO_MEDIA.search(str(e)):
                raise EngineError("No hay ningún CD en la grabadora, o todavía no lo ha leído.\n"
                                  "Mete el CD-R, espera unos segundos y vuelve a intentarlo.") from e
            raise


def _burn_base(runner: Runner, burner: Burner, speed: int, work: Path) -> list[str]:
    """Comprueba la grabadora y el disco y devuelve los argumentos comunes de cdrecord."""
    cd = tool("cdrecord.exe")
    info: list[str] = []
    _cdrecord(runner, [cd, f"dev={burner.dev}", "-checkdrive"], work,
              lambda line: info.append(line), None, "Comprobación de la grabadora")
    base = [cd, f"dev={burner.dev}", "-overburn", f"speed={speed}", "-v", "-tao", "fs=0"]
    if any("BURNFREE" in line for line in info):
        base.append("driveropts=burnfree")   # protección contra cortes del búfer
    return base


def finish_disc(runner: Runner, burner: Burner, speed: int, work_root: Path,
                progress: Progress, label: str):
    """Graba solo la sesión 2 en un CD cuya sesión 1 ya está grabada."""
    work = work_root / "grabacion"
    t2 = work / "s02t02.iso"
    if not t2.exists():
        raise EngineError("No se encuentran los datos para terminar el disco a medias.")
    progress(0.9, f"{label}: grabando sesión 2 de 2 (arranque)")
    base = _burn_base(runner, burner, speed, work)
    _cdrecord(runner, base + ["-eject", "-xa", "s02t02.iso"], work, None,
              re.compile(r"MB written|^\s*$"), "cdrecord (sesión 2)")
    shutil.rmtree(work, ignore_errors=True)
    progress(1.0, f"{label}: grabado")


def pending_unfinished_disc(work_root: Path) -> bool:
    return (work_root / "grabacion" / "s02t02.iso").exists()


def burn_cdi(runner: Runner, cdi: Path, burner: Burner, speed: int, work_root: Path,
             progress: Progress, label: str):
    """Graba un .cdi data/data (creado por este programa o por Video2DreamcastDisc)."""
    work = work_root / "grabacion"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    src = cdi
    if not str(cdi).isascii():
        progress(0.0, f"{label}: preparando imagen")
        src = work / "imagen.cdi"
        shutil.copy(cdi, src)

    progress(0.01, f"{label}: extrayendo pistas del .cdi")
    runner.run([tool("cdirip.exe"), str(src), "-iso"], work,
               quiet_re=re.compile(r"Current:|Total:"), what="cdirip")
    t1, t2 = work / "s01t01.iso", work / "s02t02.iso"
    if not (t1.exists() and t2.exists()):
        raise EngineError("Este .cdi no tiene el formato data/data que graba este programa.\n"
                          "Para otras imágenes usa DiscJuggler.")

    sizes = [t1.stat().st_size, t2.stat().st_size]
    total = sum(sizes)
    done = [0]

    def on_line(line: str):
        m = re.search(r"Track\s+\d+:\s+(\d+)\s+of\s+(\d+)\s+MB written", line)
        if m:
            frac = (done[0] + int(m.group(1)) * MIB) / total
            progress(0.05 + 0.95 * min(1.0, frac), f"{label}: grabando")

    quiet = re.compile(r"MB written|^\s*$")
    progress(0.03, f"{label}: comprobando la grabadora y el disco")
    base = _burn_base(runner, burner, speed, work)
    progress(0.05, f"{label}: grabando sesión 1 de 2 (película)")
    _cdrecord(runner, base + ["-multi", "-xa", "s01t01.iso"], work, on_line, quiet,
              "cdrecord (sesión 1)")
    done[0] = sizes[0]
    progress(0.05 + 0.95 * sizes[0] / total, f"{label}: grabando sesión 2 de 2 (arranque)")
    try:
        _cdrecord(runner, base + ["-eject", "-xa", "s02t02.iso"], work, on_line, quiet,
                  "cdrecord (sesión 2)")
    except Cancelled:
        raise
    except EngineError as e:
        # La carpeta de trabajo se conserva para poder terminar este mismo disco
        raise SessionTwoFailed(str(e)) from e
    shutil.rmtree(work, ignore_errors=True)
    progress(1.0, f"{label}: grabado")


# --- Descarga de herramientas -----------------------------------------------

def download_tools(progress: Progress, log: Logger):
    import urllib.request
    TOOLS_DIR.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="dcmb_dl_"))
    zpath = tmp / "v2dcd.zip"
    log(f"Descargando {TOOLS_ZIP_URL}")
    req = urllib.request.Request(TOOLS_ZIP_URL, headers={"User-Agent": "DreamcastMovieBurner"})
    with urllib.request.urlopen(req) as resp, open(zpath, "wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                progress(got / total * 0.9, f"Descargando herramientas: {got // MIB} / {total // MIB} MB")
    progress(0.9, "Extrayendo herramientas")
    with zipfile.ZipFile(zpath) as z:
        for member in z.infolist():
            name = member.filename
            if "/bin/" not in name or member.is_dir():
                continue
            rel = name.split("/bin/", 1)[1]
            if not rel or rel.lower() == "mkvmerge.exe" or ".." in rel:
                continue
            dest = TOOLS_DIR / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(member) as srcf, open(dest, "wb") as dst:
                shutil.copyfileobj(srcf, dst)
    shutil.rmtree(tmp, ignore_errors=True)
    progress(1.0, "Herramientas listas")
    log("Herramientas instaladas en " + str(TOOLS_DIR))
