#!/usr/bin/env bash
# Hook de ejemplo para el evento Stop de Claude Code: Jarvis avisa en voz alta al terminar.
#
# Lee el JSON que Claude Code manda por stdin (campo `transcript_path`), busca en el último
# mensaje del asistente un resumen de pruebas ("N failed", "fallaron N", "N passed"...) y
# llama a `jarvis-avisa`. Nunca bloquea a Claude Code: siempre sale con 0.
#
# Pegar en ~/.claude/settings.json (NO se modifica solo):
#   "hooks": { "Stop": [ { "hooks": [
#     { "type": "command", "command": "/RUTA/A/Jarvis/scripts/claude-code-hook.sh" } ] } ] }
set -u

AVISA="${JARVIS_AVISA:-jarvis-avisa}"
command -v "$AVISA" >/dev/null 2>&1 || exit 0

entrada="$(cat)"
mensaje="$(printf '%s' "$entrada" | python3 -c '
import json, re, sys
try:
    ruta = json.load(sys.stdin).get("transcript_path", "")
    ultimo = ""
    with open(ruta, encoding="utf-8") as f:
        for linea in f:
            try:
                d = json.loads(linea)
            except ValueError:
                continue
            m = d.get("message") or {}
            if d.get("type") != "assistant" or not isinstance(m.get("content"), list):
                continue
            txt = " ".join(b.get("text", "") for b in m["content"] if b.get("type") == "text")
            if txt.strip():
                ultimo = txt
except Exception:
    ultimo = ""
fallos = re.search(r"(\d+)\s+(?:tests?\s+)?(?:failed|failing|fallaron|fallidos?)"
                   r"|fallaron\s+(\d+)", ultimo, re.I)
if fallos:
    n = int(fallos.group(1) or fallos.group(2))
    print(f"fallaron {n} tests" if n != 1 else "falló 1 test")
elif re.search(r"\d+\s+passed|tests?\s+(?:en verde|pasan|passed)|todo en verde", ultimo, re.I):
    print("terminé, tests en verde")
else:
    print("terminé")
' 2>/dev/null)"

[ -n "$mensaje" ] || mensaje="terminé"
case "$mensaje" in
  fall*) emocion="tristeza" ;;
  *verde*) emocion="felicidad" ;;
  *) emocion="curiosidad" ;;
esac
"$AVISA" "$mensaje" --emocion "$emocion" >/dev/null 2>&1 || true
exit 0
