# Regeneración 2 — precisión y velocidad

Rama `feature/razonamiento` (sin push). Fecha: 2026-12-05.

## Resultado de la batería (`python -m jarvis_local.eval.run_eval`, Claude en vivo)

| | Antes | Después |
|---|---|---|
| Aciertos | 95/105 (90 %) | 103/105 (98 %) |
| Segundos medios por frase | 1.76 | 1.42 |
| Duración de la batería | — | 150 s |

Fallos que quedan:
- «se me antoja escuchar algo de musica»: unas veces Claude pregunta qué poner (cuenta como acierto) y otras cede el turno al chat. No es determinista.
- «abreme la segunda», con ofertas de empleo previas: Claude vuelve a buscar el empleo antes de abrir la oferta. La acción final es correcta, pero hace una llamada de más.

Ajustes del arnés (no cambian el comportamiento de Jarvis):
- `CLARIFY` puede ser una opción más (`a|b|CLARIFY`).
- Cuando el parser marca una frase como `ambiguous`, cuenta como que pidió aclaración.
- Nuevo alias `spotify_pause`.

## Qué cambió

1. **Parser estricto:**
   - Prohibiciones («no abras…»): se contestan al momento, sin agente ni modelo.
   - Correcciones de lo que oye Whisper (sierra→cierra, spotifi).
   - «ciérralo» dentro de una orden con varias acciones.
   - Alarma con «ponga».
   - «abre el volumen» se trata como ambiguo.
   - Se quitaron falsos positivos de servicios y de empleo.
   - Nombres de apps con erratas: búsqueda difusa.
2. **Acciones certeras:**
   - El agente nunca elige herramientas con el 3B si Claude está disponible.
   - El prompt obliga a preguntar ante una orden ambigua o destructiva, y a no afirmar algo que el resultado de la herramienta no confirma.
3. **Velocidad y costo:**
   - Charla y preguntas simples: Haiku 5.5.
   - Razonamiento (cálculo, comparación, frases largas o compuestas): Sonnet 5.5.
   - El agente siempre usa Sonnet 5.5 con `thinking: between_tools` y `effort: medium`, así que no piensa antes de llamar a la herramienta. Con Haiku, el agente fallaba frases coloquiales (medido).
   - Precios separados por modelo en `config.yaml`.
4. **Voz:**
   - Se guarda la confianza de Whisper (`avg_logprob` mínimo).
   - Si es menor de `voice.stt_confianza_minima` (-1.0), Jarvis pregunta «¿Dijiste …?» y vuelve a escuchar sin pedir «Jarvis».
   - Modelo rápido: `base`.

## Prueba en vivo (`Jarvis.chat()`)

| Frase | Tiempo | Respuesta |
|---|---|---|
| hola jarvis, como estas | 0.1 s | saludo instantáneo |
| cual es la capital de mongolia | 0.7 s | «Ulán Bator» (Haiku) |
| 3 reuniones de 45 min desde las 9, ¿a qué hora termino? | 8.2 s | razona 135 min → 11:15 (Sonnet) |
| que hora es | 0.2 s | instantánea |
| no abras chrome | 0.2 s | «Entendido, senor. No lo hare.» |

## Límites conocidos (honestos)

- **Tope diario de 2 USD.** Las tres corridas de la batería (unas 290 llamadas, alrededor de 0.007 USD por llamada) lo agotaron hoy. Con el tope agotado, todo cae al 3B local, que en esta máquina tarda hasta 3 minutos por turno. Antes, «no abras chrome» llegaba al 3B, que ejecutaba una acción; ya está corregido. Si el tope se queda corto en el uso diario, hay que subirlo (`claude.presupuesto_diario_usd`).
- Los turnos de razonamiento con Sonnet tardan entre 5 y 9 s. Es el precio de razonar bien.
- El umbral de confianza de voz (-1.0) no se ha calibrado con la voz real de Omar.
