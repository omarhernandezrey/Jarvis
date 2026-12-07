# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Removed
- **Ollama se elimina por completo.** Claude es el único cerebro (agente y chat); las
  respuestas rápidas, el parser y las órdenes encadenadas siguen sin LLM. Sin Claude
  (sin key, sin red, tope agotado o pausa tras fallos) el chat responde «No tengo
  conexión con Claude, señor: …motivo…» y el arranque no aborta. Se conservan el
  presupuesto diario, el reparto Haiku/Sonnet y `ultimo_proveedor`. Se eliminan el
  cliente Ollama, los embeddings (la memoria y la selección de herramientas son
  léxicas), el precalentado, la salida estructurada y sus tests, scripts y servicio.
  `doctor` marca NO si falta la API key. Riesgo: el selector léxico puede no activar
  herramientas con frases muy coloquiales.

### Added
- **Se puede interrumpir a Jarvis de viva voz (barge-in).** Mientras habla o piensa, di
  «Jarvis», «para», «espera», «silencio», «cállate» o «stop»: calla, deja de generar y el
  robot pasa a escuchar; con «Jarvis, mejor dime el clima» además atiende la orden nueva.
  Sin cancelación de eco: mientras suena su voz el umbral de voz sube al nivel medido de
  su eco x `voice.interrumpir_factor` (2), y lo transcrito se descarta si más del 60 % de
  sus palabras son lo que él iba diciendo en ese tramo. Clave `voice.interrumpir`
  (`manos_libres.py`, `voice_service.py`, `chat_service.py`, `ui/robot/runtime.py`).
  Límite medido: la frase se detecta al acabar de decirla, pero el corte espera a Whisper
  (`small` en CPU: segundos, no los <600 ms buscados).
- **Plan «regeneración» integrado** (Fases 2–10; límites en README, «Límites conocidos»):
  - Memoria persistente (`tools/memoria.py`): perfil, diario con resumen de sesión y
    `que_recuerdas`/`ver_memoria`/`olvidar` solo por el parser (`llm_visible=False`); `olvidar`
    pide `/confirmar` y no borra `history.json` ni los logs. Claves `memory.perfil`,
    `memory.contexto_max_tokens`, `memory.resumen_sesion`.
  - Cerebro híbrido local/nube (`claude.clasificador`), icono ☁ en la tablet, `preparame_el_dia`
    y `correos_recientes` (Gmail solo lectura; autorizar con `python -m jarvis_local.tools.gauth`).
  - Emoción en voz y cuerpo: etiqueta `[emocion:...]`, gesto del robot, prosodia y voces por
    nombre (`voice.voz`). La clonación de voz NO está disponible.
  - Proactivo (`proactivo.py`): reuniones, pausa con `xprintidle`, CI y no molestar.
  - Cámara opcional (`vision.camara: false`, requiere `opencv-python-headless`); visión con zona
    señalada y visión continua opcional (`vision.continua: false`).
  - Tarjetas de la tablet: clima, agenda, correos, código, gráfico, imagen, memoria y plan.
  - Copiloto de Claude Code: `jarvis-avisa`, `avisos.py`, `scripts/claude-code-hook.sh` (no se
    modifica la config del usuario).
  - Personalidad en el prompt y ritual de arranque (`arranque.ritual`).
  - `--demo` pasa a ser el guion de ~30 s; el ciclo antiguo es `--estados`.
    `scripts/grabar_demo.sh` (ffmpeg + pactl).
  - Sin verificar en uso real: cámara y micrófono reales, Gmail/Calendar reales sin autorizar,
    corte del barge-in ~5,7 s medido (objetivo <600 ms), demo sin grabar.
- **Jarvis escucha manos libres.** El robot oye «Jarvis, …» todo el rato y contesta en
  voz alta (`jarvis_local/voice/manos_libres.py`): segmenta frases completas con suelo de
  ruido adaptativo y pre-roll, transcribe con whisper y aplica la palabra de activación;
  «Jarvis» solo → «Te escucho»; ventana de seguimiento de 6 s. Se pausa con el 🎤 y, si
  `voice.interrumpir` está apagado, mientras Jarvis habla o el chat está ocupado. Claves `voice.escucha_continua`, `voice.seguimiento_s`.
- **El chat va dentro de la pantalla de la tablet** (proyección `matrix3d` por fotograma,
  `robot_web/src/pantallaChat.ts`), con el robot ENTERO sosteniéndola (ventana 480×720,
  cabe en monitores de 768 px).

- **Jarvis es un robot flotante.** Un robotcito 3D (Blender → three.js en
  QtWebEngine, `jarvis_local/ui/robot` + `robot_web/`) siempre encima de las
  demás ventanas. Pasea solo por la pantalla (descansa, acelera y frena suave;
  se detiene si está ocupado o con el chat abierto), se arrastra con el ratón y
  con un clic saca una tablet con el chat (texto y micrófono por el mismo
  `VoiceService`). Actúa los estados reales (escucha/piensa/habla), el reactor
  late con el audio y los recordatorios llegan como aviso y en voz alta.
  `--quieto` lo deja fijo; `--estados` recorre los estados (antes `--demo`).
- **Visión de pantalla bajo demanda** (`ver_pantalla`, intención `see_screen`):
  «¿qué ves en mi pantalla?» captura por xdg-desktop-portal (temporal, siempre
  borrado), reescala a ≤1568 px, la envía como JPEG a la API de Claude
  (`ClaudeClient.preguntar_con_imagen`, modelo `claude.vision_model` opcional) y
  responde en español. Solo se envía a Anthropic cuando se pide; sin key, sin crédito
  o sin portal da un error accionable. Reemplaza el punto de conexión desactivado de
  `jarvis_local/ui/robot/vision.py`.

- Voz en el HUD: un clic y Jarvis corta solo. El botón de micrófono ya no
  exige un segundo clic: `jarvis_local/voice/escucha.py` detecta el fin de la
  frase (1,2 s de silencio después de haber oído voz, con el suelo de ruido
  medido en la propia grabación), avisa «No te oí» si nadie habla en 6 s y
  tiene un tope de 30 s. Un segundo clic envía ya; `Esc` cancela sin
  transcribir. Abrir el micrófono calla a Jarvis para que no se grabe a sí
  mismo.
- Antes de transcribir, el audio se recorta y se sube de volumen (tope ×20):
  el micrófono integrado entrega la voz muy baja. Whisper recibe vocabulario
  de contexto y respeta `voice.stt_language` y `voice.stt_beam_size`; las
  frases que inventa en silencio («Subtítulos realizados por…») se descartan.
  El modelo se precarga al abrir el HUD.
- `logs/voz.jsonl`: una línea por intento de escucha (duración, nivel, pico,
  suelo de ruido, motivo de fin, segundos de transcripción, texto o motivo de
  descarte). Nunca guarda audio.
- `voice.stt_input_device` (opcional) elige el micrófono; por defecto, el del
  sistema.
- Peticiones compuestas al agente. Con Claude disponible y
  `agent.encadenar_con_claude: true`, una frase con una condición o un cálculo
  sobre el resultado de otra acción («…; solo si está nevando cuéntame un
  chiste», «…y dime cuánto es multiplicada por 3») ya no la toma el parser ni
  la capa instantánea: va entera al agente (`es_compuesta` en
  `intent/parser.py`). Sin Claude o con el encadenado apagado, todo sigue como
  antes. Las frases simples y las dos acciones independientes («dime el clima
  y luego abre Chrome») se siguen resolviendo sin modelo: el harness de
  enrutado da lo mismo antes y después (60/63, 36 por parser).
- En una petición compuesta, el texto que Claude devuelve en la segunda
  llamada del encadenado (la conclusión: el cálculo, o la condición que no se
  cumple) es la respuesta del turno, sin ninguna llamada adicional. Ese aviso
  lleva la fecha y la hora. En una petición simple la respuesta sigue siendo
  la salida de la herramienta, tal cual. Las compuestas no usan la caché de
  decisiones.
- Claude: medición y presupuesto del gasto.
  - Se captura `usage` de cada respuesta (entrada, salida, escritura y lectura
    de caché), también en streaming, y se estima su costo con los precios de
    `claude.precios_usd_por_mtok`.
  - `logs/decisions.jsonl` y `logs/trace.jsonl` registran proveedor, modelo,
    tokens, costo y segundos de cada llamada al modelo (Claude u Ollama).
  - Contador persistente por día y por mes en `data/claude_usage.json`
    (escritura atómica con `filelock`, compartido entre CLI y HUD).
  - `claude.presupuesto_diario_usd` / `claude.presupuesto_mensual_usd`: al
    alcanzarlos Claude se pausa hasta el día o el mes siguiente, JARVIS sigue
    con Ollama y avisa una sola vez.
  - `/estado` y `jarvis doctor` muestran lo gastado hoy, en el mes y lo que
    queda; con el presupuesto agotado el doctor no gasta su petición de prueba.

- Evaluación del agente Claude vs Ollama: `python -m jarvis_local.eval.comparar
  salida.json` (`JARVIS_NO_CLAUDE=1` para medir solo Ollama) recorre
  `eval/cases_agente.py` (24 peticiones de herramienta dichas de forma
  indirecta y 12 de pura conversación) y mide acierto de herramienta, de
  argumentos, latencia, tokens y costo.
- `agent.encadenar_con_claude` (apagado por defecto): con Claude, el agente
  ve el resultado de la herramienta y puede pedir UNA más cuando la petición
  lo exigía («mira el clima de Cali; si llueve ponme un recordatorio»). Tope
  de 2 pasos, nunca repite la misma llamada, una acción de riesgo sigue
  cortando en plan → confirmación y Ollama nunca encadena. Medido con Claude
  real: 4/4 peticiones dependientes encadenadas, 0/20 simples con una
  herramienta de más; cada turno con herramienta cuesta el doble
  (≈ USD 0,0005 en vez de 0,00026).
- `contar_chiste` acepta un tema («un chiste de programadores»): elige entre
  los chistes guardados de ese tema (programación, animales, matemáticas).
- README: tabla antes/después de Claude (latencia, tokens y costo por tipo
  de turno) y lista de lo no verificado con sus pasos manuales (HUD en
  pantalla, voz, aviso de presupuesto hablado, Windows).

### Removed
- El HUD de escritorio: orbe, HUD pro (`hud_pro/`, `hud_pro_runtime.py`,
  `hud_pro_adapter.py`, `hud_select.py`) y HUD QML (`ui/hud/qml`, shaders,
  `app.py`, `services.py`), con sus scripts y tests. `python -m
  jarvis_local.ui.hud`, `/desktop`, el lanzador y `jarvis.service` abren ahora
  el robot. Los servicios que lo alimentan (ViewModel, ConversationModel,
  ChatService, VoiceService) se quedan; sus tests pasan a
  `test/test_servicios_jarvis.py`.

### Fixed
- El robot ya no sale cortado: se quitó la máscara elíptica de la ventana y el encuadre
  mide todas las poses (`robot_web/src/encuadre.ts`), no solo el reposo.
- `buscar_archivos` resuelve las carpetas dichas de palabra igual que
  `listar_archivos` (`~/Descargas`, «descargas», «Documentos» sin duplicar la
  carpeta); sigue bloqueando lo que queda fuera de las carpetas permitidas.
- Tests: el fixture `jarvis_mock` ya no necesita Ollama vivo.
- `listar_archivos` entiende las carpetas dichas de palabra: «Descargas»,
  «descargas», «~/Descargas» o «Documentos» abren la carpeta real del
  usuario (antes «Documentos» buscaba `Documentos/Documentos` y `~` no se
  expandía, así que el segundo paso de un encadenado fallaba con «La ruta no
  existe»). El filtro de carpetas permitidas no cambia.
- El test del encadenado comprueba el valor por defecto del código y ya no
  depende del `config.yaml` de cada quien.
- «búscame un chiste de programadores» devolvía un chiste cualquiera (de
  abejas): el parser ignoraba el tema. Ahora lo respeta, y si no hay chistes
  guardados de ese tema lo dice en vez de colar otro como si lo fuera.
- Parser: «ponme al tanto de lo que pasa en el mundo» abría Spotify (ahora
  noticias); «qué tengo copiado en el portapapeles» pedía un texto que copiar
  (ahora lo lee); «cuál es mi dirección de red» daba el estado de la conexión
  (ahora la IP).
- Claude, con historial de conversación, a veces escribía la llamada como
  texto (`[llama clima(city="Cali")]`, `[Llamada a la herramienta: noticias]`)
  imitando los ejemplos del prompt, y la acción se perdía. Ahora Claude recibe
  el prompt del agente sin esos ejemplos y con una nota propia
  (`prompts.para_claude`), y si aun así la escribe como texto se rescata
  cuando nombra exactamente una herramienta ofrecida.

### Changed
- HUD: el botón de voz pasa de un icono de 38 px a un botón con texto y un
  estado visible por situación («Hablar», «Escuchando N s» con barra de
  nivel, «Entendiendo…», «Detener voz», «Sin micrófono»), con la caja de
  texto explicando qué hacer. Se quita el chip «WAKE», que anunciaba una
  escucha pasiva y un «mantén pulsado» que no existen. «No te oí» / «No
  entendí» salen como aviso suave y no como error. La paleta de comandos
  gana «Hablar», «Cancelar escucha» y «Detener voz».
- Claude: cuando la petición es solo conversación el agente responde `CHAT` y
  cede el turno a la capa de chat, en vez de redactar una respuesta que se
  descartaba (menos tokens de salida). Ollama sigue con su prompt de siempre.
- Claude: las peticiones del agente ya no marcan el system para caché. Su
  prefijo (herramientas + system) cambia con cada frase, así que solo se
  pagaba la escritura (+25 %) sin leerla nunca; el chat sí la conserva
  (su system se lee de caché desde el segundo turno).

### Fixed
- Spotify: blindaje total del token de autorización para que no vuelva a
  "caducar" en falso:
  - copia de seguridad del token (`data/.spotify_cache.bak`) con
    auto-restauración si el cache se borra externamente o se corrompe;
  - un 401 a mitad de operación renueva el access token con el refresh_token
    y solo pide reintentar — reautorizar únicamente si Spotify rechaza el
    refresh_token de verdad;
  - un bache de red al refrescar ya no borra la autorización ni pide
    reautorizar (mensaje de "verifique su conexión" en su lugar);
  - la causa real de cualquier fallo de token queda registrada en el log;
  - `--reauth-spotify` avisa si la autorización terminó pero el token no pudo
    guardarse en disco, y muestra un mensaje claro si el puerto 8888 está
    ocupado (antes: traceback);
  - `jarvis doctor` valida el token de verdad (refresh incluido) y distingue
    "sin red" de "token caducado";
  - `_client()` usa `_CACHE_PATH` como única fuente de la ruta del cache.
- Spotify: la reproducción y el control vuelven a funcionar de verdad:
  - `pause`/`resume`/`next`/`previous`/`volume`/`shuffle`/`repeat`/
    `add_to_queue` se mandaban SIN dispositivo, así que con la app cerrada
    fallaban con 404 — ahora van al dispositivo que está sonando (celular,
    parlante o este PC);
  - la Web API responde 204 aunque el dispositivo luego no arranque; ahora
    se comprueba que empiece a sonar de verdad y, si no, se reintenta y se
    avisa en vez de afirmar que está reproduciendo;
  - `ESPERA_APERTURA_SEGUNDOS` 15 → 25 (medido en frío: 14,8 s);
  - el 403 de `previous` ya no culpa a Premium — es el límite de Spotify
    para retroceder en los primeros segundos de la canción.

## [10.0.0] - 2026-10-16

Instalador guiado para Linux y Windows (`PLAN_MEJORAS.md`, Fases 1-4).

### Added
- `install.sh` + `Makefile` (Linux): script que valida Python 3.11+, crea
  el entorno virtual, instala `requirements.txt`, detecta dependencias de
  sistema (Tkinter/PortAudio/PipeWire) y Ollama sin instalarlos nunca por
  su cuenta — si falta algo, imprime el comando exacto y sale con error.
  `make install` / `run` / `test` / `lint` / `clean`.
- `install.ps1` (Windows) reescrito con el mismo contrato que `install.sh`.
  **No se pudo ejecutar ni validar en una máquina Windows real** (entorno
  de desarrollo sin Windows/PowerShell disponible) — aviso explícito
  dejado en el propio script y en el README hasta que alguien lo confirme
  en uso real.
- `docs/INSTALADOR_OPCIONES.md`: comparación de 3 opciones de empaquetado
  para Linux (script guiado, `.deb`, `Makefile` simple) y por qué se
  eligió script + Makefile.
- `test/test_install_script.py`: test de humo de forma/contrato para
  `install.sh`, `install.ps1` y `Makefile`.

### Changed
- `README.md` § Instalación: `make install && make run` (Linux) y
  `.\install.ps1` (Windows) como opción rápida recomendada; los pasos
  manuales existentes se conservan como instalación manual/diagnóstico.
- `README.md` § Evolución: nueva entrada "Fase 10" (HUD pro + revisión de
  bugs, ver 9.1.0 y 9.2.0 más abajo).

## [9.2.0] - 2026-10-13 a 2026-10-14

Revisión completa de bugs en todo `jarvis_local/` (PRs #4, #6, #7):
20 bugs encontrados y arreglados (8 alta severidad, 9 media, 3 baja).

### Fixed
- Voz: un fallo al decodificar el MP3 dejaba a Jarvis mudo sin avisar;
  `speak_stream` ya no traga en silencio un fallo de `speak_fn`.
- Memoria semántica: nunca se sincronizaba en producción; `sync()` podía
  dejar memoria y disco del índice inconsistentes entre sí.
- HUD: el orbe rojo de error casi nunca se veía (sobrescrito al instante);
  `MetricsService` ya no lee `self._vm.state` desde el hilo de muestreo.
- WhatsApp: `send_whatsapp` fallaba siempre en Linux en vez de caer a
  WhatsApp Web.
- Cada turno resuelto por el parser se guardaba dos veces en el historial.
- `safety`: la guardia de intocables para NetworkManager/ModemManager era
  sensible a mayúsculas; `pending_plan` no se escribía bajo lock desde
  todos los callers.
- Spotify: pausa/siguiente/volumen/aleatorio/repetir/transferir/me-gusta
  ahora verifican de verdad el resultado.
- Apps/archivos: `close_app` no reclama éxito si el proceso sigue vivo;
  `execute_delete_file` revalida la whitelist por sí misma; BORRAR sin
  objeto ya no se expande a toda la carpeta permitida.
- Web UI: el botón de voz se podía togglear dos veces a media petición.
- `power`: el mensaje de apagado/reinicio decía los segundos pedidos, no
  los reales.
- Archivos ocultos: `attrib` fallido y "mostrar" tocaba dotfiles ajenos
  sin pedirlo.
- Portapapeles: «deshaz» podía sobrescribir con vacío si la lectura previa
  había fallado.
- `storage`: un `filelock.Timeout` sin capturar podía crashear un turno
  completo.
- `agent`: `decision_cache` recordaba solo la última herramienta de un
  turno, no todas.

## [9.1.0] - 2026-09-25

HUD de escritorio "pro" integrado como interfaz predeterminada
(commit `2d61cb0`), sin tocar el HUD legado.

### Added
- `hud_pro/` (PySide6/QtWidgets): nuevo HUD de escritorio, predeterminado
  vía `JARVIS_HUD=pro` en `jarvis_local/ui/hud_select.py`.

### Changed
- El HUD legado (QML, `jarvis_local/ui/hud/`) pasa a ser el respaldo
  automático: solo se usa si `hud_pro` falla al importarse.

## [9.0.0] - 2026-09-14

Fase 9 — endurecimiento (`docs/PLAN_EJECUCION.md`, fases A→J). Mergeado a
`main` en `2017ec3`.

### Added
- VERIFY post-acción + auditoría append-only + salida estructurada (D).
- Control de máquina: procesos, systemd, notificaciones (E).

### Changed
- CI: job real de Linux (Ubuntu, Python 3.11/3.12/3.13) con el protocolo
  exacto de `CLAUDE.md`; el job de Windows, en rojo desde antes de este
  trabajo y sin logs ni máquina para diagnosticarlo, se elimina en vez de
  dejarlo fingiendo una señal que no existe (J5) — el código Windows queda
  sin ningún control automático de regresión, solo verificación manual.
- Ventanas (Wayland), brillo, red y Bluetooth (F); portapapeles (G);
  rediseño e iluminación del HUD (I).
- Endurecimiento final: banco de pruebas ampliado, rutas de error
  revisadas, traza por petición consultable, techos de recursos y
  timeouts, tests deterministas (J).

### Removed
- Poda de código muerto; visión (OCR/captura automática) y proactividad en
  segundo plano evaluadas y **descartadas** con evidencia técnica (H) — no
  llegaron a integrarse, no es una regresión.

### Known issues (ver J6 — Cierre, `docs/PLAN_EJECUCION.md`)
- El agente sigue siendo lento por hardware (CPU 2 núcleos sin GPU), no
  por software.
- Residuo verde del shader del satélite del orbe (`core.frag` ~línea 223),
  cosmético, sin arreglar.
- F4.3 (extensión de GNOME para ventanas) mergeada pero no instalada en la
  sesión real de trabajo — decisión pendiente del usuario.
- WiFi, Bluetooth y visión/OCR automático no verificables en este
  hardware/escritorio — documentado, no fingido.

## [8.1.0] - 2026-09-22

Spotify "Pro": de buscar-y-reproducir a control completo por Web API, a
petición directa del usuario (sin fase de plan asociada).

### Added
- Control de reproducción vía Web API de Spotify (`jarvis_local/tools/spotify.py`):
  pausar/reanudar, siguiente/anterior, volumen del dispositivo Connect,
  aleatorio, repetición (canción/lista/apagado), "qué está sonando" y agregar
  a la cola. A diferencia de `controlar_musica` (MPRIS/`playerctl`), funciona
  aunque el dispositivo activo sea remoto (celular, parlante Connect).
- Playlists y descubrimiento: reproducir una playlist propia por nombre
  parcial, un álbum completo, y una "radio" por artista o canción
  (recomendaciones de Spotify si el endpoint está disponible para la cuenta,
  o el catálogo del artista/la canción buscada como respaldo honesto).
- Multi-dispositivo: listar los dispositivos Spotify Connect disponibles y
  cambiar a cuál suena la música por nombre parcial.
- Biblioteca personal: guardar la canción actual en Me Gusta, ver
  reproducido recientemente, reanudar lo último tras perder la sesión.
- 17 `ToolContract` nuevos en `jarvis_local/tools/catalog.py`, regex nuevos
  en `jarvis_local/intent/parser.py` (playlist/álbum/radio en `_parse_fase4`,
  control vía `_parse_spotify_control` nueva) y ejemplos en
  `jarvis_local/agent/retriever.py::_EJEMPLOS` para cada uno.
- 116 tests nuevos (`test/test_spotify_pro.py`, `test/test_parser_spotify.py`).

### Changed
- `SCOPES` de Spotify ampliado (`user-read-recently-played`,
  `user-library-modify`, `playlist-read-private`,
  `playlist-read-collaborative`): quien ya había autorizado la cuenta antes
  de esta versión debe correr `--reauth-spotify` de nuevo, o las funciones
  nuevas fallan con el mensaje de reautorizar.

## [8.0.0] - 2026-09-03

Plan de eficacia (`PLAN_MAESTRO.md`): auditoría funcionalidad por funcionalidad
y arreglo con test que lo blinde. Fases A–D. Base: `docs/AUDITORIA_2026-09.md`.

### Added
- `jarvis_local/doctor.py` + `python -m jarvis_local.cli doctor`: diagnóstico
  del entorno (red, Ollama y modelos, secrets, Google Calendar, Spotify,
  micrófono, navegador) con salida `OK/NO/WARN` (D1).
- Tests `live` opt-in (`-m live`, `test/test_live_integracion.py`) que pegan a
  las APIs reales (Open-Meteo, Wikipedia, Nominatim, WolframAlpha, IP, empleo)
  + job nocturno de CI que los corre (D2).
- Prueba de voz e2e (`test/test_voice_e2e.py`, marcada `live`): audio real →
  STT (faster-whisper) → router de Jarvis → herramienta correcta. Fixture
  sintético reproducible en `test/fixtures/` (D3).
- `jarvis_local/voice/stt.py::transcribe_file(path)`: transcribe un archivo de
  audio con el mismo modelo/VAD que la escucha en vivo (D3).
- Caché de decisiones del agente (`jarvis_local/agent/decision_cache.py`): una
  frase repetida no vuelve a pagar la llamada al LLM (TTL 600 s) (C6).
- Instrumentación de `run_agent`: `decisions.jsonl` registra `llm_calls` y
  `llm_secs` por turno; `scripts/bench_agente.py` (C1).
- Solver local de ecuaciones lineales de una incógnita en `calculator.py` —
  antes solo vía WolframAlpha (B3).
- `reauthorize()` + `--reauth-calendar` / `--reauth-spotify` en la CLI (B5, B6).
- Batería de cobertura del parser (`test/test_parser_coverage.py`, 114 casos) (A1).

### Changed
- Modelo de routing del agente: `llama3.2:3b` (`ollama.agent_model`), ~18 % más
  rápido en tool calling que `qwen2.5:3b` con la misma precisión en el
  subconjunto probado. El chat sigue con `qwen2.5:3b` (C5).
- `keep_alive: 30m` y `agent_num_predict: 60` para el paso de routing: evita la
  recarga del modelo entre turnos y acota la salida (C4).
- Bucle del agente podado: `MAX_STEPS 3→2`, `MAX_REINTENTOS 2→1` (C2).
- Parser-first reforzado: frases inequívocas (mute, captura de pantalla, "lanza
  <app>") se resuelven sin bajar al agente (A6, C3).
- El saludo respeta lo que dijo el usuario ("buenas noches" a las 3 pm saluda
  de noche) en vez de mirar solo el reloj (B1).
- `README.md`: latencias medidas reales tras las Fases A–C, estado real de cada
  feature, recuento de tests (772), modelo de routing y `jarvis doctor` (D4).

### Fixed
- Parser: clima en lenguaje natural ("¿va a llover en Cartagena?") ya no cae al
  agente — de ~90 s a ~1,5 s (A3).
- Parser: "pon <canción>" → Spotify directo, de ~92 s a ~0,1 s (A2).
- Parser: estado del sistema coloquial ("¿cómo anda la máquina?") de ~25–110 s
  a ~0,02 s (A7).
- Parser: "crea/nueva nota …" → `take_note` (A4); "abre youtube y pon lofi" se
  parte en dos acciones sin LLM (A5).
- Calculadora: porcentajes, raíces y funciones en lenguaje natural ("15 % de
  80", "raíz cuadrada de 144", "5 al cubo") (B2).
- `location.locate()` no falla con lugares reales (POIs, monumentos): geocodifica
  con Nominatim (OSM) y, si no hay match, abre Maps en vez de decir "no lo
  encontré" (B4).
- Google Calendar: refresca el token solo; si hace falta re-autorizar lo dice
  con el comando exacto en vez de fallar en silencio (B5).
- Spotify: token muerto → mensaje accionable (`--reauth-spotify`) en vez de un
  403 opaco (B6).
- Apps: pedir abrir una app ya abierta (o dos veces seguidas) la enfoca en vez
  de lanzar una instancia duplicada (H2, reportado en uso real).
- `find_app`: sinónimos ES/EN y nombre corto de IDE / gestor de archivos /
  navegador (B7).
- Test flaky `test_history_performance`: reconvertido a guarda de patología
  O(n²) con techos amplios (H1).

## [7.0.0] - 2026-08-08

### Added
- Sistema de logging centralizado (`jarvis_local/logging_config.py`)
- Tests de integración básicos (`test/test_integration.py`)
- Tests para browser.py, wolfram.py, location.py
- Fixture `jarvis_mock` en conftest.py
- Timeout configurable en `config.yaml`
- `filelock` para escrituras concurrentes en stores
- Versionado y migrador de esquema en storage
- Decorador `@tool_action` para reducir boilerplate
- Módulo `tools/_utils.py` con funciones compartidas
- Verificación centralizada de `needs_confirmation` en agente
- Validación de tipos de argumentos en registry
- Timeout de 30s para llamadas al LLM en agente
- `enum` en parámetros con valores fijos en schemas

### Changed
- Migrar `print()` de error a `logger.error()` en cli.py, voice, storage
- Migrar `os.path` a `pathlib` en config.py, apps.py, hidden_files.py
- Reemplazar cadenas de `elif` por registry dict en jarvis.py
- Extraer `_record_exchange()` para eliminar duplicación
- Extraer funciones de `cli.py:main()` (init_jarvis, handle_memoria, handle_voz)
- Compilar regex como constantes en fast_response.py
- Cargar SYSTEM_PROMPT desde archivo externo
- Separar `sync()` de `search()` en semantic.py
- Eliminar `global` en browser.py y config.py (BrowserManager, ConfigManager)
- Mejorar threading en continuous.py con `_buffer_lock`
- Cambiar `cpu_percent(interval=0)` para no bloquear

### Fixed
- Command injection en terminal.py
- Path traversal en rename_file
- Guard IS_WINDOWS en hidden_files.py
- atexit.register para cerrar Chrome automáticamente
- URLs maliciosas (javascript:, data:) bloqueadas en web.py
- Race condition en pending_plan con threading.Lock

### Security
- Bloqueo de metacaracteres de shell (; ` && || $())
- Validación de nombres de archivo contra reservados Windows
- Validación de esquema de URL (solo http/https)
- Verificación de is_command_blocked en registry.py

## [6.0.0] - 2026-07-15

### Added
- Soporte Linux (Ubuntu/GNOME)
- Agente con tool calling
- Memoria semántica con embeddings
- Voz por streaming
- CI en GitHub Actions

## [5.0.0] - 2026-06-01

### Added
- Selenium + búsqueda de empleo multi-portal
- Búsqueda en Computrabajo, LinkedIn, El Empleo

## [4.0.0] - 2026-05-01

### Added
- Web, clima, ubicaciones, Wikipedia, correo
- WolframAlpha, Google Calendar

## [3.0.0] - 2026-04-01

### Added
- Voz (STT/TTS), wake word
- Memorias, UI, índice dinámico de apps

## [2.0.0] - 2026-03-01

### Added
- Herramientas de archivos/apps/terminal
- Capa de seguridad

## [1.0.0] - 2026-02-01

### Added
- Chat local con Ollama
- Parser determinista
- Respuestas instantáneas
