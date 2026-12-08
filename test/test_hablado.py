"""Texto hablado: el markdown de las respuestas no debe llegar al sintetizador."""
import random
import re
import sys
import types
from unittest.mock import patch

import numpy as np
import pytest

from jarvis_local.voice import tts
from jarvis_local.voice.hablado import BLOQUE_OMITIDO, ConversorHablado, a_hablado
from jarvis_local.voice.streaming import speak_stream, split_sentences

# ── reglas concretas ─────────────────────────────────────────────────────


def test_encabezados_negritas_y_enfasis():
    assert a_hablado("## Título\n**Hola** __mundo__ y *tú* _eres_ ~~no~~ genial") == \
        "Título. Hola mundo y tú eres no genial"


def test_codigo_en_linea_conserva_el_contenido():
    assert a_hablado("Ejecuta `pip install numpy` ahora.") == "Ejecuta pip install numpy ahora."


def test_vinetas_pasan_a_frases_con_punto():
    md = "Pasos:\n- Abrir la caja\n* Sacar el cable.\n+ Conectar\n1. Primero\n2) Segundo"
    assert a_hablado(md) == (
        "Pasos: Abrir la caja. Sacar el cable. Conectar. Primero. Segundo.")


def test_tabla_se_lee_fila_a_fila_con_la_cabecera():
    md = "| Modelo | Precio |\n|---|:--:|\n| Haiku | 52,3% |\n| Sonnet | 10 |"
    assert a_hablado(md) == "Modelo, Precio. Haiku: Precio: 52,3%. Sonnet: Precio: 10."


def test_tabla_sin_separador_no_inventa_cabecera():
    assert a_hablado("| a | b |\n| c | d |") == "a, b. c, d."


def test_bloque_de_codigo_se_omite():
    md = "Antes.\n```python\nx = 1 * 2\nprint(x)\n```\nDespués."
    assert a_hablado(md) == f"Antes. {BLOQUE_OMITIDO} Después."


def test_bloque_de_codigo_sin_cerrar_se_omite_hasta_el_final():
    assert a_hablado("Mira:\n```\nrm -rf /") == f"Mira: {BLOQUE_OMITIDO}"


def test_enlaces_y_urls():
    assert a_hablado("Lee [la guía](https://x.org/a?b=1) ya.") == "Lee la guía ya."
    assert a_hablado("Ve a https://www.example.com/ruta/larga?q=1.") == "Ve a example.com."
    assert a_hablado("Entra en www.foo.org/x, luego sigue") == "Entra en foo.org, luego sigue"
    assert a_hablado("<https://docs.python.org/3/>") == "docs.python.org"


def test_emojis_fuera():
    assert a_hablado("Listo ✅ el envío 🚀🎉.") == "Listo el envío."


def test_conserva_numeros_unidades_y_nombres():
    t = "Python 3.11 usa 52,3% de RAM: 8 GB, 2,5 GHz y 1.500 euros. Dijo Ana Gómez."
    assert a_hablado(t) == t


def test_texto_plano_sale_igual():
    t = "Hola, soy Jarvis. ¿Cómo estás? Hoy hace 21 grados en Bogotá."
    assert a_hablado(t) == t


def test_colapsa_espacios_y_saltos():
    assert a_hablado("a   b\n\n\nc \t d") == "a b c d"


def test_vacio_y_solo_markdown():
    assert a_hablado("") == ""
    assert a_hablado("***\n---\n") == ""
    assert a_hablado("🚀") == ""


def test_no_trata_un_anio_al_inicio_como_numeracion():
    assert a_hablado("2024. Fue un buen año.") == "2024. Fue un buen año."


def test_guion_bajo_dentro_de_palabra_no_es_enfasis():
    assert a_hablado("la variable mi_variable_larga") == "la variable mi_variable_larga"


@pytest.mark.parametrize("raro", [
    "- # **x**", "* |a|b|", "`*x*`", "**`a`**", "1. - 2. foo", "> - **q**", "| **a** | `b` |",
])
def test_idempotente_en_casos_raros(raro):
    una = a_hablado(raro)
    assert a_hablado(una) == una


# ── respuestas realistas ─────────────────────────────────────────────────

RESPUESTAS = [
    # 1 lista numerada con negritas
    """Aquí tienes los pasos para instalar **Python 3.11** en Ubuntu:

1. **Actualiza** los paquetes con `sudo apt update`.
2. **Instala** el intérprete: `sudo apt install python3.11`.
3. **Verifica** la versión, debería decir 3.11.9.

¡Listo! Tardas unos 5 minutos.""",
    # 2 tabla de comparación
    """Comparación de modelos:

| Modelo | Velocidad | Costo por millón |
|--------|:---------:|-----------------:|
| **Haiku** | alta | 1,25 USD |
| **Sonnet** | media | 15 USD |
| **Opus** | baja | 75 USD |

En resumen, Haiku es el más barato.""",
    # 3 código
    """Este script suma dos números:

```python
def suma(a, b):
    return a + b  # 42
print(suma(2, 3))
```

Al ejecutarlo imprime 5. Puedes cambiar los valores libremente.""",
    # 4 enlaces
    """Consulta la [documentación oficial](https://docs.python.org/3.11/library/) y también
[este tutorial](https://www.realpython.com/tutorials/) para profundizar. La página
https://www.wikipedia.org/ explica los conceptos básicos.""",
    # 5 emojis
    """¡Buenas noticias! 🎉 El despliegue terminó sin errores ✅. Tienes 3 alertas nuevas 🔔
y la temperatura es de 21,5 °C 🌡️. Todo bajo control 😎.""",
    # 6 encabezados y viñetas
    """# Informe semanal

## Resultados
- Ventas: **1.250** unidades (+8,5 %)
- Devoluciones: *solo* 12 casos
- Clientes nuevos: 340

## Próximos pasos
* Contratar personal adicional
* Revisar el presupuesto del trimestre""",
    # 7 mezcla
    """Para **configurar** el servidor sigue estos pasos:

1. Edita el archivo `config.yaml` y cambia el puerto a 8080.
2. Reinicia con `systemctl restart jarvis`.

```bash
systemctl status jarvis
```

Más detalles en https://www.ejemplo.com/ayuda. Si falla, avisa.""",
    # 8 tabla con celdas con formato
    """Estado de los servicios:

| Servicio | Estado | Latencia |
|---|---|---|
| `api` | **activo** | 120 ms |
| `worker` | caído | 0 ms |
| [panel](https://panel.interno.dev/x) | activo | 45 ms |""",
    # 9 cita y regla
    """> Recuerda guardar tu trabajo frecuentemente.

---

La **versión 2.4.1** corrige 17 errores y mejora el rendimiento un 30 %.""",
    # 10 prosa con énfasis dentro de frases largas
    """Claro, Omar. El **resultado final** fue de 98,6 puntos sobre 100. Eso significa que
*todas* las pruebas pasaron. Además, el informe indica que __ningún__ módulo quedó pendiente.
Hablamos mañana a las 10:30 con el equipo de Bogotá.""",
]


def _sin_codigo_ni_urls(md: str) -> str:
    md = re.sub(r"```.*?(```|$)", " ", md, flags=re.DOTALL)
    md = re.sub(r"\]\([^)]*\)", "]", md)
    md = re.sub(r"(?:https?://|www\.)\S+", " ", md)
    return md


@pytest.mark.parametrize("md", RESPUESTAS)
def test_propiedades_de_respuestas_reales(md):
    h = a_hablado(md)
    assert h
    assert a_hablado(h) == h, "no es idempotente"
    for prohibido in ("*", "#", "|", "```", "](", "`", "_"):
        assert prohibido not in h, f"quedó {prohibido!r}: {h}"
    assert "  " not in h and "\n" not in h

    visible = _sin_codigo_ni_urls(md)
    sin_marcadores = re.sub(r"(?m)^\s*\d{1,2}[.)]\s+", "", visible)  # 1. 2. de listas
    for numero in re.findall(r"\d+(?:[.,]\d+)*", sin_marcadores):
        assert numero in h, f"se perdió el número {numero!r}"

    for fila in re.findall(r"(?m)^\|.*\|\s*$", md):
        if re.fullmatch(r"[\s|:\-]+", fila):
            continue
        for celda in (c.strip() for c in fila.strip().strip("|").split("|")):
            limpia = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", celda).replace("*", "").replace("`", "")
            assert limpia in h, f"falta la celda {limpia!r}"

    palabras_h = set(re.findall(r"[^\W\d_]{4,}", h))
    for palabra in re.findall(r"[^\W\d_]{4,}", visible):
        assert palabra in palabras_h, f"se perdió la palabra {palabra!r}"


# ── streaming ────────────────────────────────────────────────────────────

def _frases_en_stream(trozos):
    frases: list[str] = []
    speak_stream(iter(trozos), frases.append)
    return frases


def _trocear(texto, rng):
    trozos, i = [], 0
    while i < len(texto):
        n = rng.choice([1, 1, 2, 3, 5, 8, 13, 40])
        trozos.append(texto[i:i + n])
        i += n
    return trozos


@pytest.mark.parametrize("md", RESPUESTAS)
def test_streaming_no_depende_de_como_se_trocee(md):
    esperado = _frases_en_stream([md])
    assert " ".join(esperado) == a_hablado(md)
    rng = random.Random(1234)
    for _ in range(25):
        assert _frases_en_stream(_trocear(md, rng)) == esperado


def test_streaming_no_parte_dentro_de_negritas_ni_codigo_ni_tablas():
    md = ("Esto es **muy importante. De verdad** y sigue aquí.\n"
          "| A | B |\n|---|---|\n| uno. dos | tres |\n"
          "```\nfoo. bar.\n```\nFin del asunto, gracias.")
    frases = _frases_en_stream(list(md))   # un carácter por trozo
    assert " ".join(frases) == a_hablado(md)
    assert not any(c in " ".join(frases) for c in "*|`")
    assert BLOQUE_OMITIDO in " ".join(frases)


def test_streaming_habla_la_primera_frase_sin_esperar_el_salto_de_linea():
    conv = ConversorHablado()
    assert conv.alimentar("Hola, esto es la primera frase del texto. Y la segunda es") \
        == "Hola, esto es la primera frase del texto."
    assert conv.alimentar(" larga.") == ""
    assert conv.cerrar() == "Y la segunda es larga."


def test_split_sentences_sigue_sin_cortar_decimales():
    frases, resto = split_sentences("Python 3.11 ya está disponible para todos. Sigue")
    assert frases == ["Python 3.11 ya está disponible para todos."]
    assert resto == "Sigue"


def test_streaming_devuelve_el_texto_visual_intacto():
    md = "**Hola** mundo, esto es una prueba larga de verdad.\n- uno\n"
    assert speak_stream(iter(_trocear(md, random.Random(1))), lambda _f: None) == md.strip()


# ── los dos caminos de TTS reciben texto sin markdown ───────────────────

MD = "## Aviso\n**Hola** Omar: visita [la guía](https://www.ejemplo.com/x) 🚀"
HABLADO = "Aviso. Hola Omar: visita la guía"


def test_tts_speak_sintetiza_y_cachea_sin_markdown():
    vistos = {"edge": [], "cache": []}

    async def _edge(texto):
        vistos["edge"].append(texto)
        return b"mp3"

    audio = np.zeros(1024, dtype=np.float32)
    with (
        patch.object(tts, "_edge_generate_async", side_effect=_edge),
        patch.object(tts, "_cache_get", side_effect=lambda t: vistos["cache"].append(t) or b""),
        patch.object(tts, "_cache_put") as put,
        patch.object(tts, "_mp3_bytes_to_numpy", return_value=(audio, 24000)),
        patch.object(tts, "_play_numpy", return_value=True),
    ):
        assert tts.speak(MD) is True

    assert vistos["edge"] == [HABLADO]
    assert vistos["cache"] == [HABLADO]
    assert put.call_args[0][0] == HABLADO


def test_tts_speak_con_solo_markdown_no_sintetiza():
    with patch.object(tts, "_edge_generate_async") as edge:
        assert tts.speak("🚀\n---") is False
    edge.assert_not_called()


def test_voice_service_sintetiza_sin_markdown(qapp, monkeypatch):
    from jarvis_local.ui.hud.viewmodel import ViewModel
    from jarvis_local.ui.hud.voice_service import VoiceService

    monkeypatch.setitem(sys.modules, "sounddevice", types.ModuleType("sounddevice"))
    v = VoiceService(ViewModel())
    vistos: list[str] = []

    def _resolver(texto):
        vistos.append(texto)
        return None, 0

    monkeypatch.setattr(v, "_resolve_samples", _resolver)
    v._speak(MD)
    v._speak("🚀 ---")          # nada que decir: ni se intenta sintetizar
    assert vistos == [HABLADO]


def test_titulo_en_negrita_solo_en_su_linea_lleva_pausa():
    # Respuesta E real: «**Resumen sobre Python**» se pegaba a la viñeta.
    h = a_hablado("**Resumen sobre Python**\n- **Qué es:** un lenguaje")
    assert h == "Resumen sobre Python. Qué es: un lenguaje."
    assert a_hablado(h) == h
    assert a_hablado("Es **muy** rápido") == "Es muy rápido"
