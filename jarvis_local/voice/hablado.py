"""
JARVIS Local - Texto hablado: de markdown a lo que se debe pronunciar.

Claude responde con markdown (**negritas**, viñetas, tablas, bloques de código,
enlaces) y el TTS lo leía tal cual: "asterisco asterisco", "barra vertical"...
`a_hablado` convierte el texto en lo que una persona diría en voz alta. Es
determinista (sin LLM), idempotente y no toca el texto que se MUESTRA: solo
lo que se sintetiza.

`ConversorHablado` es la versión incremental para el streaming: acumula los
trozos del modelo y solo entrega texto hablado cuando ya no hay riesgo de
cortar dentro de `**...**`, de una fila de tabla o de un bloque de código.
"""
import re

BLOQUE_OMITIDO = "(bloque de código omitido)"

_FENCE = re.compile(r"^\s*(```|~~~)")
_REGLA = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_ENCABEZADO = re.compile(r"^\s*#{1,6}\s+(.*)$")
_VINETA = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.)])\s+(.*)$")
_CITA = re.compile(r"^\s*>+\s?(.*)$")
_SEPARADOR_CELDA = re.compile(r"^:?-+:?$")
_MARCADOR_LINEA = re.compile(r"^\s*(?:[-*+•>#|`~]|\d{1,2}[.)]\s)")

_IMAGEN = re.compile(r"!\[([^\]]*)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")
_ENLACE = re.compile(r"\[([^\]]+)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")
_AUTOENLACE = re.compile(r"<(https?://[^>\s]+)>")
_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>()\[\]]*[^\s<>()\[\].,;:!?'\"»”]",
    re.IGNORECASE,
)
_CODIGO_EN_LINEA = re.compile(r"`+([^`]*)`+")
_NEGRITA_CURSIVA = re.compile(r"(\*{1,3})(?=\S)(.+?)(?<=\S)\1")
_GUION_BAJO = re.compile(r"(?<!\w)(_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)")
_TACHADO = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿"
    "︀-️‍⃣←-⇿⤀-⥿\U000E0020-\U000E007F]"
)
_ESPACIO_ANTES_PUNTO = re.compile(r"\s+([.,;:!?])")
_FIN_FRASE = (".", "!", "?", "…", ":", ";")


def _dominio(m: re.Match) -> str:
    url = re.sub(r"^(?:https?://)?(?:www\.)?", "", m.group(0), flags=re.IGNORECASE)
    return re.split(r"[/?#:]", url, maxsplit=1)[0]


def _limpiar_inline(texto: str) -> str:
    """Quita el markdown en línea de un fragmento (sin estructura de líneas)."""
    texto = _AUTOENLACE.sub(r"\1", texto)
    texto = _IMAGEN.sub(r"\1", texto)
    texto = _ENLACE.sub(r"\1", texto)
    texto = _URL.sub(_dominio, texto)
    texto = _CODIGO_EN_LINEA.sub(r"\1", texto)
    for _ in range(2):  # **_anidado_**
        texto = _NEGRITA_CURSIVA.sub(r"\2", texto)
        texto = _GUION_BAJO.sub(r"\2", texto)
    texto = _TACHADO.sub(r"\1", texto)
    texto = texto.replace("*", "").replace("`", "").replace("|", " ")
    texto = _EMOJI.sub("", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    return _ESPACIO_ANTES_PUNTO.sub(r"\1", texto)


def _con_punto(texto: str) -> str:
    if texto and not texto.endswith(_FIN_FRASE):
        return texto + "."
    return texto


def _celdas(linea: str) -> list[str]:
    s = linea.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _es_separador(linea: str) -> bool:
    celdas = _celdas(linea)
    return bool(celdas) and all(_SEPARADOR_CELDA.match(c) for c in celdas if c) \
        and any(celdas)


def _es_fila(linea: str) -> bool:
    return linea.lstrip().startswith("|")


def _fila_hablada(celdas: list[str], cabecera: list[str] | None) -> str:
    partes = []
    for i, valor in enumerate(celdas):
        valor = _limpiar_inline(valor)
        if not valor:
            continue
        if cabecera and i == 0:
            partes.append(valor)        # 1ª celda: nombra la fila
            continue
        nombre = _limpiar_inline(cabecera[i]) if cabecera and i < len(cabecera) else ""
        partes.append(f"{nombre}: {valor}" if nombre else valor)
    if cabecera and len(partes) > 1:
        # «Velocidad: Python 3.11: rápido. Rust: muy rápido.» — un punto entre
        # columnas porque los valores suelen traer comas y punto y coma.
        return _con_punto(partes[0] + ": " + ". ".join(p.rstrip(".") for p in partes[1:]))
    return _con_punto(", ".join(partes))


_TITULO_ENFASIS = re.compile(r"^(\*\*|__)[^*_\n]+\1:?$")


def _una_pasada(md: str, continuacion: bool = False) -> str:
    salida: list[str] = []
    lineas = md.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    en_codigo = False
    cabecera: list[str] | None = None
    i = 0
    while i < len(lineas):
        linea = lineas[i]
        # La primera línea de una continuación ya perdió su inicio real: lo
        # que parezca un marcador (viñeta, fence, `|`) es solo texto.
        especial = not (continuacion and i == 0)
        if en_codigo:
            if _FENCE.match(linea):
                en_codigo = False
            i += 1
            continue
        if especial and _FENCE.match(linea):
            salida.append(BLOQUE_OMITIDO)
            if linea.count("```") < 2 and linea.count("~~~") < 2:
                en_codigo = True
            cabecera = None
            i += 1
            continue
        if especial and _es_fila(linea):
            if (cabecera is None and i + 1 < len(lineas)
                    and _es_fila(lineas[i + 1]) and _es_separador(lineas[i + 1])
                    and not _es_separador(linea)):
                cabecera = _celdas(linea)
                # La cabecera se anuncia una vez; las filas dicen «fila: col: valor».
                nombres = [c for c in (_limpiar_inline(x) for x in cabecera) if c]
                if nombres:
                    salida.append(_con_punto(", ".join(nombres)))
                i += 2  # cabecera + fila separadora
                continue
            if not _es_separador(linea):
                fila = _fila_hablada(_celdas(linea), cabecera)
                if fila:
                    salida.append(fila)
            i += 1
            continue
        cabecera = None
        if not linea.strip():
            i += 1
            continue
        texto = linea
        con_punto = False
        if especial:
            if _REGLA.match(linea):
                i += 1
                continue
            for patron in (_CITA, _ENCABEZADO, _VINETA):
                m = patron.match(texto)
                if m:
                    texto = m.group(1)
                    con_punto = patron is not _CITA
                    break
            # «**Resumen sobre Python**» sola en su línea es un título: pausa.
            if not con_punto and _TITULO_ENFASIS.match(texto.strip()):
                con_punto = True
        texto = _limpiar_inline(texto)
        if texto:
            salida.append(_con_punto(texto) if con_punto else texto)
        i += 1
    return re.sub(r"\s+", " ", " ".join(salida)).strip()


def a_hablado(md: str, _continuacion: bool = False) -> str:
    """Convierte markdown en el texto que se debe pronunciar.

    Idempotente: se itera hasta un punto fijo (una pasada puede destapar un
    marcador que estaba dentro de otro, p. ej. una viñeta que contiene `#`).
    """
    if not md:
        return ""
    actual = md
    for _ in range(4):
        nuevo = _una_pasada(actual, _continuacion)
        _continuacion = False
        if nuevo == actual:
            break
        actual = nuevo
    return actual


# ---------------------------------------------------------------------------
# Incremental (streaming)
# ---------------------------------------------------------------------------

_TERMINADOR = re.compile(r"(?<=[.!?])\s")


def _corte_estable(buf: str, continuacion: bool) -> int:
    """Índice hasta donde `buf` se puede convertir sin mirar lo que venga.

    Solo se corta tras una línea COMPLETA que no esté dentro de un bloque de
    código ni sea fila de tabla (la fila siguiente podría seguir la tabla y
    necesita su cabecera).
    """
    corte = pos = 0
    en_codigo = False
    for n, linea in enumerate(buf.splitlines(keepends=True)):
        if not linea.endswith("\n"):
            break
        pos += len(linea)
        especial = not (continuacion and n == 0)
        if en_codigo:
            en_codigo = not _FENCE.match(linea)
            if not en_codigo:
                corte = pos
            continue
        if especial and _FENCE.match(linea):
            en_codigo = linea.count("```") < 2 and linea.count("~~~") < 2
            if not en_codigo:
                corte = pos
            continue
        if especial and _es_fila(linea):
            continue
        corte = pos
    return corte


def _corte_prosa(cola: str, continuacion: bool) -> int:
    """Dentro de una línea de prosa aún incompleta, índice tras la última
    frase cuyo markdown en línea ya está cerrado; 0 si no hay ninguno."""
    if "\n" in cola:
        return 0
    if not continuacion and _MARCADOR_LINEA.match(cola):
        return 0
    corte = 0
    for m in _TERMINADOR.finditer(cola):
        previo = cola[:m.start()]
        if (previo.count("*") % 2 == 0 and previo.count("_") % 2 == 0
                and previo.count("`") % 2 == 0 and previo.count("~") % 2 == 0
                and previo.count("[") == previo.count("]")
                and previo.count("(") == previo.count(")")):
            corte = m.start()
    return corte


class ConversorHablado:
    """`a_hablado` por trozos: `alimentar(trozo)` devuelve el texto ya
    hablable (puede ser ""); `cerrar()` entrega lo que quede. Concatenados
    con espacios equivalen a `a_hablado` del texto entero, sea cual sea la
    forma de trocear la entrada."""

    def __init__(self) -> None:
        self._buf = ""
        self._cont = False  # el buffer empieza a mitad de una línea

    def _convertir(self, md: str) -> str:
        hablado = a_hablado(md, self._cont)
        self._cont = False
        return hablado

    def alimentar(self, trozo: str) -> str:
        self._buf += trozo
        piezas: list[str] = []
        corte = _corte_estable(self._buf, self._cont)
        if corte:
            piezas.append(self._convertir(self._buf[:corte]))
            self._buf = self._buf[corte:]
        k = _corte_prosa(self._buf, self._cont)
        if k:
            piezas.append(self._convertir(self._buf[:k]))
            self._buf = self._buf[k:]
            self._cont = True
        return " ".join(p for p in piezas if p)

    def cerrar(self) -> str:
        resto, self._buf = self._buf, ""
        return self._convertir(resto) if resto.strip() else ""
