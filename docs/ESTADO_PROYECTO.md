# Estado del proyecto — 2026-12-08

Foto de dónde está Jarvis tras el merge `f708192` (`feature/pendientes-robot`). Sustituye a la
sección **J6 — Cierre** de `docs/PLAN_EJECUCION.md` como evaluación más reciente; J6 queda como
histórico (buena parte de su deuda —shader del orbe, HUD— ya no aplica porque el HUD se retiró).

## Resumen

| Aspecto | Estado |
|---|---|
| Rama principal | `main` en `f708192`, CI verde en Python 3.11/3.12/3.13 y auditoría de seguridad |
| Suite | 3198 passed, 10 skipped; `ruff check .` limpio; `robot_web`: `npm test`, `typecheck` y `build` OK |
| Batería de eficacia (`run_eval`) | 105/105 (última medida, `aea4f78`) |
| Plan activo | Ninguno. El trabajo llega por petición explícita del usuario (`.claude/CLAUDE.md`) |
| Planes archivados | `IMPLEMENTACION_DE_MEJORAS.md`, `PLAN_MAESTRO.md`, `docs/PLAN_EJECUCION.md` (completos); `PLAN_MEJORAS.md` Fases 1–5 completas, Fase 6 sin definir |

## Qué es Jarvis hoy

- **Interfaz:** un robot 3D flotante (`jarvis_local/ui/robot/` + `robot_web/`, Three.js) siempre
  encima, que pasea por la pantalla, mira hacia el escritorio real y abre una tablet con chat,
  actividad y voz. El HUD (orbe, HUD pro, QML) se retiró.
- **Cerebro:** solo Claude (Ollama eliminado en `aea4f78`). Reparto: agente con Sonnet, chat con
  Haiku; presupuesto diario y mensual. Respuestas rápidas, parser y órdenes encadenadas sin LLM.
  Sin Claude, el chat lo dice («No tengo conexión con Claude, señor: …») y el arranque no aborta.
- **Herramientas:** 121 en el catálogo (`tools/catalog.py`), cada una con etiqueta corta para la
  tablet. Archivos, apps, terminal, sistema (procesos, systemd, energía, volumen, brillo, red,
  portapapeles), web, clima, correo (Gmail solo lectura), Calendar, Spotify, empleo
  (Computrabajo, LinkedIn, El Empleo), etc.
- **Memoria:** historial persistente con la herramienta usada en cada turno; resumen de cada
  sesión (desde 1 turno) que se recuerda en la siguiente.
- **Voz:** manos libres con VAD + Whisper (precargado y calentado al abrir); TTS edge-tts con
  respaldo local Piper (Jarvis nunca queda mudo); respuestas largas sintetizadas por frases;
  barge-in: la voz baja al 25 % en cuanto el VAD oye al usuario y se corta con «Jarvis»/«para».

## Últimos cambios (`f708192`, 2026-12-08)

| Fase | Cambio | Medida |
|---|---|---|
| P1 | Precarga y calentado de Whisper y VAD | Primera frase sin arranque en frío |
| P2 | Voz por frases | Herramienta → primera palabra: 8,8 s → 4,8 s (texto de 264 caracteres) |
| P3 | El agente responde en segunda persona y sin markdown | 0 `**` en 8 respuestas reales |
| P4 | Etiquetas cortas (≤ 25 caracteres) en la tablet | 121 herramientas |
| P5 | Un turno resuelto sin chat devuelve el robot a reposo | 4 tests |
| P6 | Memoria guarda la herramienta y resume sesiones de 1 turno | 0,0062 USD por resumen |
| P7 | Fallo determinista de herramienta no se reintenta | Blindado con tests |
| P8 | La mirada de OBSERVING apunta al centro de la pantalla real | Python y JS coinciden en vivo |
| P9 | El Empleo arreglado; Computrabajo filtra por ciudad | Bogotá: 24 ofertas, todas de Bogotá |
| P10 | Barge-in: la voz baja al detectar al usuario | Corte real ~1,6–2,2 s |
| Revisión | Tope de la locución por frases cortaba la voz | 21,2 s de audio: antes sonaban 14 s, ahora entero |
| Revisión | La atenuación del barge-in se quedaba pegada | Tests de pausa, cierre de micro y frases solapadas |
| Revisión | Oferta sin ubicación ya no se descarta al filtrar ciudad | — |

## Abierto: decisiones del usuario

- **Barge-in < 1 s:** hoy ~1,6–2,2 s, dominado por Whisper en CPU. Bajar de 1 s exige un modelo
  más ligero o un detector de palabra clave dedicado.
- **Despertar del robot por cursor inyectado:** `robot_web/src/descanso.ts` solo cuenta
  `pointermove` reales; el cursor que mueve Jarvis desde Python no lo despierta.
- **Ofertas «Remoto»/«Teletrabajo»** se descartan cuando la búsqueda lleva ciudad.
- **Fase 6 de `PLAN_MEJORAS.md`:** sin definir. Candidatos anotados: actualizar ~20 dependencias
  (incluida `cryptography`) y `pip-audit` en CI.

## Abierto: no verificable desde aquí

- **Voz y micrófono reales del usuario:** los tiempos de STT y barge-in se midieron con audio
  sintético (Piper); la atenuación no se ha oído con un micrófono real.
- **F4.3 (extensión GNOME `ventanas-jarvis@local`):** copiada a
  `~/.local/share/gnome-shell/extensions/` y añadida a `enabled-extensions`, pero **inactiva**:
  Wayland solo la carga al cerrar sesión y volver a entrar. Comprobar con
  `gnome-extensions info ventanas-jarvis@local` (debe dar ACTIVE) y «enfoca chrome».
  Recuperación: `docs/RECUPERACION_GNOME.md`.
- **Mirada en un monitor real distinto** al de desarrollo; Gmail y Calendar reales sin autorizar;
  cámara real; demo sin grabar (falta ffmpeg/`pactl`).
- **Windows, WiFi, Bluetooth, OCR:** sin hardware en esta máquina; `install.ps1` no probado.
- **CI intermitente en 3.13:** sin reproducir; las anotaciones ULTIMO/PILA del CI nombrarán el
  test al próximo fallo.

## Riesgos conocidos (menores)

- Si una frase intermedia falla al sintetizar, la locución termina ahí (con aviso), no la reintenta.
- Dos llamadas idénticas dentro del mismo paso del agente no se bloquean (solo entre pasos).
- El chat directo (`prompts/system.txt`) no tiene la regla de segunda persona del agente.
- Los resúmenes de sesión antiguos del diario siguen en tercera persona.
- `parse_jobs` corta a 15 ofertas antes de filtrar por ciudad: con muchas de otras ciudades
  pueden quedar pocas.

## Documentos de referencia

- `README.md` — descripción funcional, instalación, uso y evolución.
- `CHANGELOG.md` — cambios por versión.
- `docs/DEUDA_LINUX.md` — cierre de la deuda de Linux (barge-in, El Empleo, F4.3).
- `docs/PLAN_CEREBRO.md`, `docs/REGENERACION_2.md` — cerebro orquestador y regeneración.
- `docs/PLAN_EJECUCION.md` (J6) — evaluación anterior, histórica.
