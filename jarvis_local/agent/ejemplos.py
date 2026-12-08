"""Frases de ejemplo por herramienta: el lenguaje real del usuario.

Antes alimentaban los embeddings; ahora el selector léxico las usa como
vocabulario (con tolerancia a errores de escritura) para no perder frases
coloquiales que las pistas no cubren.
"""

EJEMPLOS: dict[str, list[str]] = {
    "abrir_aplicacion": [
        "abre chrome", "abreme el navegador", "lanza whatsapp",
        "necesito spotify abierto", "inicia visual studio code",
        "prendeme la calculadora",
    ],
    "cerrar_aplicacion": [
        "cierra word", "cierra el chrome", "cierrame whatsapp",
        "termina spotify", "cierra la calculadora", "sal de excel",
    ],
    "cerrar_todas_aplicaciones": [
        "cierra todos los programas", "cierra todas las aplicaciones",
        "cierra todo lo que abriste", "cierralo todo",
    ],
    "enviar_whatsapp": [
        "enviale un whatsapp a juan diciendo que ya voy",
        "mandale un mensaje a mi mama por whatsapp",
        "escribele al 3001234567 que llego tarde",
    ],
    "organizar_ventanas": [
        "minimiza todas las ventanas", "muestra el escritorio",
        "pon la ventana a la izquierda", "maximiza esa ventana",
    ],
    "resumen_del_dia": [
        "dame el resumen del dia", "ponme al dia", "como pinta mi dia",
        "el informe de la manana", "que hay para hoy",
    ],
    "leer_portapapeles": [
        "leeme el portapapeles", "que tengo en el portapapeles",
        "lee lo que acabo de copiar",
    ],
    "leer_archivo": [
        "leeme el archivo notas.txt", "lee el documento en voz alta",
        "leeme lo que dice ese archivo",
    ],
    "energia_del_equipo": [
        "apaga el computador", "reinicia el pc", "bloquea la sesion",
        "suspende el equipo", "cancela el apagado", "ya no lo apagues",
    ],
    "crear_recordatorio": [
        "recuerdame en 20 minutos sacar la comida",
        "avisame a las 3 que tengo reunion", "ponme una alarma en una hora",
        "que no se me olvide llamar al banco a las 5",
    ],
    "listar_recordatorios": [
        "que recordatorios tengo", "mis alarmas pendientes",
        "muestrame los recordatorios",
    ],
    "cancelar_recordatorio": [
        "cancela el recordatorio", "quita la alarma de las 3",
        "borra todos los recordatorios",
    ],
    "controlar_volumen": [
        "sube el volumen", "bajale al volumen", "pon el volumen al 50",
        "silencia el computador", "quita el silencio", "mas duro que no se oye",
    ],
    "controlar_musica": [
        "pausa la musica", "siguiente cancion", "devuelve la cancion",
        "reanuda la reproduccion", "cambia de tema",
    ],
    "estado_del_sistema": [
        "como anda mi maquina", "cuanta ram estoy usando", "mi pc esta lento",
        "como va la bateria", "que tiene ocupado el procesador",
        "revisa los recursos del equipo",
    ],
    "clima": [
        "que clima hace en Bogota", "va a llover manana", "hace frio en Cali",
        "que temperatura hay", "pronostico del tiempo", "esta soleado?",
    ],
    "buscar_empleo": [
        "busca trabajo de desarrollador", "hay vacantes de contador",
        "estoy buscando chamba", "consigueme pega de disenador",
        "ofertas laborales en Medellin", "quiero cambiar de empleo",
    ],
    "abrir_oferta_empleo": [
        "abre la oferta 2", "muestrame la primera vacante",
        "abreme la segunda", "quiero ver esa oferta",
    ],
    "wikipedia": [
        "quien es Gabriel Garcia Marquez", "hablame de Simon Bolivar",
        "quien diablos invento el telefono", "que sabes sobre la penicilina",
        "cuentame de la historia de Roma",
    ],
    "noticias": [
        "que paso hoy en el mundo", "dame los titulares",
        "echale un ojo a las noticias", "novedades de hoy",
    ],
    "contar_chiste": [
        "cuentame un chiste", "dime algo gracioso", "hazme reir",
        "ando aburrido", "algo divertido",
    ],
    "buscar_en_google": [
        "busca en google recetas", "googlea eso", "investiga en internet",
        "buscame informacion en la web",
    ],
    "abrir_sitio_web": [
        "abre github.com", "entra a youtube", "llevame a la pagina de gmail",
        "necesito abrir el correo web", "navega a wikipedia",
    ],
    "reproducir_en_spotify": [
        "pon bohemian rhapsody", "reproduce hotel california",
        "quiero escuchar imagine dragons", "ponme musica de bad bunny",
        "reproduce la cancion here comes the sun", "pon algo de rock en spotify",
    ],
    "pausar_spotify": [
        "pausa spotify", "pausa la musica en el celular", "deten spotify",
    ],
    "reanudar_spotify": [
        "reanuda spotify", "sigue la musica en el parlante",
    ],
    "siguiente_cancion_spotify": [
        "siguiente cancion en spotify", "salta la cancion en el celular",
    ],
    "cancion_anterior_spotify": [
        "cancion anterior en spotify", "vuelve a la cancion pasada en el parlante",
    ],
    "volumen_spotify": [
        "sube el volumen de spotify a 60", "pon el volumen de spotify en 30",
    ],
    "aleatorio_spotify": [
        "activa el aleatorio", "pon shuffle", "quita el aleatorio",
    ],
    "repetir_spotify": [
        "repite esta cancion", "repite toda la lista", "desactiva la repeticion",
    ],
    "que_suena_spotify": [
        "que suena", "que cancion esta sonando", "que esta sonando en spotify",
    ],
    "agregar_a_cola_spotify": [
        "agrega esta cancion a la cola", "pon bohemian rhapsody en la cola",
    ],
    "reproducir_playlist_spotify": [
        "pon mi playlist de running", "reproduce la lista de favoritos",
    ],
    "reproducir_album_spotify": [
        "pon el album de dark side of the moon", "reproduce el disco abbey road",
    ],
    "radio_spotify": [
        "pon radio de bad bunny", "quiero una radio basada en esta cancion",
    ],
    "listar_dispositivos_spotify": [
        "que dispositivos de spotify hay", "donde puedo poner la musica",
    ],
    "cambiar_dispositivo_spotify": [
        "cambia la musica al celular", "pasa spotify al parlante de la sala",
    ],
    "guardar_en_favoritos_spotify": [
        "guardame esta cancion", "agregala a mis me gusta",
    ],
    "reproducido_recientemente_spotify": [
        "que escuche recientemente", "historial de spotify",
    ],
    "reanudar_ultimo_spotify": [
        "retoma lo ultimo que sonaba", "sigue con lo que estaba escuchando",
    ],
    "reproducir_en_youtube": [
        "pon musica en youtube", "ponme un video de",
        "quiero escuchar una cancion en youtube", "busca ese video en youtube",
    ],
    "reproducir_musica_local": [
        "pon musica", "se me antoja escuchar algo", "reproduce mi playlist",
        "quiero oir musica",
    ],
    "tomar_nota": [
        "toma nota de esto", "apuntame que tengo que llamar al banco",
        "anota que compre cafe", "recuerdame esto por escrito",
    ],
    "captura_de_pantalla": [
        "toma una captura", "hazme un pantallazo", "screenshot de la pantalla",
        "captura lo que se ve",
    ],
    "ver_pantalla": [
        "que ves en mi pantalla", "lee lo que tengo abierto",
        "explicame este error que tengo en pantalla", "mira mi pantalla",
        "que estoy viendo",
    ],
    "enviar_correo": [
        "envia un correo a Omar", "mandale un mail al jefe",
        "escribele un correo diciendo que llego tarde",
    ],
    "buscar_archivo": [
        "busca el archivo informe.pdf", "donde esta mi documento",
        "encuentra el fichero de notas",
    ],
    "listar_archivos": [
        "lista los archivos de Documentos", "muestrame el contenido de Descargas",
        "que hay en mi carpeta de escritorio",
    ],
    "crear_carpeta": ["crea una carpeta llamada proyectos"],
    "crear_archivo": ["crea un archivo de texto con mis notas"],
    "borrar_archivo": ["borra el archivo viejo.txt", "elimina ese documento"],
    "ocultar_archivos": ["oculta los archivos de esa carpeta"],
    "calcular": [
        "cuanto es 5 mas 3 por 2", "calcula el 15 por ciento de 200",
        "resuelve x + 135 = 345",
    ],
    "preguntar_wolframalpha": [
        "cuanta poblacion tiene Japon", "a que distancia esta la luna",
        "cual es la velocidad de la luz",
    ],
    "ubicar_lugar": [
        "donde queda Tokio", "que tan lejos esta Cartagena",
        "ubicame ese lugar en el mapa",
    ],
    "mi_direccion_ip": ["cual es mi ip", "que direccion ip tengo"],
    "proximos_eventos": [
        "que tengo agendado", "mis proximos eventos", "como esta mi agenda",
    ],
    "correos_recientes": [
        "tengo correos nuevos", "revisa mi correo", "que correos me llegaron",
        "leeme los correos sin leer", "hay algo en mi bandeja de entrada",
    ],
    "preparame_el_dia": [
        "preparame el dia", "organizame el dia", "planifica mi dia",
        "armame el plan de hoy con bloques horarios", "que hago hoy y a que hora",
    ],
    "ejecutar_comando": ["ejecuta dir", "corre el comando ipconfig"],
    "cambiar_ventana": ["cambia de ventana", "pasa a la otra ventana"],
    "mostrar_ofertas_empleo": ["muestrame las ofertas en el navegador"],
    "navegar_con_selenium": ["navega con el navegador controlado"],
    "cerrar_navegador": ["cierra el navegador automatizado"],
    "recordar": [
        "recuerda que soy alergico a los mariscos",
        "no olvides que prefiero el cafe sin azucar",
        "ten en cuenta que trabajo en Bogota",
    ],
}
