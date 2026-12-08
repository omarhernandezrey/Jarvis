# PLAN_CEREBRO — enrutamiento, voz y verificación medidos (rama `feat/cerebro-orquestador`)

Origen: petición del usuario del 2026-12-08 («Misión crítica: transformación
integral»). Este documento es el seguimiento: diagnóstico con evidencia,
decisiones, estado por fase y lo que sigue abierto. Nada se marca hecho sin
evidencia reproducible.

## 1. Diagnóstico con evidencia (Fase 1–2)

Base: `main` 9829245, suite completa verde (`QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest test -q`).

### Cadena real de los fallos reportados (logs del equipo, no hipótesis)

| # | Qué pasó | Evidencia | Capa culpable |
|---|----------|-----------|---------------|
| F1 | 2026-12-08 10:34 y 10:41, HUD: llegó el texto «abre el volumen.»; respuesta «¿Qué aplicación quieres abrir?…» en 385 ms, **sin Claude** | `logs/trace.jsonl` request `3d99e26e7b` (`capa_resuelta: parser`); `data/diario/2026-12-08.jsonl` | `intent/parser.py:2401` catch-all `abre/abrir/lanza` → `ambiguous` **terminal** en `jarvis.py:188` |
| F2 | 2026-12-05 12:40, «abre Word.» bien transcrito y bien enrutado (`open_app`), pero «No pude abrir LibreOffice 26.8 Writer… el proceso no apareció tras 3 s» ×2, **17,9 s** | `trace.jsonl` `f11b58551a` | `tools/apps.py:_verify_lanzamiento` espera 3 s fijos; LibreOffice snap tarda más en frío |
| F3 | 2026-12-05 20:40, «abre Word.» → «abierto… no pude confirmar la ventana», **19,9 s** | `trace.jsonl` `f9fd249836` | Wayland sin `wmctrl`/`xdotool`: la ventana no es verificable (F4.3 pendiente) |
| F4 | «Sierra Word.» (Whisper: cierra→sierra) → parser no lo reconoce → agente Haiku → `cerrar_aplicacion` → «word no parece estar abierto» (consecuencia de F2) | `decisions.jsonl` 2026-12-05T12:42:07 | STT sin corrección + F2 |
| F5 | «Word»→«volumen»: **hipótesis no demostrada**. El turno del 8-dic vino del HUD (`ui/hud/voice_service.py` → `stt.transcribir_audio`), que no deja línea en `logs/voz.jsonl` ni guarda audio, y descarta la confianza (`avg_logprob`) sin usarla | `voz.jsonl` sin entradas del 8-dic; `stt.py:95-115` | `initial_prompt` fijo (`escucha.py:224`) contiene «Sube el volumen» y ninguna app de oficina |

### Causas raíz (estructurales, no de una frase)

1. **Reglas terminales que no resolvieron nada.** La cascada
   (`jarvis.py:chat`) deja que el parser de regex (2461 líneas) responda de
   forma definitiva incluso cuando NO identificó un objetivo concreto
   (`ambiguous`/catch-all). Claude nunca ve esas frases.
2. **El texto de voz llega al router sin su calidad.** La confianza del STT
   se calcula y se tira; una transcripción dudosa recibe el mismo trato
   determinista que un texto tecleado.
3. **Contexto léxico del STT estático** y sesgado a «volumen».
4. **Verificación de lanzamiento con plazo fijo de 3 s**, ciego a apps snap/flatpak.
5. **Trazabilidad de voz incompleta**: el HUD no registra transcripción,
   confianza ni (opcionalmente) audio → los fallos de voz no se pueden reproducir.
6. **Llamada redundante**: cuando el agente no usa herramientas, su texto se
   tira y se hace otra llamada de chat (`jarvis.py:736` → `:596`).
7. Tres clasificadores que se solapan (parser, selector del agente,
   `llm_client/brain.py:clasificar_dificultad`) y tres listas de apps
   (`parser._APP_ALIASES`, `app_index._SYNONYMS`, `apps.ALLOWED_APP_NAMES`).

### Inventario resumido (verificado)

- Herramientas: 121 contratos en `tools/catalog.py`; 66 `llm_visible`; el
  agente ve ≤6 por mensaje (`agent/selector.py`, léxico + difflib); bucle
  `MAX_STEPS=2` por cláusula, `MAX_STEPS_ENCADENADO=4`; validación manual de
  argumentos (`agent/registry.py`); log por ejecución en `logs/decisions.jsonl`
  y `logs/audit.jsonl`.
- Modelos: `claude-haiku-5-5` (chat rápido/por defecto), `claude-sonnet-5-5`
  (agente y razonamiento; `thinking` con esfuerzo solo con herramientas),
  router por reglas `llm_client/brain.py`. Caché de prompt en el system. Sin
  modelo local de respaldo (Ollama eliminado en aea4f78).
- Memoria: perfil JSON, diario JSONL, resumen de sesión con Claude, recuerdo
  automático **léxico** (Jaccard, sin embeddings).
- Voz: faster-whisper `small` int8 CPU (4 núcleos, sin GPU), beam 5, VAD de
  Whisper + VAD por energía propio; TTS edge-tts → Piper → pyttsx3.
- Escritorio: GNOME **Wayland**, sin `wmctrl`/`xdotool` → ventanas no verificables.
- Seguridad shell: lista de bloqueo (no de permitidos) — `safety/permissions.py:317`.

## 2. Decisiones de diseño (Fase 3)

No se construye un orquestador nuevo en paralelo (duplicaría el sistema de
razonamiento). Se corrige **el contrato de la cascada existente**:

- D1. **Determinista solo si resolvió.** El parser es terminal únicamente
  cuando produjo una herramienta con un objetivo concreto. `ambiguous` y los
  catch-all pasan a ser **pistas**: la petición baja al agente (Claude), que
  decide, usa herramientas o pide aclaración con contexto. Sin Claude
  disponible, se conserva la aclaración local (degradación honesta).
- D2. **La calidad de la entrada viaja con el texto.** `chat()` acepta
  metadatos de origen (voz + confianza). Voz de baja confianza → se salta el
  atajo determinista y el agente recibe la advertencia de que la
  transcripción es dudosa (aclara si la acción sería equivocada).
- D3. **Contexto léxico del STT dinámico**: el `initial_prompt` se arma con
  apps instaladas reales (índice `.desktop`), elegido por medición.
- D4. **Verificación de lanzamiento adaptativa** (snap/flatpak más plazo) y
  un resultado honesto cuando la ventana no se puede comprobar.
- D5. **Trazabilidad de voz en el HUD** (texto, confianza, tiempos; audio
  opt-in con `JARVIS_GUARDAR_AUDIO=1`).
- D6. **Benchmark de escenarios A–H** sobre `Jarvis.chat()` real (no la
  copia de la cascada del harness), con ejecución simulada por defecto y
  `--real` para acciones seguras; antes y después.

## 3. Estado por fase

| Fase | Estado | Evidencia |
|------|--------|-----------|
| 1 Auditoría | hecha | §1 |
| 2 Causas raíz | hecha | §1 |
| 3 Diseño | hecho | §2 |
| 4 Núcleo (D1, D2) | hecha | §3.1 |
| 5 Voz (D3, D5), apps (D4) | pendiente | |
| 6 Interfaces (HUD/robot/tablet pasan metadatos) | pendiente | |
| 7 Benchmark A–H antes/después (D6) | pendiente | |
| 8 Optimización (causa 6) | pendiente | |
| 9 Validación y documentación | pendiente | |

### 3.1 Fase 4 — evidencia

- Código: `intent/schemas.py` (`definitiva`, `terminal`), `intent/parser.py`
  (11 aclaraciones marcadas definitivas: 9 de seguridad, 2 límites de
  Bluetooth), `intent/entrada.py` (nuevo: `CalidadEntrada`, nota de voz
  dudosa), `jarvis.py` (`chat(…, calidad=)`, `_claude_interpreta`, pista del
  parser en la traza), `agent/loop.py` (`run_agent(…, nota=)`: va al
  system y desactiva la caché de decisiones).
- Tests: `test/test_cerebro_enrutado.py` (30). Suite: 2819 pasan, 8 omitidos.
- Ejercicio real con Claude (`Jarvis.chat`, 2026-12-08):
  - «abre el volumen» (texto) → capas `parser_pista → agente` → «¿Desea que
    suba el volumen, lo silencie o lo fije a un nivel exacto?» (2,5 s).
    Antes: aclaración enlatada «¿Qué aplicación quieres abrir?».
  - Voz dudosa, **primera versión de la nota** («si el sentido es claro,
    actúe»): el agente subió el volumen al 100 % → la nota se endureció
    (no ejecutar acciones con efecto; las de solo lectura sí).
  - Con la nota final: «Sierra Word.» → «¿Desea que cierre Word? No
    ejecutaré nada hasta que me lo confirme» (2,6 s); «abre el volumen» →
    pregunta sin cambiar nada (1,4 s).

## 4. Tests de comportamiento anterior modificados

(Se listan aquí con su motivo; ninguno se borra sin reemplazo igual o más fuerte.)

- Fase 4: ninguno. Los tests que fijaban la aclaración local del catch-all
  siguen pasando porque usan un cliente sin Claude (degradación conservada).

## 5. Abierto / límites conocidos

- Ventanas en Wayland: sin extensión GNOME (F4.3) no hay verificación de
  ventana; solo de proceso vivo.
- Sin grabaciones reales de la voz del usuario: las mediciones de STT usan
  audio sintético (Piper/edge-tts) y lo dicen.
