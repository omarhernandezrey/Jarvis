# Deuda abierta en Linux: cierre (2026-12-06)

Rama `fix/deuda-linux`, que sale de `main` (`b22cc92`). Este trabajo es solo para Linux: Windows, macOS y lo que necesita hardware ausente quedan para el futuro.

| # | Problema | Estado | Evidencia |
|---|----------|--------|-----------|
| T1 | «ábreme la segunda» repetía `buscar_empleo` | Arreglado | Regla determinista para ordinales y números (`open_job`), solo cuando hay un listado vivo. Con una búsqueda real, «abreme la segunda» da `open_job`, y «abre la segunda ventana de chrome» sigue en chat. |
| T2 | «se me antoja escuchar algo de música» daba un resultado distinto cada vez | Arreglado | Ahora va a `play_music` sin pasar por el modelo. Las negaciones y «quiero escuchar a mi jefe» no se capturan. |
| T3 | El Empleo devolvía un listado genérico | Arreglado | La consulta `?Search=` la ignora el sitio. La URL `/co/ofertas-empleo/[<ciudad>/]trabajo-<cargo>` sí filtra en el HTML estático. En vivo, «desarrollador python» en Bogotá da 5 de 5 títulos relevantes de Bogotá en 0,7 s. El hallazgo de `PLAN_MEJORAS.md` (que hacía falta el JS y un token) era incorrecto. |
| T4 | Cortar a Jarvis por voz tardaba unos 5,7 s | Mejorado | Si el transcriptor rápido ya oyó «Jarvis» o «para» y no es eco, la voz se corta sin esperar a Whisper small. Medición con modelos reales y audio de Piper: corte en **~1,15 s, frente a ~3,5 s** solo con el modelo grande. |
| T5 | CI intermitente sin forma de saber qué test fallaba | Diagnóstico permanente | Pytest corre con `-X faulthandler`. Si falla, el CI publica como anotación el último archivo de test y la pila del hilo que reventó. El segfault de 3.12 ya se arregló en `05e0855`. |
| T6 | Timeout del build de shaders y residuo verde del orbe | Ya no aplica | El HUD y sus shaders se retiraron en `c4566f6`. Todos los `subprocess` de `jarvis_local/` ya llevan `timeout`, comprobado con AST. |
| T7 | F4.3: extensión GNOME para controlar ventanas en Wayland | Instalada; falta reiniciar sesión | Con permiso de Omar, se copió a `~/.local/share/gnome-shell/extensions/` y se añadió a `enabled-extensions` (GNOME Shell 50.1, compatible). Wayland no recarga el shell en caliente: se activa al cerrar sesión y volver a entrar. Comprobación: `gnome-extensions info ventanas-jarvis@local` debe dar ACTIVE, y «enfoca chrome» debe funcionar. Para quitarla, ver `docs/RECUPERACION_GNOME.md`. |

**Batería (`run_eval`):** pasa de 103/105 a **104/105**. El único fallo es «ábreme la segunda». En la batería no hay listado de empleos guardado (la búsqueda del turno anterior no se ejecuta de verdad), así que el agente busca primero y luego abre: `buscar_empleo,abrir_oferta_empleo`. En uso real, con el listado vivo, la regla determinista da `open_job` directamente; está verificado con una búsqueda real.

## Límites honestos

- **T4:** el objetivo era menos de 1 s y se queda en ~1,1 s. Ese tiempo es lo que tarda el transcriptor rápido en CPU. Además, cuando `rapido_para_ordenes` está activo, la orden que sigue al nombre usa el texto del modelo rápido. Eso ya pasaba antes; por ejemplo, oyó «sobre el volumen» en vez de «sube el volumen». Con voz sintética, el modelo rápido no siempre entiende «Jarvis»: falta medirlo con la voz real y el micrófono.
- **T3:** con una ciudad que El Empleo no conoce, devuelve ofertas del cargo en todo el país. El cargo sigue siendo relevante, pero la ciudad no se respeta.
- El umbral de confianza de voz y el tope diario de Claude no se tocaron: se calibran con la voz real y los decide Omar.
