#!/usr/bin/env bash
# Graba el clip del modo demo de Jarvis: ventana del robot (x11grab) + audio del monitor de
# PulseAudio/PipeWire -> MP4 (H.264 + AAC).
#
# Uso:
#   bash scripts/grabar_demo.sh [--lanzar] [--duracion SEG] [--salida ARCHIVO.mp4]
#
#   --lanzar         arranca `python -m jarvis_local.ui.robot --demo` y graba cuando la tablet
#                    ya esta abierta (ESPERA segundos despues; la ventana crece al abrirla).
#   --duracion SEG   segundos a grabar (defecto 30: lo que dura el guion).
#   --salida FICHERO MP4 de salida (defecto: ~/Videos/jarvis-demo-AAAAMMDD-HHMMSS.mp4).
#
# Variables (todas opcionales):
#   GRABAR_REGION  "ANCHOxALTO+X+Y" de la zona a grabar. Sin ella se busca la ventana "Jarvis"
#                  con xdotool; si tampoco esta, se graba toda la pantalla.
#   GRABAR_AUDIO   fuente de audio de Pulse (defecto: el monitor de la salida por defecto).
#   GRABAR_FPS     fotogramas por segundo (defecto 30).
#   ESPERA         segundos de espera con --lanzar (defecto 7).
#   DISPLAY        pantalla X11 (defecto :0). En Wayland puro x11grab no ve las ventanas
#                  nativas; la ventana del robot corre por XWayland (QT_QPA_PLATFORM=xcb).
#
# No instala nada: si falta ffmpeg o pactl, lo dice y sale.
set -euo pipefail

REPO="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
DURACION=30
SALIDA=""
LANZAR=0
FPS="${GRABAR_FPS:-30}"
ESPERA="${ESPERA:-7}"
export DISPLAY="${DISPLAY:-:0}"

uso() { sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --lanzar) LANZAR=1 ;;
    --duracion) DURACION="${2:?falta el valor de --duracion}"; shift ;;
    --salida) SALIDA="${2:?falta el valor de --salida}"; shift ;;
    -h|--help) uso; exit 0 ;;
    *) echo "Argumento desconocido: $1" >&2; uso >&2; exit 2 ;;
  esac
  shift
done

case "$DURACION" in ''|*[!0-9]*) echo "--duracion debe ser un entero de segundos" >&2; exit 2 ;; esac
[ "$DURACION" -ge 1 ] && [ "$DURACION" -le 300 ] || { echo "--duracion fuera de 1..300 s" >&2; exit 2; }
case "$FPS" in ''|*[!0-9]*) echo "GRABAR_FPS debe ser un entero" >&2; exit 2 ;; esac

for cmd in ffmpeg pactl; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Falta '$cmd' (instalalo con tu gestor de paquetes)." >&2; exit 1; }
done

if [ -z "$SALIDA" ]; then
  mkdir -p "$HOME/Videos"
  SALIDA="$HOME/Videos/jarvis-demo-$(date +%Y%m%d-%H%M%S).mp4"
fi

PID_DEMO=""
limpiar() { [ -n "$PID_DEMO" ] && kill "$PID_DEMO" 2>/dev/null || true; }
trap limpiar EXIT

if [ "$LANZAR" -eq 1 ]; then
  (cd "$REPO" && QT_QPA_PLATFORM=xcb exec "$REPO/.venv/bin/python" -m jarvis_local.ui.robot --demo) &
  PID_DEMO=$!
  sleep "$ESPERA"
fi

# Region: "ANCHOxALTO+X+Y" -> tamano e inicio de x11grab.
REGION="${GRABAR_REGION:-}"
if [ -z "$REGION" ] && command -v xdotool >/dev/null 2>&1; then
  ID="$(xdotool search --name '^Jarvis$' 2>/dev/null | tail -n1 || true)"
  if [ -n "$ID" ]; then
    eval "$(xdotool getwindowgeometry --shell "$ID")"
    REGION="${WIDTH}x${HEIGHT}+${X}+${Y}"
  fi
fi
if [ -n "$REGION" ]; then
  [[ "$REGION" =~ ^([0-9]+)x([0-9]+)\+([0-9]+)\+([0-9]+)$ ]] || { echo "GRABAR_REGION debe ser ANCHOxALTO+X+Y" >&2; exit 2; }
  # ffmpeg exige dimensiones pares para H.264.
  W=$(( BASH_REMATCH[1] / 2 * 2 )); H=$(( BASH_REMATCH[2] / 2 * 2 ))
  ENTRADA_VIDEO=(-video_size "${W}x${H}" -framerate "$FPS" -f x11grab -i "${DISPLAY}+${BASH_REMATCH[3]},${BASH_REMATCH[4]}")
else
  echo "No encontre la ventana: se graba toda la pantalla (usa GRABAR_REGION para acotar)." >&2
  ENTRADA_VIDEO=(-framerate "$FPS" -f x11grab -i "${DISPLAY}")
fi

AUDIO="${GRABAR_AUDIO:-}"
if [ -z "$AUDIO" ]; then
  SALIDA_PULSE="$(pactl get-default-sink)"
  AUDIO="${SALIDA_PULSE}.monitor"
fi

echo "Grabando ${DURACION} s -> ${SALIDA}"
ffmpeg -hide_banner -loglevel warning -y \
  "${ENTRADA_VIDEO[@]}" \
  -f pulse -i "$AUDIO" \
  -t "$DURACION" \
  -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p \
  -c:a aac -b:a 160k \
  -movflags +faststart \
  "$SALIDA"
echo "Listo: ${SALIDA}"
