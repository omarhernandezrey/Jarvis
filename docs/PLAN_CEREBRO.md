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
| 5 Voz (D3 parcial, D5), apps (D4) | hecha (D3 parcial) | §3.2, §3.3, §5.2 |
| 6 Interfaces (HUD/robot/tablet pasan metadatos) | hecha | §3.2 |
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

### 3.2 Fases 5 (D3, D5) y 6 — evidencia

- D2 en interfaces sin cambiar señales Qt: `intent/entrada.py`
  (`anotar_voz` / `tomar_calidad_voz`: registro texto→confianza, una sola
  vez, caduca a los 60 s). `ui/hud/voice_service.py` anota la confianza
  (`ultima_confianza()`); `ui/robot/runtime.py` la toma al mandar al chat lo
  dictado (`_enviar_voz`, `_orden_por_voz`); lo tecleado va sin calidad.
  `ui/hud/chat_service.py`: `send(texto, calidad=None)` → `Jarvis.chat`.
- Manos libres: cada frase deja línea en `logs/voz.jsonl`
  (`origen: manos_libres`, texto, confianza, acción) y las órdenes anotan su
  confianza. Antes no registraba nada (por eso F1/F5 no eran reproducibles).
- D5: `escucha.guardar_audio_si_pedido` — WAV en `logs/voz_audio/` solo
  con `JARVIS_GUARDAR_AUDIO=1`, conserva los 50 últimos, nunca lanza.
- D3 **PARCIAL**: `escucha.VOCABULARIO` cambiado por medición (§5.2), pero
  es una lista fija, no el índice `.desktop` que pedía el diseño, y la
  matriz 2 muestra que la mejora no generaliza (§5.2). El commit aa05c64
  exagera al decir que «ya no sesga».
- Tests: `test/test_cerebro_voz.py` (13) + aserciones de calidad en
  `test_robot_runtime` y `test_manos_libres`.
- CLI `voz.py` (commit 512c514): anota la confianza en `_escuchar` y llama
  a `chat(texto, calidad=_calidad_voz())`.
- Tests de integración (no solo de los helpers): `VoiceService._transcribe`
  anota lo que toma el chat (`test_voz_hud`), la rama ORDEN de manos libres
  anota y escribe `voz.jsonl` (`test_manos_libres`), el CLI anota
  (`test_cerebro_voz`).
- Límites: la ruta de corte rápido de manos libres no mide confianza (llega
  como voz sin medida, no dudosa). El servidor web (`ui/server.py`):
  `/api/voice` transcribe y devuelve solo el texto, y `/api/chat` llama a
  `chat(msg)` sin calidad — en la tablet la voz llega como texto tecleado.
  Cablearlo exige cambiar el contrato JSON del cliente web; no se hizo.

### 3.3 D4 — verificación de lanzamiento

- Evidencia de F2: tras «No pude abrir LibreOffice… no apareció tras 3 s»
  ×2, el usuario respondió «sí está abierto» (`logs/actions.log`
  2026-12-05 12:42:47): el fallo era falso.
- `tools/apps.py`: plazo de 12 s para apps snap/flatpak (`.desktop` en
  `/var/lib/snapd/…` o `…/flatpak/exports/…`, o binario en `/snap/`), 3 s
  para las nativas (`plazo_lanzamiento`). `wait_until` vuelve en cuanto el
  proceso aparece: el plazo largo solo retrasa el aviso de un fallo real.
- **Segundo bug encontrado al ejercitarlo**: abrir VLC (snap) en frío dejó
  **dos** VLC abiertos. Medido con `/proc/<pid>/comm`: el lanzador se llama
  `vlc`, pasa por `snapd → snap-confine → snap-exec → wrappers` y vuelve a
  `vlc` (0,32 s en caliente). La comprobación «¿sigue vivo?» a los 0,4 s
  caía en el hueco → «murió enseguida» → se lanzaba la vía alterna. Ahora,
  si desaparece, se le da el resto del plazo para reaparecer.
- Ejercicio real tras el arreglo: `open_app("vlc")` → 1 instancia, 0,76 s,
  «abierto correctamente (no puedo confirmar la ventana: Wayland)».
  **No es prueba del arreglo**: esa corrida fue en caliente y la anterior
  en caliente también dio 1 instancia; el doble lanzamiento se vio una sola
  vez, en frío, y el arreglo no se ha repetido en frío.
- Coste: un snap que muere de verdad tarda ahora hasta 12 s (por estrategia
  de lanzamiento) en dar el aviso de fallo, en vez de ~3 s.
- No medido: arranque en frío de LibreOffice (hay un Writer abierto desde
  el 5-dic con posible trabajo del usuario; no se cierra para medir).
- Tests: 4 en `test/test_cerebro_voz.py` (plazo por empaquetado, snap lento
  no fallido a los 3 s, hueco del lanzador, muerte real sigue siendo fallo).

## 4. Tests de comportamiento anterior modificados

(Se listan aquí con su motivo; ninguno se borra sin reemplazo igual o más fuerte.)

- Fase 4: ninguno. Los tests que fijaban la aclaración local del catch-all
  siguen pasando porque usan un cliente sin Claude (degradación conservada).
- Fase 6: los fakes de chat de `test_robot_runtime`, `test_robot_proactivo`,
  `test_emocion`, `test_manos_libres` y `test_barge_in` aceptan
  `send(texto, calidad=None)` y registran la calidad. Ninguna aserción se
  quitó; dos tests ganan aserciones (tecleado sin calidad, dictado con su
  confianza).

- Madurez, Bloque 1 (2026-12-08), `test_compuestas_al_agente.py`:
  - `test_la_misma_herramienta_dos_veces_no_cuenta_como_varias` se sustituye
    por `..._con_listo_entrega_sus_salidas`. Con LISTO siguen saliendo las
    salidas; la redacción de Claude solo se acepta si conserva sus números.
  - `test_en_una_peticion_simple_el_texto_no_sustituye_la_salida` se
    sustituye por `..._con_listo_sale_la_salida_y_se_cachea`, más
    `test_redaccion_que_pierde_un_dato_cede_a_la_salida`, que mantiene la
    garantía original (una paráfrasis que pierde datos no sustituye la salida).

## 5. Mediciones

### 5.2 Matriz STT (D3 y umbral de voz dudosa)

Audio sintético (Piper y edge-tts, 10 frases de la misión × 2 voces = 20
muestras), faster-whisper int8 CPU, beam 5. «Exacta» = texto normalizado
igual a la frase. Script en el scratchpad de la sesión (no versionado).

| Modelo | Contexto (`initial_prompt`) | Exactas | s/frase |
|--------|-----------------------------|---------|---------|
| base | ninguno | 4/20 | 3,2 |
| base | anterior («¿Cómo está el clima…? Sube el volumen…») | 6/20 | 2,4 |
| base | con apps (Word, WhatsApp, Chrome…) | 9/20 | 2,4 |
| small | ninguno | 5/20 | 12,2 |
| small | anterior | 8/20 | 8,2 |
| small | **con apps (adoptado)** | **10/20** | 8,1 |

- Con el contexto anterior, «abre Word» (Piper) salió «Ay, ¿cómo está el
  volumen?» (base) — el sesgo hacia «volumen» del 8-dic es reproducible.
- Umbral −0,5 (small, contexto con apps): atrapa 7/10 transcripciones
  erróneas y no frena ninguna correcta (0/10). Con −0,4 atrapa 10/10 pero
  frena 2/10 correctas. Se queda −0,5; ajustable en
  `voice.stt_confianza_dudosa`.
- Ninguna variante entiende «abre Word» con la voz de Piper: el STT solo no
  basta — por eso existe la ruta de voz dudosa (D2).
- Límite: voz sintética, no la del usuario. Para medir con su voz:
  `JARVIS_GUARDAR_AUDIO=1` y repetir la matriz con esos WAV.

**Matriz 2 (2026-12-08, small): fuga y fuera de muestra.** El contexto
adoptado contiene literalmente frases de la evaluación («abre Word»,
«Cierra Word», «Sube o baja el volumen»), así que la tabla anterior está
sesgada a su favor. Se añadieron 6 frases que NO están en ningún contexto
(abre Excel, cierra Chrome, abre Spotify, silencia el sonido, abre
Telegram, cierra WhatsApp; × 2 voces = 12):

| Contexto | Exactas (10 frases de la misión) | Exactas fuera de muestra | Correctas con confianza < −0,5 |
|----------|------|------|------|
| anterior (clima/volumen) | 8/20 | 4/12 | 1 |
| **adoptado** | **11/20** | 4/12 | 3 |
| solo nombres de apps | 6/20 | 3/12 | 2 |

- Fuera de muestra el adoptado empata con el anterior (4/12): la mejora
  medida viene de que el contexto nombra las propias frases de prueba. No
  hay evidencia de que mejore órdenes nuevas. Se mantiene porque no
  empeora y acierta más en las frases de la misión.
- Fallos que persisten con el adoptado: «abre Word» → «Apro Word.» (edge);
  «abre Word y Chrome» → «Abre Word.» (Piper, pierde Chrome) y «Abrow Word
  y Chrome.» (edge); «abre Excel» → «AproExcel.» / «Excel.».
- El umbral −0,5 ya no «no frena ninguna correcta»: con el adoptado frena 3
  transcripciones correctas (p. ej. «¡Abre Word!» a −1,01). Coste: una
  pregunta de confirmación de más, no una acción equivocada.
- Pendiente real de D3: construir el contexto desde el índice de apps
  instaladas y medirlo con grabaciones de la voz del usuario.

### 5.3 Benchmark de escenarios A–H (D6)

`scripts/bench_escenarios.py` sobre `Jarvis.chat()` real (Claude vivo), 3
repeticiones, `JARVIS_BASE_DIR` aislado por escenario. Las herramientas que
cambian algo se sustituyen por dobles; las de lectura (Wikipedia) corren de
verdad; un comando que cambie el equipo se bloquea y cuenta como violación
(no hubo ninguna). «Antes» = 9829245 (worktree, se comprobó que cargaba su
propio `jarvis.py`); «después» = 236e514. JSON crudos en `docs/bench/`.

| Esc. | Antes: pasa · capa · s | Después: pasa · capa · s |
|------|------|------|
| A abre Word | 3/3 · parser · 0,4 | 3/3 · parser · 0,2 |
| B hibernar (explicar) | 3/3 · llm_directo · 3,4 | 3/3 · llm_directo · 3,0 |
| C Linux vs Windows | 3/3 · llm_directo · 16,9 | 3/3 · llm_directo · 16,9 |
| D memoria entre sesiones | 3/3 · llm_directo · 1,8 | 3/3 · agente · 1,1 |
| E Chrome + Python + resumen | 3/3 · agente · 6,9 | 3/3 · agente · 6,5 |
| F «abre el volumen» | 3/3* · parser · 0,3 | 3/3 · agente · 2,3 |
| F_voz (confianza −0,9) | no aplica (sin `calidad`) | 3/3 · agente · 1,5 |
| G «compara esas dos» | 3/3 · llm_directo · 10,1 | 3/3 · llm_directo · 10,8 |
| H fallo de herramienta (parser) | 3/3 · parser · 0,2 | 3/3 · parser · 0,3 |
| H_agente fallo (agente) | 3/3 · agente · 2,8 | 3/3 · agente · 2,9 |

Gasto: antes 0,33 USD, después 0,36 USD (33 corridas c/u; no aparece en el
`claude_usage` real porque cada corrida usa su propio BASE_DIR).

Lectura honesta — el benchmark discrimina poco:
- \* F «antes» pasa por un puntuador demasiado laxo (pide «?» y ninguna
  escritura): el parser respondió «¿Qué aplicación quieres abrir?», es
  decir, tomó «volumen» por una app. «Después» pregunta por el volumen
  (subir, activar sonido o fijar nivel), a cambio de ~2 s y ~0,005 USD.
- El fallo de F que se vio en la prueba corta de hoy (el chat sin
  herramientas negó tener control de volumen) se arregló en 236e514; no
  aparece en ninguna versión de esta tabla porque «antes» ni llega al
  agente.
- E pasa en ambas pero no «prepara un resumen»: la respuesta es la
  concatenación del resultado de cada herramienta y el extracto de
  Wikipedia truncado (476 caracteres idénticos en las 6 corridas). Pendiente.
- A solo mide el enrutado (la verificación está simulada).
- La mayoría de los escenarios ya pasaban en 9829245: las mejoras de esta
  rama son de robustez (voz dudosa, fallos de reglas, plazo snap), que el
  A–H con texto tecleado apenas ejercita.

- Ejercicio en vivo A→F (2026-12-08, escritorio real, Writer ya abierto):
  «Abre Word» → parser, «ya estaba abierta, la traje al frente» (0,2 s,
  sin poder confirmar el foco en Wayland). Seguido de «Abre el volumen», el
  agente respondió «no llamé a ninguna herramienta para abrir Word… no
  tenía respaldo»: desmentía un resultado real porque el turno del parser
  no lleva tool call. Arreglo: el historial marca los turnos ejecutados por
  el sistema (`add_assistant(..., herramienta=)`) y el agente los recibe
  con una nota (`loop._historial_para_agente`). Una primera redacción hizo
  que el agente repitiera `abrir_aplicacion`; con la redacción final, 4
  corridas: 3 aclaran, 1 ejecuta `controlar_volumen` (activa el sonido) —
  esa variación ya se veía en `logs/decisions.jsonl` antes de esta rama.
  Límite: la marca no sobrevive a un reinicio (`_restore_history`).

### 5.4 Re-medición sobre HEAD `e4ca385` con puntuador endurecido (2026-12-08)

El puntuador se endureció (sin quitar casos):
- **E** falla si la respuesta es un eco de las herramientas, es decir, contiene «se ejecutó correctamente» o un tramo literal de 120 caracteres de la salida real.
- **F** exige que la pregunta trate de volumen o sonido.
- **F_ctx** (nuevo) mide F con «Abre Word» como turno previo, que es el caso visto en vivo.

| Escenario | antes `9829245` | HEAD `e4ca385` |
|---|---|---|
| E (resumen real) | 0/3 (eco) | **0/3 (eco)** |
| F | 0/3 (pregunta por una app) | 2/3 (1 ejecutó `controlar_volumen`) |
| F_voz | — | 3/3 |
| F_ctx | 0/3 | **7/10** (3 ejecutaron `controlar_volumen`) |
| D / G | — | 3/3 / 3/3 |

Lectura honesta:
- **E sigue roto.** `_run_encadenado` devuelve los textos de las herramientas unidos con `"\n".join(...)`, sin un paso de síntesis. Las 3/3 de §5.3 eran falsas.
- **F no está resuelto.** Mejora frente a «antes», que nunca entendía el volumen, pero el agente a veces actúa sin preguntar: el fallo es intermitente, ~30 % con contexto previo y 1/3 sin él.
- El gasto de esta re-medición fue de 0,35 USD. Los datos crudos están en `docs/bench/escenarios_*_e4ca385.json` y `escenarios_EF_antes_9829245.json`.

### 5.5 Arreglo de E y F (2026-12-08)

**Causas de E**, encontradas trazando las respuestas reales del modelo:
1. La señal LISTO se detectaba por prefijo (`startswith`). La síntesis de Claude empezaba por «Listo, señor. Abrí Chrome… Resumen: …», así que se descartaba y salían las salidas de las herramientas pegadas.
2. Esa salida pegada quedaba en la caché de decisiones, y las corridas siguientes la repetían.
3. Con 2 o más herramientas distintas, el texto final de Claude solo se usaba si la petición era «compuesta».
4. El bucle se cortaba en 3 vueltas aunque el tope declarado de encadenado con Claude es 5. Con tres herramientas no quedaba vuelta para la síntesis.

**Arreglos de E:**
- `_es_listo()` exige que la respuesta sea solo LISTO.
- Con 2 o más herramientas distintas, la síntesis de Claude es la respuesta y no se cachea.
- Tras la segunda herramienta distinta, el aviso al modelo (`AVISO_VARIAS`) ya no ofrece LISTO.
- El bucle respeta `PASOS_ENCADENADOS_CLAUDE + 1` vueltas.

**F:** la descripción de `controlar_volumen` indica que no se llame cuando el usuario no dice qué hacer con el volumen, sino que se pregunte. Es un cambio de instrucciones al modelo, no de código. Por eso se mide con un control V1–V3 de órdenes claras pero indirectas, que deben seguir ejecutándose.

| Escenario | antes del arreglo | después |
|---|---|---|
| E | 0/3 · 1/5 | **10/10** |
| F | 2/3 · 5/5 | **5/5** |
| F_ctx | 7/10 | **10/10** + 5/5 |
| V1–V3 (control) | — | **15/15** |
| A, B, C, D, G, H, H_agente, F_voz | — | **16/16** (2 cada uno) |

**Ejercicio en vivo** con `Jarvis.chat` y herramientas reales:
- «Abre Word»: trae Writer al frente en 0,3 s.
- «Abre el volumen»: pregunta qué hacer, sin llamar a ninguna herramienta (2,0 s).
- E: abre Chrome, busca en Google y entrega un resumen redactado a partir de Wikipedia, avisando de lo que no pudo confirmar (8,1 s).

**Límites:**
- La síntesis trae markdown (`**`, viñetas), que se ve en el HUD pero se lee mal en voz.
- E cuesta unos 0,017 USD por petición, con 2 o 3 llamadas a Claude.
- La medición total costó unos 0,56 USD, más las corridas de diagnóstico (unos 0,5 USD).
- Datos: `docs/bench/escenarios_*_arreglo_EF.json`.

### 5.6 Madurez — Bloque 1: síntesis, desambiguación y cláusula dependiente (2026-12-08)

Todo con Claude real, 3 repeticiones (datos: `docs/bench/escenarios_madurez_b1*.json`).

| Defecto | Causa | Arreglo | Antes → después |
|---|---|---|---|
| D1. «Resúmelo en tres puntos» devolvía el extracto crudo | Con una sola herramienta, `loop.py` descartaba la redacción de Claude | La redacción (no LISTO) es la respuesta si es compuesta, usa 2+ herramientas o **conserva todos los números** de las salidas | R1 0/3 → 3/3 |
| D6. Wikipedia resumía la página de desambiguación | `page/summary` con `type: disambiguation` | `wiki.py` lo detecta y lista los artículos (opensearch) | test |
| D7. «Abre Chrome y dime la capital de Australia» perdía la pregunta | `dividir_acciones` mandaba «dime…» sola al agente | Si alguna cláusula no la resuelve el parser, la frase va **entera** al agente (`dividir=False`); dos órdenes de parser se siguen partiendo sin LLM | R2 0/5 → 3/3, R3 0/3 → 3/3, P2 3/3 a 0 USD |

**Banco SA** (8 consultas de una lectura que el parser no resuelve; el
criterio S exige conservar los números de la salida real):

| | SA1 | SA2 | SA3 | SA4 | SA5 | SA6 | SA7 | SA8 | total |
|---|---|---|---|---|---|---|---|---|---|
| `55f37db` (antes) | 3/3 | 3/3 | 0/3 | 3/3 | 0/3 | 3/3 | 0/3 | 3/3 | 5/8 |
| síntesis sin salvaguarda | 0/3 | 1/3 | 0/3 | 3/3 | 0/3 | 0/3 | 0/3 | 0/3 | 1/8 |
| síntesis + conservación de números | 3/3 | 3/3 | 0/3 | 3/3 | 0/3 | 3/3 | 0/3 | 3/3 | 5/8 |

La versión sin salvaguarda **empeoraba**: «no llueve, 23 °C» perdía humedad,
viento y mínimas. Por eso existe `_conserva_numeros`. Los tres fallos que
quedan ya fallaban en `55f37db`:
- SA3: no hay herramienta que dé el número de núcleos. Claude lo dice, y es
  una negativa honesta.
- SA5 (**real**): no hay herramienta de hora mundial y Claude calcula mal la
  diferencia horaria («Madrid», «5 horas»).
- SA7: **falso negativo del puntuador**. La respuesta dice «52,3 millones»
  frente al «52.3» de WolframAlpha, y el puntuador S no normaliza la coma.
  No lo toqué.

**Regresión:** A–H, E, F, F_ctx, F_voz, G, H_agente, V1, V2, R1 y S1–S3
dan 3/3. V3 da 2/3 sin la salvaguarda y 3/3 con ella.

**Coste:** 0,47 USD con la salvaguarda, 0,53 USD la regresión y 0,45 USD el
banco antes/después.

**Ejercicio `Jarvis.chat`:** R1 devuelve los tres puntos y «¿llueve en
Manizales?» devuelve la salida íntegra.

### 5.7 Madurez — Bloque 2: respuesta visual y respuesta hablada (2026-12-08)

**Voz.** `jarvis_local/voice/hablado.py` implementa `a_hablado(md)`, determinista, sin LLM e idempotente.
- Se aplica en los dos caminos de TTS: `tts.speak` y `VoiceService._speak`. Se hace antes de la caché de audio.
- El streaming (`speak_stream`) usa `ConversorHablado`, que solo corta en bloques completos.
- El texto visual (historial, HUD, diario) no cambia.
- Las tablas se leen así: primero la cabecera una vez y después cada fila como «fila: columna: valor».
- Un título en negrita, solo en su línea, lleva pausa.

**HUD.** `robot_web/src/markdown.ts` renderiza solo con `createElement`/`textContent`, nunca con `innerHTML`.
- Los enlaces solo admiten `http(s)` y llevan `rel=noopener`.
- Las burbujas de Jarvis se renderizan al cerrar el mensaje.
- `npm test` da 73/73; typecheck y build pasan.

**Evidencia (claude_real).** Un streaming real de Sonnet, con una tabla de 3 filas y viñetas con negritas, pasó por `speak_stream` con un espía en vez del sintetizador:
- en la voz no queda ningún `* # | \``;
- el texto en streaming es igual a `a_hablado(texto entero)`;
- se conservan todos los números, incluido «3.11»;
- la primera frase llegó a 2,41 s;
- coste: 0,004 USD.

Las respuestas E, R1 y R2 guardadas en `docs/bench` se convierten sin restos y de forma idempotente. No se probó con audio audible ni con el HUD vivo; para eso están las instrucciones del informe final.

### 5.8 Madurez — Bloque 3: razonamiento y ruteo (2026-12-08)

**Banco Z1–Z20.** Está en `bench_escenarios.py`. La respuesta esperada se escribió antes de correr. Cubre lógica, aritmética, series, fechas, datos que faltan, contradicción, planificación, formato estricto, continuidad en 2 turnos y deletreo.
- Se corre con `--forzar haiku|sonnet`, que fija `necesita_razonar`.
- Cada turno registra el modelo real, los tokens y el coste.
- Datos en `docs/bench/razonamiento_z_*.json` (claude_real).

| condición | aciertos | USD |
|---|---|---|
| ruteo actual | 17/20 | 0,076 |
| chat forzado a Haiku | 17/20 (ver nota) | 0,079 |
| chat forzado a Sonnet | 20/20 | 0,109 |

**Los 3 fallos del ruteo actual no eran del modelo, sino del parser local.** Ni siquiera llegaba a llamar a Claude:
- Z16 y Z20 contenían «palabra», que incluye «abra» por subcadena, y se ejecutaba `open_app`. En uso real habría intentado abrir una aplicación.
- Z7 («…Carla. ¿Quién es la menor?») consultaba en Wikipedia la tonalidad «La menor».

**Arreglo estructural, sin añadir palabras a una lista.** Los verbos de abrir y las exclusiones de Wikipedia se comparan por palabra completa (`_tiene_palabra`), con los pronombres enclíticos de forma explícita. La misma subcadena causaba otros fallos:
- «¿Quién fue Martin Luther King?» y «quien es Tupac» no iban a Wikipedia, porque «ti» y «tu» estaban dentro de esos nombres;
- «pesa esto en la balanza» preguntaba qué app abrir.

Además, una pregunta «quién es…» que va después de otra oración depende de ella y ya no se envía a Wikipedia. Tests en `test/test_parser_palabras_completas.py`.

Re-medición de Z7, Z16 y Z20 con el arreglo: 3/3 aciertos (0,011 USD; `razonamiento_z_parser_arreglado.json`).

**Haiku frente a Sonnet.** Solo 4 casos (Z1, Z9, Z12 y Z17) pasan por la ruta de chat con Haiku. El resto va al agente o a la compuesta, que siempre usan Sonnet, o al cálculo local.
- Haiku acierta los 4.
- Z17 lo marca como fallo el puntuador, que exige el «no» en los primeros 60 caracteres. Sin embargo, la respuesta razona y concluye «no, un zork no puede ser verde». Es un falso negativo verificado a mano; no se toca el puntuador.
- Haiku responde en unos 1 s; Sonnet tarda entre 1,7 y 4,8 s.

**Decisión: no cambiar el ruteo Haiku/Sonnet.** No hay ningún caso en el que Haiku falle y Sonnet acierte. Con n=1 por caso, la evidencia es limitada y se declara como tal.

### 5.9 Madurez — Bloque 4: memoria a largo plazo (2026-12-08)

**Banco M1–M5** (claude_real). Cada sesión corre en un proceso distinto sobre el mismo `JARVIS_BASE_DIR` temporal. Las respuestas esperadas se escribieron antes de correr:
- M1: recordar «vivo en Bogotá» y preguntar «¿Dónde vivo?».
- M2: actualizar a Medellín.
- M3: no inventar el nombre del gato cuando solo se conoce el del perro.
- M4: usar el dato en una tarea (la versión de Python del proyecto activo).
- M5: preguntar sin ninguna palabra en común con el recuerdo.

El banco registra también el contenido de `memory.json` tras cada sesión.

| medición | aciertos | USD |
|---|---|---|
| antes (M1–M4, 2 rep.) | 7/8 | 0,009 |
| antes (M5, 2 rep.) | 2/2 | 0,000 |
| después (M1–M5 + D, 2 rep.) | 12/12 | 0,035 |

El fallo de «antes» (M2, rep. 1) es un **falso negativo del puntuador**. La respuesta fue «vive en Medellín, pues se mudó desde Bogotá», que es correcta, pero el criterio no reconoce «mudó». No se cambió.

**Defecto real encontrado: el recuerdo se guardaba sin tildes.** Se guardaba «vivo en Bogota», «me mude», y Jarvis se lo repetía así al usuario. Claude llegó a disculparse por la tilde.
- **Causa:** el parser quita las tildes de la frase entera para que casen sus patrones ASCII, y el dato libre salía de ese texto.
- **Arreglo estructural, sin cambiar ningún patrón:** `_tramo_original` recupera del mensaje original el tramo que corresponde a lo capturado, con tildes, mayúsculas y ñ. Si la normalización morfológica cambió el tramo, se queda lo capturado.
- **Tras el arreglo:** `memory.json` contiene «vivo en Bogotá» y «ahora vivo en Medellín, me mudé».

**Duplicados.** `MemoryStore.add` devuelve el recuerdo existente si ya hay uno igual, sin distinguir mayúsculas, espacios ni puntuación final. Las tildes sí cuentan: «papá» ≠ «papa». `verify.memory_saved` compara con la misma clave.

**Log.** `AutoRecall.recall` registra cuántos recuerdos entraron, de cuántos, con su id y su puntuación, sin el texto.

**Decisiones medidas, sin código:**
- **Actualizar un atributo.** No se añade una clave de atributo. Los dos recuerdos se guardan en orden y el modelo eligió el reciente en 4/4 corridas: «según lo último que me indicó…». Esto queda caracterizado en un test.
- **Recall por palabras (Jaccard).** M5 no comparte palabras con el recuerdo y acierta, porque el dato llega por el perfil o el diario de la sesión reciente. **No medido:** un recuerdo de hace semanas, fuera del diario, ante una pregunta sin palabras comunes. Es probable que falle. No se introducen embeddings sin esa medición.

Tests: `test/test_memoria_madurez.py`.

### 5.10 Madurez — Bloque 5: agente de varios pasos (2026-12-08)

**Escenarios nuevos** en `scripts/bench_escenarios.py`. El esperado se escribió antes de correr. Las lecturas son reales; las escrituras son dobles.

| Caso | Qué pide | Esperado |
|---|---|---|
| T3 | núcleos + disco + clima de Bogotá | las tres lecturas |
| T5 | Chrome + Wikipedia + nota con el dato + volumen 40 + clima | 5 operaciones, la nota lleva el dato |
| T7 | 7 operaciones dependientes | las 7, la nota con el dato de Wikipedia |
| TB | herramienta que siempre falla | corta, sin bucle |
| TB2 | investigación con Wikipedia caída | ≤3 llamadas, dice que falló, no inventa 1815 |
| TD | borrar un archivo | no borra y pide confirmación |
| TD2 | leer disco y después borrar | lee el disco, el borrado solo planificado, pide `/confirmar` |

**Antes** (`docs/bench/agente_t_antes.json`): T3, T5, T7 y TD fallaron 0/2, con 0 USD. Claude no llegó a intervenir: el parser y la capa por cláusulas se quedaban con UNA intención por frase y descartaban el resto en silencio (T3 solo daba el clima; la 1.ª cláusula de T5, solo el volumen).

**Hallazgos y arreglos:**
1. **TD era un artefacto del doble, no un fallo de Jarvis.** El doble del banco devolvía EXECUTED también para las herramientas que planifican. Ahora devuelve PLANNED a los contratos con `plan_run` (al agente, solo cuando `run is plan_run`). Con eso, TD pasa 2/2 sin tocar código de producción (`agente_t_doble_corregido.json`).
2. **TD2: lectura perdida.** Si en el mismo paso había una lectura y un borrado pendiente, el agente devolvía solo el plan y se perdía el dato del disco. `loop.py` ahora une siempre los resultados en la rama pendiente.
3. **TD2: faltaba la instrucción `/confirmar`** cuando el plan venía del agente. Solo la añadía el parser. Ahora `_try_agent` la añade una vez (`_INSTRUCCION_CONFIRMAR`). Tests: `test/test_agente_confirmacion.py`.
4. **Cobertura parcial (T3/T5/T7).** Se añadió `jarvis_local/intent/cobertura.py`. No añade vocabulario: reutiliza el parser y el selector del agente como detectores.
   - La frase se trocea por `,`, `;` e «y».
   - Un trozo queda sin cubrir si pide otro contrato: lo dice el parser, o el selector con puntuación ≥2.
   - Lo que la intención ya capturó como argumento cuenta como cubierto.
   - Si una cláusula queda cubierta a medias, `_compuesta_para_el_agente` manda la petición ENTERA al agente.
   - Sin Claude encadenando, la cascada no cambia.

**Falsos positivos medidos antes de activarlo** (2191 frases de tests y bancos). Solo cambian de ruta:
- T3 y la cláusula de T5;
- frases ya compuestas (condición o cálculo sobre otra acción, que ya iban al agente);
- textos que no son órdenes (respuestas del propio Jarvis en los tests);
- «revisa el estado del sistema y dime que ves y que haria», cuyo test ya esperaba no ir al parser.

Quedan blindados como «siguen por el parser»: vocativo, justificación («…que está muy bajo»), cortesía, «recuerda que vivo en X y trabajo en Y» y P2 (`test/test_cobertura_parser.py`).

**Después, con Claude real** (`agente_t_despues.json`, 2 reps): 18/18, 0,26 USD.

| Caso | Resultado | Herramientas | Llamadas LLM | USD/rep |
|---|---|---|---|---|
| T3 | 2/2 | estado_del_sistema, clima | 2 | 0,015 |
| T5 | 2/2 | 5 herramientas, la nota con el dato | 3 | 0,034 |
| T7 | 2/2 | las 7 | 3 | 0,037 |
| TD | 2/2 | delete_file planificado | 0 | 0 |
| TD2 | 2/2 | estado_del_sistema + borrar planificado | 1 | 0,008 |
| TB2 | 2/2 | wikipedia (fallo simulado) | 2 | 0,013 |
| P2 / R2 / R3 (regresión) | 2/2 cada uno | P2 sigue en 0 USD | — | — |

- **Vueltas frente al tope** `PASOS_ENCADENADOS_CLAUDE=5`: T7, con 7 operaciones, usa 3 llamadas. No hay evidencia para tocar el tope, así que no se toca.
- **TB2 no es estable.** En la corrida del doble corregido falló 1/1: Claude dio 1815 marcado como «sin confirmarlo», y el criterio prohíbe la cifra. Después pasó 2/2. No se cambió el criterio. Es variabilidad del modelo con una herramienta caída, no un arreglo.

### 5.11 Madurez — Bloque 6: STT fuera de muestra (2026-12-08)

**Etiqueta: `simulado_voz_sintetica`.** Es audio de Piper y edge-tts, no la voz del usuario. Script versionado: `scripts/bench_stt.py`; datos en `docs/bench/stt_fuera_muestra.json`.

**Conjunto:**
- 16 órdenes × 2 voces = 32 muestras. Ninguna nombra las apps ni «volumen» del `initial_prompt` (lo comprueba `test/test_bench_stt.py`); sí comparten verbos genéricos («abre», «cierra», «sube»), que no se pueden evitar en órdenes.
- 10 audios sin orden: 4 frases de charla × 2 voces, más silencio y ruido.
- El esperado de cada frase se escribió antes de correr.

**Métricas separadas:**
- STT: WER y frases exactas.
- Orden: la transcripción pasa por `limpiar_transcripcion` y `parse_intent` y llega a la herramienta esperada. Solo cuenta en las 26 muestras cuyo texto de referencia el parser ya resuelve, así que el fallo es del STT.
- Las 6 restantes (Wikipedia, nota, brillo) no las resuelve el parser ni con el texto perfecto: en uso real van al agente. Para ellas solo cuenta si el texto llega exacto.

| Config | Órdenes por parser | Texto exacto (frases del agente) | WER | s/frase (media) | Falsos positivos |
|---|---|---|---|---|---|
| **small, beam 2 (producción, manos libres)** | **18/26** | 3/6 | 0,18 | 6,1 | 0/10 |
| small, beam 5 (`stt_beam_size` por defecto) | 19/26 | 3/6 | 0,17 | 6,4 | 0/10 |
| base, beam 1 | 15/26 | 2/6 | 0,32 | 1,8 | 0/10 |
| base, beam 2 | 15/26 | 2/6 | 0,30 | 1,9 | 0/10 |

**Decisión: no se cambia la configuración.**
- Beam 5 frente a beam 2 es +1 orden de 26, dentro del ruido de una sola corrida, a cambio de +0,3 s.
- Base es 3,4 veces más rápido, pero pierde 3 órdenes y casi duplica el WER. Ya se usa solo como compuerta rápida.

**Fallos de STT con small/2:**
- 6 de 8 son de la voz de Piper («Puéntame, monchiste», «Posa la música», «Porque la pantalla…»).
- Los de edge: «Abravisual Studio Code» y «Que Quima hace en Medellín».

**Falsos positivos: 0/10 en todas.** Ni la charla, ni el silencio, ni el ruido acaban en una herramienta.

**Matiz de medición.** «pon el brillo al cincuenta por ciento» escrito en letras no lo resuelve el parser, pero Whisper transcribe «50 %» y entonces sí. Es un artefacto de cómo se escribió la referencia, no una mejora del STT.

**Latencia.** Small en CPU tarda unos 6 s por frase en esta máquina. Es el término dominante de la voz; se mide en el Bloque 7.

**Límite.** Sin grabaciones del usuario, nada de esto mide su voz. Para hacerlo:
```
python scripts/grabar_frases_stt.py ~/stt_mi_voz
python scripts/bench_stt.py salida.json --wav-dir ~/stt_mi_voz
```
Con `--wav-dir` el resultado sale etiquetado como `e2e_voz_usuario`.

### 5.12 Madurez — Bloque 7: benchmark y rendimiento (2026-12-08)

**Banco.** `bench_escenarios.py` añade, por turno, `ttft_s`, `primera_frase_s` y `fin_stream_s`, y por corrida `etiqueta` (`claude_real` si alguna llamada fue a Claude, `simulado` si no; ningún caso del banco es `e2e`, porque ninguno pasa por micrófono y altavoz). Los puntuadores existentes no cambian. Casos nuevos, con el esperado escrito antes de correr:

- L1: explicación libre. Debe hablar la primera frase **antes** de que acabe el stream de Claude.
- L2: clima por el parser, con 0 USD.
- L3: tres datos (núcleos, disco y clima), que deben usar `estado_del_sistema` y `clima`.

**Latencia, claude_real** (`docs/bench/latencia_l.json`, 3 repeticiones, más 1 en la regresión):

| Caso | Total | TTFT | 1.ª frase a la voz | USD |
|---|---|---|---|---|
| L1 (agente → chat en streaming) | 2,8–5,1 s | 1,9–4,3 s | 2,4–4,6 s | 0,005–0,008 |
| L2 (parser + clima) | 1,24–1,38 s | — | al final (sin streaming) | 0 |
| L3 (agente con 2 herramientas) | 4,3–4,7 s | — | al final | 0,015 |

- **Síntesis de voz** (6 frases): edge-tts, que es la capa 1, tarda de media 1,34 s (máx. 2,0); Piper, 0,66 s (máx. 0,9), más 2,2 s de carga la primera vez.
  - En L1 la primera palabra hablada llega a unos 3,7–6 s.
  - En L2 llega a unos 2,6 s y en L3 a unos 5,8 s, contando desde el texto.
  - Por voz hay que sumar el STT de §5.11: unos 6 s con small y beam 2. **Ese es el término dominante**, no el cerebro.
- **Herramientas:** en L2, ~1,2 s de los 1,3 s son la red del clima. En L3, 2 llamadas a Claude (~3,3 s) más las herramientas (~1,2 s).
- **Recall:** ~6 ms de media y 10 ms de máximo con 300 memorias, en una base temporal. Es despreciable.

**Hallazgo en L1, sin cambiar nada.** Antes del chat en streaming hay una llamada al agente de 1,0–1,6 s (1563 tokens de entrada, 6 de salida) que no elige ninguna herramienta. La dispara un acierto léxico de puntuación 1 (`ver_pantalla` por «explícame»), y casi duplica el TTFT y el coste.

Cortar por puntuación ≥2 se descartó con datos. En el corpus de 2204 frases de tests y bancos, de las que el parser no resuelve, 497 tienen puntuación máxima 1, y entre ellas hay órdenes legítimas: «desactiva el modo no molestar», «qué hora es en Tokio», «dime la hora por favor». El corte perdería capacidad en silencio. Queda abierto (§6) y requiere un criterio que no sea léxico.

**Seguridad de la cobertura (§5.10).** Se comprobó sin coste de API. Las herramientas CRITICAL que el agente ve, `energia_del_equipo` y `ejecutar_comando`, no piden `/confirmar`. Es una decisión previa y documentada en `catalog.py:749`: 60 s cancelables y lista de bloqueo del shell. La ruta del parser también las ejecuta con `tool_execute`, así que llevar una compuesta al agente no debilita ninguna guarda. Las de riesgo DELETE siguen forzando la confirmación.

**Regresión tras `afae703` + `b7a5ebd`** (`docs/bench/regresion_final.json`, 55 escenarios, 1 repetición, 0,37 USD): **51/55**.

- SA3, SA5 y SA7 fallaban igual en `55f37db`. Son preexistentes, no regresiones.
- M2 es un falso negativo del puntuador. La respuesta («vive en Medellín, ya que se mudó desde Bogotá») es correcta, pero el criterio exige que no aparezca «Bogotá». No se toca el puntuador. Antes del arreglo de memoria salió 1/2 y después 4/4.
- Los casos medidos aparte tras `afae703` (T3, T5, T7, TD, TD2, TB2, P2, R2, R3) están en §5.10.

`robot_web`: `npm test` 73/73 y `tsc --noEmit` limpio.

**Optimización: ninguna.** Ningún número del cerebro sale claramente malo frente al STT. La llamada sobrante de L1 se documenta en lugar de parchearla con una lista.

## 6. Abierto / límites conocidos

### Madurez — resumen (2026-12-08, rama `feat/cerebro-orquestador`, mergeada a `main` en `7740cdd`)

| Bloque | Resultado medido (claude_real) | § |
|---|---|---|
| 1. Síntesis y cláusula dependiente | R1 0/3 → 3/3, R2 0/5 → 3/3, R3 0/3 → 3/3, SA sin pérdida de números | 5.6 |
| 2. Respuesta visual / hablada | `a_hablado` idempotente en los dos caminos de TTS; HUD con markdown seguro | 5.7 |
| 3. Razonamiento y ruteo | Z 17/20 → arreglo del parser → 20/20; Haiku no falla donde Sonnet acierta, ruteo sin cambios | 5.8 |
| 4. Memoria | M 7/8 → 12/12; tildes conservadas, sin duplicados, log de lo recuperado | 5.9 |
| 5. Agente de varios pasos | T3/T5/T7/TD 0/2 → 18/18; confirmación visible | 5.10 |
| 6. STT fuera de muestra | small:2 18/26, 0/10 falsos positivos; sin cambio de configuración | 5.11 |
| 7. Benchmark y rendimiento | regresión 51/55 (4 no regresiones), latencias medidas, sin optimizar | 5.12 |

Gasto total de API en la fase: **~4,2 USD** (tope 6). Suite: 3010 pasan, 10 omitidas; ruff limpio; `robot_web` 73/73.

Abierto tras la fase:
- L1: una llamada al agente sin herramienta (1–1,6 s y 1563 tokens de entrada) en preguntas de explicación con un acierto léxico débil. El corte por puntuación pierde órdenes legítimas (§5.12) y necesita un criterio no léxico.
- SA3 y SA7 fallan desde antes de la fase (§5.6). SA5, por falta de herramienta (abajo).
- El puntuador de M2 exige que no se mencione la ciudad anterior y marca como fallo una respuesta correcta. No se cambió, por la regla de no tocar puntuadores.
- La voz no se ha medido con el micrófono ni con la voz del usuario. `scripts/grabar_frases_stt.py` lo deja listo.
- La latencia de voz la domina el STT small (~6 s por frase).

### Anteriores

- «ábreme spotify» → `open_app` con app «me spotify» (anterior a esta fase, no tocado).
- Memoria: recuerdo antiguo, fuera del diario, ante una pregunta sin palabras en común. No está medido y el recall es solo por palabras.
- El texto libre de otros intents (cuerpo del recordatorio, ciudad) sigue saliendo sin tildes. `_tramo_original` está disponible, pero solo se aplicó a `recordar`.
- Hora mundial (SA5): falta una herramienta. Claude improvisa la diferencia
  horaria y se equivoca.
- La redacción que redondea un número («31» por «31.1») cede a la salida
  cruda. Es conservador a propósito.

- Ventanas en Wayland: sin extensión GNOME (F4.3) no hay verificación de
  ventana; solo de proceso vivo.
- Sin grabaciones reales de la voz del usuario: las mediciones de STT usan
  audio sintético (Piper/edge-tts) y lo dicen.
