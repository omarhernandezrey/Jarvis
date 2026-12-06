# 🤖 JARVIS Local

**Asistente de IA por voz, 100% local y en español, para Windows y Linux.**
Entiende lenguaje natural, decide qué herramientas usar y ejecuta acciones reales en tu PC — sin enviar tus datos a la nube.

[![Tests](https://github.com/omarhernandezrey/Jarvis/actions/workflows/tests.yml/badge.svg)](https://github.com/omarhernandezrey/Jarvis/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Tests](https://img.shields.io/badge/tests-1827%20passing-brightgreen)
![Offline](https://img.shields.io/badge/LLM-100%25%20local-orange)
![OS](https://img.shields.io/badge/OS-Windows%20%7C%20Linux-informational)

---

## 📋 Estado del plan

> Los tres planes de trabajo del proyecto están **completos y archivados**:
> [`IMPLEMENTACION_DE_MEJORAS.md`](IMPLEMENTACION_DE_MEJORAS.md) (86/86),
> [`PLAN_MAESTRO.md`](PLAN_MAESTRO.md) (26/26, eficacia funcional) y
> [`docs/PLAN_EJECUCION.md`](docs/PLAN_EJECUCION.md) (A→J, VERIFY/auditoría,
> control de máquina, HUD, endurecimiento). Ninguno tiene tareas pendientes.
> Plan activo ahora: [`PLAN_MEJORAS.md`](PLAN_MEJORAS.md) (Fase 1 — documentación al día en curso).
> La sección **J6 — Cierre** de `PLAN_EJECUCION.md` es la evaluación honesta
> más reciente del proyecto: qué sigue frágil, qué deuda queda abierta y qué
> seguiría a continuación.

Última auditoría funcional: [`docs/AUDITORIA_2026-09.md`](docs/AUDITORIA_2026-09.md).

---

## ✨ Qué lo hace distinto

No es un menú de comandos con voz: es un **agente**. El modelo de lenguaje (que corre en tu propia máquina) recibe el catálogo de herramientas y **decide cuál usar**, así que entiende frases que nadie programó:

> *"necesito saber si va a llover por allá en Cartagena"* → consulta el clima
> *"qué tal anda mi máquina de recursos"* → reporta CPU, RAM y batería
> *"me consigues unas vacantes de programador por Medellín"* → busca empleo

Y **recuerda por significado**: le dices *"soy alérgico a los mariscos"*, y semanas después, ante *"¿puedo comer camarones?"*, lo recupera aunque no compartan ni una palabra.

| | |
|---|---|
| 🔒 **Privado** | LLM (llama3.2:3b), voz (faster-whisper) y embeddings (bge-m3) corren offline. Nada sale de tu PC. |
| 🇪🇸 **En español** | Pensado en español, no traducido. Voz masculina neural latina. |
| 🛡️ **Seguro** | Whitelists, niveles de riesgo y plan→confirmación. El modelo **nunca** borra ni envía nada por su cuenta. |
| ⚡ **Rápido donde importa** | Cascada de 4 capas: lo trivial responde en 0 s; solo lo complejo llega al LLM. |
| 💪 **Modesto** | Diseñado para un i5-6200U sin GPU. Si corre ahí, corre en cualquier lado. |
| 🐧 **Multiplataforma** | Mismo código en Windows 10/11 y Linux (probado en Ubuntu/GNOME): terminal, apps, volumen, energía y portapapeles usan la API nativa de cada SO. |

---

## ☁️ Cerebro en la nube (opcional): Claude

En CPU, el agente local (capa 3) tarda 35–88 s por petición. Con una API key de
Anthropic, **las capas 3 y 4 (agente y chat) las responde Claude Haiku en ~2–3 s**
y con mejor elección de herramientas. Todo lo demás —capas 1 y 2, voz (whisper/piper)
y memoria semántica (bge-m3)— sigue **100 % local**.

1. Crea la key en <https://platform.claude.com/settings/keys> (workspace «Jarvis»).
2. Pégala en `secrets.yaml` (nunca se sube a git):
   ```yaml
   anthropic:
     api_key: "sk-ant-..."
   ```
3. Comprueba con `python -m jarvis_local.doctor` → `Claude (API) [ OK ]`.

- **Respaldo automático:** sin internet, key inválida o crédito agotado → la misma
  petición la responde Ollama y Claude se pausa un rato. JARVIS nunca se queda mudo.
- **Privacidad:** con Claude activo, lo que llega a las capas 3 y 4 sale a la API de
  Anthropic (los secretos se redactan antes). Para volver a 100 % local:
  `JARVIS_NO_CLAUDE=1` o `claude.enabled: false` en `config.yaml`
  (`claude.chat: false` deja solo el agente en la nube).
- **Gasto medido y con presupuesto:** cada respuesta de Claude deja sus tokens
  (`usage`, también en streaming) y su costo estimado en `logs/decisions.jsonl` y
  `logs/trace.jsonl`, y se acumula por día y por mes en `data/claude_usage.json`.
  `claude.presupuesto_diario_usd` (2.0) y `claude.presupuesto_mensual_usd` (55) en
  `config.yaml`: al alcanzarlos Claude se pausa hasta el día o el mes siguiente,
  JARVIS sigue con Ollama y avisa una sola vez. `/estado` y el doctor muestran lo
  gastado hoy, en el mes y lo que queda. Los precios por millón de tokens están en
  `claude.precios_usd_por_mtok` (actualízalos si cambias de modelo): el costo es una
  estimación local; la factura real y el límite duro son los de la Consola
  (workspace «Jarvis»). Medido el 2026-11-29 con `claude-haiku-5-5`: un turno de
  chat ≈ USD 0.00009 y uno de agente ≈ USD 0.00026. Los tests nunca llaman a la API.
- **Topes de salida:** `max_tokens_agent` / `max_tokens_chat` en `config.yaml`.
- **Precisión medida:** `python -m jarvis_local.eval.comparar salida.json`
  compara Claude y Ollama (`JARVIS_NO_CLAUDE=1`) en peticiones indirectas que
  el parser no resuelve: herramienta elegida, argumentos, latencia, tokens y
  costo. Claude recibe su propia variante del prompt del agente; Ollama
  conserva la suya.
- **Encadenar pasos (opcional):** `agent.encadenar_con_claude: true` deja que
  Claude vea el resultado de una herramienta y pida una más si la petición
  dependía de él (tope de 2 pasos). Viene apagado: duplica el costo de cada
  turno con herramienta (≈ USD 0,0005).
  Con esa opción encendida y Claude disponible, las **peticiones compuestas**
  (una condición o un cálculo sobre el resultado de otra acción: «consulta el
  clima de Cali; solo si está nevando cuéntame un chiste», «averigua la
  temperatura de Bogotá y dime cuánto es multiplicada por 3») no las toma el
  parser: van enteras al agente y la conclusión que redacta Claude en esa
  segunda llamada es la respuesta (≈ USD 0,0006–0,0007 por turno, 2 llamadas).
  Las frases simples y las dos acciones independientes («dime el clima y luego
  abre Chrome») se siguen resolviendo al instante, sin modelo. Sin Claude, o
  con la opción apagada, nada cambia.

### Antes y después (medido en este equipo, `claude-haiku-5-5`)

| Turno | Solo Ollama (CPU) | Con Claude | Tokens por turno (Claude) | Costo estimado |
|---|---|---|---|---|
| Primer turno en frío | 42 s | ~1 s | — | — |
| Chat | ~17 s | ~2,8 s (modelo 0,8–1,5 s) | 15–520 de entrada + 655 leídos de caché · 31–169 de salida | ≈ USD 0,00009 |
| Agente con herramienta | 24–35 s de media (20–88 s) | 1,6 s de media | 2.100–2.600 de entrada · 12–72 de salida | ≈ USD 0,00026 |
| Agente encadenado (opcional) | no aplica | 2 llamadas | 4.300–5.100 de entrada · 40–230 de salida | ≈ USD 0,0005 |
| Respaldo a Ollama (Claude caído o en pausa) | — | chat ~17 s · agente 24–35 s | 0 | USD 0 |

Acierto en 36 peticiones indirectas (`eval/cases_agente.py`): Claude 17/17
herramientas, 11/11 argumentos y 12/12 conversaciones sin disparar
herramienta; Ollama 16/17, 9/10 y 5/12. Con USD 2 al día caben unos 22.000
turnos de chat o 7.700 de agente con herramienta. Los costos son
estimaciones con `claude.precios_usd_por_mtok`; la factura real es la de la
Consola.

### Lo que NO está verificado (hazlo a mano)

Se midió por consola y con `Jarvis.chat()`; esto necesita pantalla o audio
reales y no se ha comprobado:

- **Robot en pantalla:** `.venv/bin/python -m jarvis_local.ui.hud`, clic en el
  robot y escribe en la tablet «qué es Kubernetes» y luego «cómo está el clima en Cali». Debe responder
  en 1–3 s, sin congelar la ventana, y `/estado` debe mostrar la línea
  «Gasto Claude: hoy USD … · mes USD …».
- **Voz:** en la consola, `/voz on` y una pregunta de chat: debe empezar a
  hablar mientras llega el texto de Claude, sin cortes ni frases repetidas.
  Después `/voz continuo`, di «Jarvis» y una orden con herramienta.
- **Aviso de presupuesto hablado:** pon `claude.presupuesto_diario_usd` en
  un valor ya superado, haz una pregunta con `/voz on` y comprueba que el
  aviso se oye una sola vez y que sigue respondiendo Ollama. Devuelve el
  valor original al terminar.
- **Windows:** nada de lo anterior se ha ejecutado en Windows.

---

## 🧠 Arquitectura: cascada de 4 capas

Cada mensaje baja por esta cascada y se detiene en la primera capa que lo resuelve. El costo sube en cada escalón, así que lo barato se resuelve barato:

| Capa | Qué resuelve | Latencia real* |
|---|---|---|
| 1. **Respuestas instantáneas** | saludos, hora, fecha, gracias | **~0 s** (<1 ms) |
| 2. **Parser determinista** | frases conocidas: "abre whatsapp" (~0,2 ms de enrutado); "clima en Bogotá" incluye la llamada HTTP | **~1,6 s** |
| 3. **Agente (tool calling)** | lenguaje libre que ningún patrón cubre: "búscame un chiste de programadores" | **35–70 s** |
| 4. **Chat con el LLM** | conversación, razonamiento, opinión | **~1,5 s** con modelo caliente, **~60 s** en frío |

<sub>*Medido en el equipo de desarrollo (Intel i5-6200U, 16 GB RAM, sin GPU) con Ollama caliente, tras las Fases A–C. La capa 3 depende del hardware: un modelo 3B haciendo *tool calling* en una CPU de 2 núcleos es lento y variable. El plan de mejora ataca esto **sacando frases del agente**: "va a llover en Cartagena" pasó de ~90 s (agente) a **1,5 s** (parser→clima); "cómo anda la máquina" de ~110 s a **0,02 s** (parser→tool). Detalle en [`docs/AUDITORIA_2026-09.md`](docs/AUDITORIA_2026-09.md).</sub>

```
                                    ┌─ tools/ ─────────────────┐
  Voz ──► STT ──┐                   │ apps · archivos · web    │
                ├──► ¿Instantánea?  │ clima · empleo · correo  │
  Texto ────────┘         │ no      │ sistema · notas · ...    │
                          ▼         └──────────▲───────────────┘
                   ¿Parser la reconoce? ───────┤
                          │ no                 │
                          ▼                    │
                   Agente: el LLM elige ───────┤
                          │ ninguna encaja     │
                          ▼                    │
                   Chat + memorias recordadas ─┘
                          │
                          ▼
                   TTS por frases (habla mientras genera)
```

---

## 🚀 Todo lo que hace

<details open>
<summary><b>💬 Conversación y memoria</b></summary>

- Chat en español por texto o voz, con historial persistente entre sesiones.
- **Memoria semántica**: recuerda por significado, no por palabras. *"¿en qué trabajo?"* recupera *"soy desarrollador frontend en Bogotá"*.
- Recuerdo automático: las memorias relevantes entran solas al contexto (`/memoria guardar <dato>` para enseñarle algo).
- Respuestas instantáneas sin gastar el LLM: saludos, hora, fecha, agradecimientos.
</details>

<details open>
<summary><b>🗣️ Voz</b></summary>

- **Modo manos libres** (`/voz continuo`): di **"Jarvis"** y luego tu orden.
- **Habla mientras piensa**: pronuncia la primera frase mientras el modelo sigue escribiendo. La espera hasta la primera palabra bajó de **93 s a 38 s**.
- **Hablar con el robot**: en la tablet, un clic en 🎤, dices la orden y Jarvis la envía solo cuando callas (~1,2 s). Otro clic la envía ya. El botón muestra si escucha, entiende o no hay micrófono; mientras tanto el robot actúa el estado (escucha, piensa, habla) y su reactor late con el audio. Cada intento queda en `logs/voz.jsonl` (niveles, tiempos y texto; nunca audio). Ajustes opcionales en `voice:` — `stt_silence_ms`, `stt_no_speech_s`, `stt_max_duration`, `stt_beam_size`, `stt_input_device`.
- Dictado puntual (`/voz`), calibración de micrófono y diagnóstico de audio.
- TTS: voz neural masculina latina (edge-tts) con respaldo offline (SAPI5 en Windows, espeak-ng en Linux).
</details>

<details open>
<summary><b>📱 Aplicaciones y sistema</b></summary>

- Abre **cualquiera de las apps instaladas** por nombre, con búsqueda difusa: *"abre whatsapp"*, *"lanza android studio"*, *"abre notion"* — en Windows via `Get-StartApps`, en Linux escaneando `.desktop` (incluye Snap y Flatpak).
- **WSL** (solo Windows): *"abre la terminal de wsl"* → Ubuntu directamente en `~/personalProjects`.
- Estado del sistema: CPU, RAM, disco, batería.
- Comandos de terminal: PowerShell en Windows, bash en Linux — con patrones destructivos bloqueados en ambos.
- Capturas de pantalla con nombre, Alt+Tab por voz, música local.

> **Nota honesta sobre Linux/Wayland**: minimizar todas las ventanas, "encajar" la ventana activa y Alt+Tab por comando dependen de la API de ventanas de Windows, que Wayland no expone por diseño sin una extensión de GNOME instalada. En Linux, JARVIS lo dice claramente en vez de fingir que lo hizo — todo lo demás (apps, volumen, energía, portapapeles, capturas) funciona igual que en Windows.
</details>

<details open>
<summary><b>🌐 Web e información</b></summary>

- Sitios web, búsquedas en Google, reproducir en YouTube.
- **Clima** de cualquier ciudad (Open-Meteo, sin API key).
- **Ubicaciones**: abre el lugar en Maps y calcula la **distancia desde donde estás**.
- **Wikipedia**: *"¿quién es Gabriel García Márquez?"*.
- **Noticias**: titulares del día.
- **Calculadora segura** (AST, sin `eval`) con lenguaje natural (*"raíz cuadrada de 144"*, *"15% de 80"*, *"5 al cubo"*) y **ecuaciones lineales resueltas en local**: *"resuelve x + 135 - 234 = 345"* → *x = 444*. **WolframAlpha** para lo que no se puede en local (derivadas, sistemas).
- **Navegador automatizado** (Selenium): JARVIS controla su propia ventana de Chrome.
- **Spotify**: *"pon bohemian rhapsody"* → la busca y reproduce con tu cuenta (Premium) en cualquier dispositivo Spotify Connect activo. Setup en [`docs/spotify.md`](docs/spotify.md). Si el token caduca, lo dice claro y te da el comando exacto (`--reauth-spotify`) en vez de fallar en silencio. Control avanzado por API: *"pausa spotify"* (funciona aunque suene en el celular), *"pon mi playlist de running"*, *"que dispositivos de spotify hay"*, *"guardame esta cancion"* — ver [4. Control avanzado](docs/spotify.md#4-control-avanzado-pro).
</details>

<details open>
<summary><b>💼 Búsqueda de empleo</b></summary>

- *"busca trabajo de desarrollador en Bogotá"* → consulta **Computrabajo y LinkedIn en paralelo** (~2 s) y lee las 8 ofertas **más recientes primero**, con empresa, salario, ubicación y antigüedad.
- Filtra el ruido (buscar "desarrollador" no trae "auxiliar de cocina") y deduplica entre portales.
- *"abre la oferta 2"* la abre; *"muéstrame las ofertas"* abre los 3 portales en pestañas (incluido **El Empleo**).

> **Nota honesta sobre El Empleo**: su buscador solo filtra desde el JavaScript del sitio — el HTML que sirve trae siempre un listado genérico, así que sus resultados no se pueden leer por scraping. Por eso se abre en el navegador, donde sí funciona.
</details>

<details open>
<summary><b>📁 Archivos, correo y calendario</b></summary>

- Listar, buscar, crear, copiar, mover, renombrar y borrar (solo en carpetas permitidas).
- Ocultar/mostrar archivos de una carpeta.
- **Correo**: *"envía un correo a Omar asunto Reunión mensaje Nos vemos mañana"* — SMTP, **siempre pide confirmación**.
- **Google Calendar**: *"mis próximos eventos"*. Refresca el token solo; si hace falta re-autorizar, lo indica con el comando exacto (`--reauth-calendar`).
- Notas rápidas con fecha y hora, en el Bloc de notas.
</details>

---

## 🛡️ Seguridad

Un agente que puede ejecutar acciones en tu PC necesita límites reales, no buenas intenciones:

| Mecanismo | Qué garantiza |
|---|---|
| **Plan → confirmación** | Borrar, enviar correos u ocultar archivos **siempre** requiere `/confirmar`. El modelo *nunca* ejecuta acciones irreversibles por su cuenta. |
| **Whitelist de carpetas** | Solo opera en tus carpetas de usuario, con validación contra escapes de ruta. |
| **Comandos bloqueados** | Windows: `Invoke-Expression`, `Remove-Item -Force`, scripts `.ps1/.bat`. Linux: `sudo`, `dd`, `mkfs`, bombas fork, pipe a un shell (`curl \| sh`). Rechazados siempre, sin importar el orden de los argumentos. |
| **Redacción de secretos** | API keys, tokens y contraseñas se censuran *antes* de llegar al modelo o a los logs. |
| **Memorias como contexto** | Lo recordado entra marcado como datos, nunca como instrucciones (defensa contra inyección de prompt). |
| **Credenciales fuera de git** | `secrets.yaml`, `credentials.json` y `token.json` están en `.gitignore`, y el **CI falla** si alguien intenta versionarlos. |
| **Auditoría** | Toda acción queda registrada en `logs/actions.log`. |

---

## 📦 Instalación

Ver [docs/INSTALADOR_OPCIONES.md](docs/INSTALADOR_OPCIONES.md) para la comparación de opciones de empaquetado y por qué se eligió el script guiado.

**Requisitos**: Windows 10/11 o Linux (probado en Ubuntu/GNOME) · Python 3.11+ · [Ollama](https://ollama.com/download) · micrófono (opcional)

### Linux — instalación rápida (recomendada)

```bash
git clone https://github.com/omarhernandezrey/Jarvis.git
cd Jarvis
make install
make run
```

`make install` corre `install.sh`, que valida la versión de Python, crea el
entorno virtual, instala `requirements.txt`, detecta las dependencias de
sistema y Ollama (sin instalarlos por su cuenta — si falta algo, imprime el
comando exacto para instalarlo) y descarga los modelos. Ver
[docs/INSTALADOR_OPCIONES.md](docs/INSTALADOR_OPCIONES.md) para por qué se
eligió este enfoque frente a un paquete `.deb`.

### Windows — instalación rápida

```powershell
git clone https://github.com/omarhernandezrey/Jarvis.git
cd Jarvis
.\install.ps1
```

> ⚠️ **`install.ps1` no se ha probado todavía en una máquina Windows
> real** (se escribió por analogía con `install.sh`, validado solo con
> sintaxis y un test de contrato — ninguno de los dos corrió de punta a
> punta en una instalación real desde cero; ver el aviso al inicio del
> propio script). Hasta que alguien lo confirme en uso real, los pasos
> manuales de abajo son la vía verificada.

### Windows — instalación manual / diagnóstico

```powershell
# 1. Clonar (la carpeta puede llamarse como quieras)
git clone https://github.com/omarhernandezrey/Jarvis.git
cd Jarvis

# 2. Dependencias
pip install -r requirements.txt

# 3. Modelos locales
ollama pull llama3.2:3b       # el cerebro: chat + routing del agente (2.0 GB)
ollama pull bge-m3            # memoria semántica (1.2 GB, opcional)
ollama pull qwen2.5:3b        # fallback opcional del router (1.9 GB)

# 4. Arrancar (desde la raíz del proyecto)
$env:PYTHONIOENCODING = "utf-8"
python -m jarvis_local.cli
```

### Linux (Ubuntu/Debian) — instalación manual / diagnóstico

Usa estos pasos si `make install` falla en tu entorno, o si quieres entender
qué hace cada paso por separado.

```bash
# 1. Paquetes del sistema: portapapeles, multimedia, microfono, interfaz de
#    escritorio (Tkinter) y captura de pantalla (via el portal de GNOME)
sudo apt install -y xclip playerctl libportaudio2 python3-venv python3-tk python3-gi gir1.2-glib-2.0

# 2. Ollama
curl -fsSL https://ollama.com/install.sh | sh
ollama pull llama3.2:3b       # el cerebro: chat + routing del agente (2.0 GB)
ollama pull bge-m3            # memoria semantica (1.2 GB, opcional)
ollama pull qwen2.5:3b        # fallback opcional del router (1.9 GB)

# 3. Clonar (la carpeta puede llamarse como quieras)
git clone https://github.com/omarhernandezrey/Jarvis.git
cd Jarvis

# 4. Entorno virtual (con acceso a los paquetes de sistema: Tkinter y
#    PyGObject no se pueden instalar con pip, vienen del SO) y dependencias
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt

# 5. Arrancar (desde la raíz del proyecto)
.venv/bin/python -m jarvis_local.cli          # consola
.venv/bin/python -m jarvis_local.ui.hud       # el robot Jarvis (escritorio)
```

> La primera carga del modelo tarda 2–5 min en CPU modesta. JARVIS lo precalienta en segundo plano, así que puedes usar los comandos rápidos de inmediato.

### 🔑 Credenciales opcionales

Todo funciona sin configurar nada, salvo tres funciones. Copia `secrets.example.yaml` a `secrets.yaml` y completa solo lo que uses:

| Función | Qué necesitas |
|---|---|
| **Correo** | Contraseña de aplicación de Gmail ([myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)) |
| **WolframAlpha** | App ID gratis ([developer.wolframalpha.com](https://developer.wolframalpha.com/)) |
| **Google Calendar** | OAuth: `credentials.json` de [Google Cloud Console](https://console.cloud.google.com/apis/credentials) |

---

## 🎮 Uso

Habla o escribe con naturalidad — o usa comandos directos:

```
/ayuda                    Ayuda completa
/voz on | off             Respuestas habladas (habla mientras genera)
/voz continuo             Manos libres con wake word "Jarvis"
/memoria guardar <dato>   Enseñarle algo permanente
/memoria buscar <pregunta>  Búsqueda semántica en lo recordado
/apps abrir <nombre>      Abrir cualquier app instalada
/plan · /confirmar · /cancelar   Control de acciones de riesgo
/ui · /desktop            Interfaz web o el robot de escritorio
salir
```

### El robot Jarvis (escritorio)

Jarvis vive en un robotcito 3D (modelado en Blender, three.js dentro de QtWebEngine)
que flota siempre encima de las demás ventanas — YouTube, Word, VS Code, la terminal —
y pasea solo por la pantalla cuando no hace nada.

- **Háblale (manos libres):** di «Jarvis, ¿qué hora es?» y contesta en voz alta, sin
  abrir nada. Si dices solo «Jarvis», responde «Te escucho» y la siguiente frase es la
  orden. Tras cada respuesta tienes ~6 s para seguir sin repetir «Jarvis»
  (`voice.seguimiento_s`, 0 lo desactiva). No escucha mientras usas el 🎤.
  **Interrúmpelo** mientras habla o piensa con «Jarvis», «para», «espera», «silencio»,
  «cállate» o «stop» (o «Jarvis, mejor dime el clima» para cambiar de orden): calla y
  te escucha. No hay cancelación de eco: con los altavoces muy altos puede no oírte
  (auriculares, o subir `voice.interrumpir_factor`), y el corte tarda lo que tarde
  Whisper en transcribirte (segundos en CPU). Se apaga con `voice.interrumpir: false`. Se desactiva con `voice.escucha_continua: false`. Código:
  `jarvis_local/voice/manos_libres.py` (frases completas por detección de voz, no trozos fijos).
- **Clic** en el robot: saca la tablet; el chat (texto y 🎤) se ve dentro de su pantalla
  y la cámara se acerca para leerlo. `Esc` o ✕ la guarda.
- **Arrastrar**: lo mueves donde quieras; se queda ahí un rato antes de volver a pasear.
- Actúa el estado real de Jarvis (escucha, piensa, habla) y los recordatorios llegan
  como aviso en la tablet y en voz alta.
- `python -m jarvis_local.ui.robot --quieto` lo deja fijo; `--estados` recorre los estados
  de escucha/piensa/habla sin conectar con Jarvis (el ciclo que antes hacía `--demo`);
  `--demo` ahora es el guion de ~30 s para grabar el clip (ver «Capacidades» abajo).
- **Ver la pantalla** funciona bajo demanda: «¿qué ves en mi pantalla?», «lee lo que
  tengo abierto», «explícame este error» (herramienta `ver_pantalla`, desde el chat, la
  voz o la CLI). Captura por el portal de escritorio, reescala a ≤1568 px y la envía como
  JPEG a la API de Claude; necesita `anthropic.api_key` en `secrets.yaml` (modelo:
  `claude.vision_model`, por defecto `claude.model`). **Privacidad:** Jarvis no vigila la
  pantalla; la captura solo se envía a Anthropic cuando se la pides y no se guarda en
  disco. **Coste:** unos 1.400 tokens de entrada por captura (≈0,0002 USD con Haiku),
  contabilizados en `data/claude_usage.json`. Sin key o sin crédito responde con un error
  accionable, nunca inventa. Código: `jarvis_local/ui/robot/vision.py`.
- Límites: en Wayland no puede ponerse encima de un vídeo a pantalla completa, y la
  mirada sigue al cursor solo sobre ventanas X11.
- La escena se compila con `cd robot_web && npm install && npm run build` (el
  resultado, `robot_web/app/`, ya viene en el repo); tests con `npm test`.

### Lanzador de escritorio (sin terminal)

`bash scripts/install_desktop_entry.sh` añade "JARVIS" al menú de
aplicaciones de GNOME, con icono propio y comprobación de precondiciones
(Ollama vivo, memoria suficiente) antes de abrir la ventana. Detalle
completo, incluidas las opciones de autoarranque (no activado por defecto)
y su coste de memoria, en [`docs/LANZADOR_ESCRITORIO.md`](docs/LANZADOR_ESCRITORIO.md).

### Avisos desde otros programas: `jarvis-avisa` (copiloto de Claude Code)

Con el robot abierto, `jarvis-avisa "terminé, tests en verde" --emocion felicidad`
hace que Jarvis lo diga en voz alta (la emoción es opcional y se valida contra
`contrato.json`). Escucha en un socket UNIX `$XDG_RUNTIME_DIR/jarvis.sock`
(0600) y exige un token generado en el primer arranque en
`~/.config/jarvis/avisa.token` (0600, fuera del repo). Límites: 400 caracteres
de texto y 4 KiB por petición; lo que se pasa se rechaza, no se recorta.

Para que Claude Code avise al terminar, pega en `~/.claude/settings.json`
(no se modifica solo) y ajusta la ruta:

```json
"hooks": { "Stop": [ { "hooks": [
  { "type": "command", "command": "/RUTA/A/Jarvis/scripts/claude-code-hook.sh" } ] } ] }
```

El script lee el último mensaje de Claude y dice "terminé, tests en verde",
"fallaron N tests" o "terminé". Requiere `jarvis-avisa` en el PATH
(`pip install -e .`) o `JARVIS_AVISA=/ruta/al/comando`.

### Capacidades del plan «regeneración»

Todo integrado en el robot; lo no verificado en uso real está en «Límites conocidos».

- **Memoria persistente** (`tools/memoria.py`, local): perfil del usuario (`data/perfil.json`),
  diario con resumen de cada sesión (`data/diario/`) e inyección acotada al prompt
  (`memory.contexto_max_tokens`). Herramientas `que_recuerdas`, `ver_memoria` y `olvidar`:
  solo llegan por el parser (`llm_visible=False`), el LLM no las ve. `olvidar` es DELETE:
  prepara un plan y solo borra tras `/confirmar`; **no borra `history.json` ni los logs**.
- **Cerebro híbrido local/nube**: un clasificador por reglas (`claude.clasificador`) deja en
  Ollama lo simple (hora, apps, recordatorios, charla corta) y manda a Claude razonar,
  programar, analizar y planes; ante la duda, Claude. La tablet muestra un icono ☁ cuando
  respondió la nube. **«Prepárame el día»** (`preparame_el_dia`) junta agenda, correo y
  pendientes; `correos_recientes` lee Gmail en **solo lectura**: autoriza una vez con
  `python -m jarvis_local.tools.gauth` (token aparte `token_gmail.json`, no toca el de Calendar).
- **Emoción en voz y cuerpo** (`emocion.py`): Claude abre la respuesta con `[emocion:...]`
  (nombres de `robot_web/src/lib/robot/contrato.json`); Jarvis la quita antes de mostrar/hablar,
  el robot hace el gesto y la prosodia cambia. Sin Claude, la emoción se deduce por palabras.
  Voz elegible por nombre («cambia tu voz a gonzalo»). **Clonar una voz real NO está disponible.**
- **Proactivo con tacto** (`proactivo.py`): avisa de reuniones próximas, pausa tras horas de
  uso (inactividad con `xprintidle`; sin él, esa regla se desactiva sola) y CI en rojo; con
  «no me molestes una hora», horario de no molestar y tope de avisos por hora.
- **Cámara opcional** (`vision.camara: false`): detección local de cara con OpenCV
  (`pip install opencv-python-headless`); el robot te mira y te saluda al volver. Sin imágenes
  guardadas ni nube. Sin cv2 da un error accionable. **No probada con una cámara real.**
- **Visión**: zona señalada (Claude devuelve `[zona: ...]`; el robot recorta, resalta y mira
  ahí) y **visión continua opcional** (`vision.continua: false`): captura local periódica y
  consulta a Claude solo si la pantalla cambió; cuesta, se detiene al agotar el presupuesto.
- **Tarjetas en la tablet** (`ui/robot/tarjetas.py`, `robot_web/src/tarjetas.ts`): clima,
  agenda, correos, código, gráfico, imagen, memoria y plan.
- **Copiloto de Claude Code**: `jarvis-avisa` + `avisos.py` + `scripts/claude-code-hook.sh`
  (ver sección anterior). El script no toca tu `~/.claude/settings.json`: lo pegas tú.
- **Personalidad y ritual de arranque**: humor seco, honestidad explícita y confirmación en
  el prompt de sistema; al encender, el robot saluda según la hora con el nombre del perfil y
  resume lo pendiente (`arranque.ritual`), respetando no molestar y `voice.tts_enabled`.
- **Modo `--demo`** (guion de ~30 s) y `scripts/grabar_demo.sh` (ffmpeg + `pactl`, no
  instalados en la máquina de desarrollo; el clip **no está grabado**).

| Clave (`config.yaml`) | Defecto | Qué hace |
|---|---|---|
| `claude.clasificador` | `true` | Reparte local/nube por reglas |
| `claude.emocion` | `true` | Etiqueta `[emocion:...]` en las respuestas de Claude |
| `claude.vision_model` | (= `claude.model`) | Modelo de `ver_pantalla` |
| `memory.perfil` / `memory.resumen_sesion` | `true` | Perfil y resumen de sesión |
| `memory.contexto_max_tokens` | `350` | Tope del contexto de memoria inyectado |
| `voice.voz` | `jorge` | Voz por nombre (manda sobre `tts_voice`) |
| `voice.escucha_continua` / `voice.interrumpir` | `true` | Manos libres / barge-in |
| `proactivo.enabled` (+ `reuniones`, `pausa`, `ci`, `horario_no_molestar`) | `true` | Avisos proactivos |
| `proactivo.max_avisos_por_hora` | `4` | Tope de avisos |
| `arranque.ritual` | `true` | Saludo y resumen al arrancar |
| `vision.camara` | `false` | Cámara opcional |
| `vision.continua` / `continua_intervalo_s` | `false` / `30` | Visión continua |

### Límites conocidos

- **Barge-in**: el corte medido fue de ~5,7 s; el objetivo era <600 ms. La frase se detecta
  al acabar de decirla pero el corte espera a Whisper `small` en CPU. Sin cancelación de eco.
- **Gmail y Calendar reales sin autorizar** en la máquina de desarrollo: probados con dobles
  en tests, no contra las cuentas reales.
- **Cámara y micrófono reales sin probar** de punta a punta (los tests usan dobles).
- **Demo sin grabar**: `scripts/grabar_demo.sh` necesita ffmpeg y `pactl`, que no están aquí.
- Clonación de voz: no disponible (haría falta XTTS/OpenVoice y GPU).

---

## 🏗️ Estructura

```
Jarvis/                      (raíz del proyecto: config.yaml, secrets.yaml, data/, logs/)
├── robot_web/               Escena 3D del robot (TypeScript + three.js); compilada en robot_web/app/
├── jarvis_local/            El paquete Python
│   ├── cli.py               Punto de entrada
│   ├── jarvis.py            Orquestador: la cascada de 4 capas
│   ├── agent/               🆕 Tool calling
│   │   ├── registry.py        32 herramientas: esquema JSON + ejecutor
│   │   ├── selector.py        Preselección: qué herramientas ofrecer al LLM
│   │   └── loop.py            Bucle agéntico
│   ├── intent/parser.py     Parser determinista (camino rápido)
│   ├── fast_response.py     Respuestas instantáneas sin LLM
│   ├── tools/               17 herramientas: apps, archivos, web, clima, empleo…
│   ├── safety/              Políticas, permisos, secretos, auditoría
│   ├── voice/               STT · TTS · wake word · streaming
│   ├── storage/             Historial, memorias y 🆕 índice semántico
│   ├── memory_context/      Memorias activas y 🆕 recuerdo automático
│   └── ui/                  Interfaz web; robot/ (ventana flotante, paseo, puente) y hud/ (chat, voz, ViewModel)
└── test/                    1961 tests
```

## 🧪 Tests y calidad

```bash
python -m pytest test -q            # 1827 tests (Windows y Linux)
python -m pytest -m live            # 9 tests que pegan a APIs reales (nocturno en CI)
ruff check .                        # lint
python -m jarvis_local.cli doctor   # diagnóstico del entorno (Ollama, red, credenciales, micro)
```

Los tests que tocan una API exclusiva de un SO (`ctypes.windll` en Windows, `loginctl`/Wayland en Linux) se saltan solos en el SO que no les corresponde — no hace falta nada especial para correr la suite en cualquiera de los dos. Los tests `live` no corren por defecto (`-m 'not live'`); se ejecutan a mano o en el job nocturno de CI.

**CI en GitHub Actions**: tests en Python 3.11/3.12/3.13, lint (ruff), auditoría de seguridad (bandit + pip-audit), verificación de que ninguna credencial esté versionada, y un job nocturno que corre los tests `live` contra las APIs reales.

## 🧰 Stack

| | |
|---|---|
| **LLM** | Ollama + **llama3.2:3b** (2.0 GB, CPU): chat y routing del agente, un solo modelo. Tool calling nativo. qwen2.5:3b opcional como fallback del router. hermes3:3b evaluado y descartado (1/12 en la batería de routing — ver `docs/AUDITORIA_2026-09.md` §7) |
| **Embeddings** | bge-m3 (multilingüe — elegido midiendo: 4x mejor separación que nomic en español) |
| **STT** | faster-whisper (int8) |
| **TTS** | edge-tts neural · respaldo offline (SAPI5 en Windows, espeak-ng en Linux) |
| **Automatización** | Selenium · psutil · Pillow |
| **Linux nativo** | PipeWire (`wpctl`) para volumen, `playerctl` para multimedia, `xclip` para portapapeles, `.desktop`/Snap/Flatpak para el índice de apps, portal de escritorio (`org.freedesktop.portal.Screenshot`) para capturas |

## 🗺️ Evolución

- ✅ **Fase 1–2**: Chat local, herramientas de archivos/apps/terminal, capa de seguridad
- ✅ **Fase 3**: Voz (STT/TTS), wake word, memorias, UI, índice dinámico de apps
- ✅ **Fase 4**: Web, clima, ubicaciones, Wikipedia, correo, WolframAlpha, Calendar
- ✅ **Fase 5**: Selenium + búsqueda de empleo multi-portal
- ✅ **Fase 6**: **Agente con tool calling**, memoria semántica, voz por streaming, CI
- ✅ **Fase 7**: **Soporte Linux** (Ubuntu/GNOME): terminal, energía, volumen, portapapeles y apps con su API nativa; degradado explícito de la gestión de ventanas en Wayland
- ✅ **Fase 8 — eficacia** ([`PLAN_MAESTRO.md`](PLAN_MAESTRO.md)): auditoría funcionalidad por funcionalidad y arreglo con test que lo blinde. Fases A–D: huecos del parser (clima, notas, cálculo, ubicaciones), re-autorización accionable de Calendar/Spotify, apps que no se abren dos veces, instrumentación y poda de la latencia del agente, `jarvis doctor`, tests `live` + nocturno, prueba de voz e2e
- ✅ **Fase 9 — endurecimiento** ([`docs/PLAN_EJECUCION.md`](docs/PLAN_EJECUCION.md), A→J): VERIFY post-acción + auditoría append-only + salida estructurada (D), control de máquina — procesos/systemd/notificaciones (E), ventanas Wayland/brillo/red/Bluetooth (F), portapapeles (G), poda de código muerto — **visión y proactividad evaluadas y descartadas**, no integradas (H, ver más abajo), rediseño e iluminación del HUD (I), y endurecimiento final: banco de pruebas ampliado, rutas de error revisadas, traza por petición consultable, techos de recursos y timeouts, tests deterministas (J)
- ✅ **Fase 10**: HUD pro (PySide6/QtWidgets) integrado como interfaz de escritorio predeterminada (commit `2d61cb0`, 2026-09-25), con el HUD legado (QML) como respaldo automático si `hud_pro` falla al importarse; revisión completa de bugs de alta/media/baja severidad en todo `jarvis_local/` (PRs #4, #6, #7, 2026-10-13/14)
- ✅ **Fase 11**: **Jarvis es un robot** — el HUD (orbe, HUD pro y QML) se retiró; un robotcito 3D flotante, siempre encima, que pasea por la pantalla y abre una tablet con el chat y la voz (2026-12)
- ✅ **Fase 12 — regeneración** (2026-12): memoria persistente, cerebro híbrido local/nube + Gmail de solo lectura, emoción en voz y cuerpo, proactividad con tacto, cámara opcional, visión con zona señalada, tarjetas en la tablet, copiloto de Claude Code, ritual de arranque, barge-in y modo `--demo`. Verificado con tests y dobles; ver «Límites conocidos» (cámara, Gmail real y demo grabada pendientes)
- 💡 **Ideas evaluadas y descartadas** (no en el roadmap, por límites reales de esta máquina/escritorio — detalle en `docs/PLAN_EJECUCION.md` FASE H y sección J6): **visión** (OCR funciona en 0,6 s, pero la captura de pantalla automática y sin diálogos no es viable en GNOME+Wayland sin un compositor con `wlr-screencopy` o consentimiento interactivo en cada llamada) y **proactividad en segundo plano** (cualquier regla que consultara el LLM sin que el usuario preguntara violaba el requisito de "consumo en reposo indistinguible de cero"). Un **instalador** empaquetado sigue siendo una idea abierta, sin evaluar todavía.

## 📄 Licencia

JARVIS Local es **MIT** (ver `pyproject.toml`).

**Excepción — `gnome-extension/ventanas-jarvis@local/`:** esta extensión de
GNOME Shell (para listar/enfocar/cerrar ventanas en Wayland) es **GPL-2.0-or-later**
(`gnome-extension/ventanas-jarvis@local/LICENSE`), por ser un recorte de
[Window Calls](https://github.com/ickyicky/window-calls). Es la **primera
dependencia con licencia copyleft del proyecto**. No afecta a la licencia MIT
del resto: es un **programa aparte** que corre dentro de `gnome-shell` y se
comunica con JARVIS **solo por D-Bus** (separación a distancia; no hay
enlazado ni importación de código entre ambos). Detalle en
`docs/F4_2_EXTENSION_LECTURA.md`.

---

<sub>Proyecto personal de **Omar Hernández Rey**. Construido para correr en hardware real, no en una demo.</sub>
