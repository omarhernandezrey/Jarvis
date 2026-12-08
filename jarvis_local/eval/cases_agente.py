"""
Casos para comparar proveedores (Claude Haiku vs Sonnet) en las capas 3 y 4.

A diferencia de `cases.py` (contrato del router completo), aqui solo hay frases
que el parser deterministico NO resuelve: peticiones indirectas que obligan al
modelo a elegir herramienta y argumentos, y conversacion pura donde NO debe
disparar ninguna.

Cada caso: (entrada, herramienta_esperada, argumentos_esperados, categoria)

  herramienta_esperada   "a|b" = cualquiera vale; None = ninguna herramienta.
  argumentos_esperados   {argumento: fragmento}: el valor que dio el modelo debe
                         contener el fragmento (sin tildes ni mayusculas). Solo
                         se comprueba si la herramienta elegida tiene ese
                         argumento; {} = no se evaluan argumentos.
"""

HERRAMIENTA = [
    ("cuéntame cómo va el disco de este computador", "estado_del_sistema", {}),
    ("me pregunto si necesitaré paraguas mañana en Cali", "clima", {"city": "cali"}),
    ("qué tal está el día por Barranquilla, hace calor?", "clima",
     {"city": "barranquilla"}),
    ("tengo ganas de reírme un rato", "contar_chiste", {}),
    ("quisiera saber qué hay guardado en mi carpeta de descargas",
     "listar_archivos", {"path": "descargas"}),
    ("me ayudas a encontrar vacantes de analista de datos en Medellín",
     "buscar_empleo|mostrar_ofertas_empleo",
     {"puesto": "analista", "ciudad": "medellin"}),
    ("quién era Gabriel García Márquez", "wikipedia", {"topic": "garcia marquez"}),
    ("ponme al tanto de lo que pasa en el mundo hoy", "noticias|resumen_del_dia", {}),
    ("cuánto es el 15 por ciento de 480", "calcular|preguntar_wolframalpha",
     {"expression": "480", "question": "480"}),
    ("sube un poco el sonido que no escucho nada", "controlar_volumen",
     {"accion": "sub"}),
    ("avísame en 20 minutos que saque la ropa de la lavadora",
     "crear_recordatorio", {"minutos": "20", "texto": "ropa"}),
    ("qué tengo en la agenda esta semana", "proximos_eventos|resumen_del_dia", {}),
    ("me dices por dónde queda el Museo del Oro", "ubicar_lugar",
     {"place": "museo del oro"}),
    ("qué tengo copiado en el portapapeles", "leer_portapapeles", {}),
    ("guarda en tus apuntes que la clave del wifi cambia el lunes",
     "tomar_nota|recordar", {"text": "wifi"}),
    ("quiero ver la página de la Universidad Nacional",
     "abrir_sitio_web|buscar_en_google|navegar_con_selenium", {}),
    ("me provoca oír algo de Juanes",
     "reproducir_en_spotify|radio_spotify|reproducir_musica_local|reproducir_en_youtube",
     {"song": "juanes", "query": "juanes"}),
    ("cómo se llama la canción que está sonando", "que_suena_spotify", {}),
    ("deja la pantalla despejada, esconde todas las ventanas",
     "organizar_ventanas", {"accion": "minimizar"}),
    ("me hace falta la calculadora", "abrir_aplicacion", {"app": "calc"}),
    ("cuál es mi dirección de red ahora mismo", "mi_direccion_ip", {}),
    ("qué alarmas tengo programadas", "listar_recordatorios", {}),
    ("averíguame en internet recetas de ajiaco", "buscar_en_google",
     {"query": "ajiaco"}),
    ("deja el volumen en la mitad", "controlar_volumen|volumen_spotify",
     {"nivel": "50"}),
]

CONVERSACION = [
    ("qué es Kubernetes", None, {}),
    ("explícame la diferencia entre un proceso y un hilo", None, {}),
    ("gracias, muy claro", None, {}),
    ("cómo te sientes hoy", None, {}),
    ("qué piensas de la inteligencia artificial", None, {}),
    ("recomiéndame un nombre para mi perro", None, {}),
    ("escribe un haiku sobre la lluvia", None, {}),
    ("hoy me siento cansado y sin ganas de nada", None, {}),
    ("ayúdame a redactar una disculpa para mi jefe", None, {}),
    ("qué es una API REST", None, {}),
    ("dame un consejo para dormir mejor", None, {}),
    ("no sé si estudiar Python o JavaScript, tú qué dices", None, {}),
]


def todos() -> list[tuple[str, str | None, dict, str]]:
    return ([(e, h, a, "herramienta") for e, h, a in HERRAMIENTA]
            + [(e, h, a, "conversacion") for e, h, a in CONVERSACION])
