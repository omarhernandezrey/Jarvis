"""Fase 3: clasificador local/nube del cliente híbrido, indicador de cerebro,
`preparame_el_dia` y `correos_recientes` (Gmail, solo lectura)."""
import json
import os
import time
from datetime import datetime
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from jarvis_local.agent import decision_log, loop  # noqa: E402
from jarvis_local.agent.registry import execute, get_tool  # noqa: E402
from jarvis_local.intent.parser import parse_intent  # noqa: E402
from jarvis_local.ollama_client import claude_usage  # noqa: E402
from jarvis_local.ollama_client.client import OllamaClient  # noqa: E402
from jarvis_local.ollama_client.hybrid import (  # noqa: E402
    LOCAL,
    NUBE,
    HybridClient,
    clasificar_dificultad,
)
from jarvis_local.safety.policy import ActionStatus, RiskLevel  # noqa: E402
from jarvis_local.tools import catalog, dia, gauth, gcalendar, gmail  # noqa: E402

ERROR_ACCIONABLE = "Autoriza Gmail con: python -m jarvis_local.tools.gauth"


# ── (a) clasificador de dificultad ──────────────────────────────────────

FRASES_LOCALES = [
    "que hora es",
    "que dia es hoy",
    "abre el navegador",
    "abre spotify",
    "sube el volumen",
    "pon el brillo al 50",
    "recuerdame llamar a mama a las 5",
    "que recordatorios tengo",
    "hola jarvis",
    "gracias",
]
FRASES_DE_NUBE = [
    "explicame por que el cielo es azul",
    "escribe una funcion en python que ordene una lista",
    "analiza las ventajas y desventajas de migrar a postgres",
    "que ves en la pantalla",
    "preparame el dia",
    "hazme un plan para aprender ingles en tres meses",
    "depura este error: TypeError undefined is not a function",
    "compara react con vue y dime cual me conviene",
    "resume este texto y dame las ideas clave",
    "disena la arquitectura de una api rest para una tienda",
]


@pytest.mark.parametrize("frase", FRASES_LOCALES)
def test_el_router_deja_en_local_lo_sencillo(frase):
    assert clasificar_dificultad(frase).cerebro == LOCAL


@pytest.mark.parametrize("frase", FRASES_DE_NUBE)
def test_el_router_manda_a_la_nube_lo_dificil(frase):
    assert clasificar_dificultad(frase).cerebro == NUBE


def test_son_veinte_frases_tipo():
    assert len(FRASES_LOCALES) == 10 and len(FRASES_DE_NUBE) == 10


def test_ante_la_duda_va_a_la_nube():
    ruta = clasificar_dificultad("los pinguinos del sur y su extrana costumbre invernal")
    assert (ruta.cerebro, ruta.motivo) == (NUBE, "duda")


def test_varias_acciones_sencillas_siguen_en_local():
    assert clasificar_dificultad("abre spotify y sube el volumen").cerebro == LOCAL


def test_accion_sencilla_mas_razonamiento_va_a_la_nube():
    ruta = clasificar_dificultad("abre chrome y explicame que es una api rest")
    assert ruta.cerebro == NUBE


def test_si_las_reglas_rapidas_fallan_siguen_las_de_respaldo():
    with patch("jarvis_local.intent.parser.parse_intent", side_effect=RuntimeError("x")):
        assert clasificar_dificultad("abre la calculadora").cerebro == LOCAL
        assert clasificar_dificultad("programa un script en python").cerebro == NUBE


# ── (a) el híbrido respeta la ruta, el presupuesto y el respaldo ────────

class _Reloj:
    def __init__(self, ahora):
        self.ahora = ahora

    def __call__(self):
        return self.ahora


@pytest.fixture
def gasto(tmp_path, monkeypatch):
    cfg = {"presupuesto_diario_usd": 2.0, "presupuesto_mensual_usd": 55}
    monkeypatch.setattr(claude_usage, "_ruta", lambda: tmp_path / "claude_usage.json")
    monkeypatch.setattr(claude_usage, "_cfg", lambda: cfg)
    monkeypatch.setattr(claude_usage, "_ahora", _Reloj(datetime(2026, 12, 4, 10, 0)))
    return cfg


USO = {"input_tokens": 100, "output_tokens": 200}
MENSAJES = [{"role": "user", "content": "u"}]


def _hibrido():
    claude = MagicMock()
    claude.model = "claude-haiku-5-5"
    claude.ultimo_uso = None
    claude.chat_with_tools.return_value = {"role": "assistant", "content": "nube"}
    return HybridClient(claude=claude, usar_config=False), claude


def _ollama(contenido="local"):
    return patch.object(OllamaClient, "chat_with_tools",
                        return_value={"role": "assistant", "content": contenido})


def test_turno_local_el_agente_lo_elige_claude(gasto):
    """Regeneración 2: la ruta LOCAL solo deja la CONVERSACIÓN en Ollama.
    Elegir herramientas nunca lo hace el 3B si Claude está disponible."""
    h, claude = _hibrido()
    h.iniciar_turno("abre la calculadora")
    assert h.ruta_turno.cerebro == LOCAL
    assert h.claude_para_agente() is True
    with _ollama():
        assert h.chat_with_tools(MENSAJES, [])["content"] == "nube"
    claude.chat_with_tools.assert_called_once()


def test_turno_local_la_charla_sigue_en_ollama(gasto):
    h, claude = _hibrido()
    h.iniciar_turno("abre la calculadora")
    with patch.object(OllamaClient, "chat", return_value="local") as base:
        h.chat(MENSAJES)
    base.assert_called_once()
    claude.chat.assert_not_called()


def test_turno_dificil_lo_responde_claude(gasto):
    h, claude = _hibrido()
    h.iniciar_turno("explicame por que el cielo es azul")
    assert h.ruta_turno.cerebro == NUBE
    with _ollama():
        assert h.chat_with_tools(MENSAJES, [])["content"] == "nube"
    claude.chat_with_tools.assert_called_once()
    assert h.cerebro == "nube"


def test_sin_texto_no_se_clasifica_y_rige_lo_de_siempre(gasto):
    h, claude = _hibrido()
    h.iniciar_turno()
    assert h.ruta_turno is None
    with _ollama():
        assert h.chat_with_tools(MENSAJES, [])["content"] == "nube"


def test_clasificador_apagado_todo_va_a_claude(gasto):
    h, claude = _hibrido()
    h.clasificador = False
    h.iniciar_turno("abre la calculadora")
    assert h.ruta_turno is None
    assert h.claude_para_agente() is True


def test_sin_claude_no_se_clasifica(gasto):
    h = HybridClient(usar_config=False)
    h.iniciar_turno("explicame la relatividad")
    assert h.ruta_turno is None and h.cerebro == "local"


def test_un_turno_nuevo_olvida_la_ruta_y_el_cerebro_anteriores(gasto):
    h, _ = _hibrido()
    h.iniciar_turno("explicame por que el cielo es azul")
    with _ollama():
        h.chat_with_tools(MENSAJES, [])
    assert h.cerebro == "nube"
    h.iniciar_turno("que hora es")
    assert h.cerebro == "local" and h.ruta_turno.cerebro == LOCAL


def test_presupuesto_agotado_avisa_y_sigue_en_local(gasto):
    gasto["presupuesto_diario_usd"] = 0.0001
    claude_usage.registrar({**USO, "model": "claude-haiku-5-5"})
    h, claude = _hibrido()
    h.iniciar_turno("explicame por que el cielo es azul")
    assert h.ruta_turno.cerebro == NUBE          # la pidió para la nube...
    with patch.object(OllamaClient, "chat", side_effect=lambda *a, **k: iter(["local"])):
        texto = "".join(h.chat(MENSAJES, stream=True))
    assert texto.startswith("Aviso, senor: se alcanzó el presupuesto diario")
    assert texto.endswith("local")               # ...pero respondió Ollama
    claude.chat.assert_not_called()
    assert h.cerebro == "local"


def test_si_claude_falla_responde_ollama(gasto):
    from jarvis_local.ollama_client.claude import ClaudeError
    h, claude = _hibrido()
    claude.chat_with_tools.side_effect = ClaudeError("caído")
    h.iniciar_turno("explicame por que el cielo es azul")
    with _ollama():
        assert h.chat_with_tools(MENSAJES, [])["content"] == "local"
    assert h.cerebro == "local"


# ── (b) indicador de nube en ChatService ────────────────────────────────

def _turno_chat_service(monkeypatch, cliente, last_reply_kind="chat",
                        tool_name="", tool_ok=True):
    from PySide6.QtWidgets import QApplication

    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel

    app = QApplication.instance() or QApplication([])

    class _Jarvis:
        def __init__(self):
            self.client = cliente
            self.last_reply_kind = last_reply_kind
            self.last_tool_name = tool_name
            self.last_tool_ok = tool_ok

        def chat(self, text):
            return "listo"

    svc = ChatService(ViewModel(), ConversationModel())
    monkeypatch.setattr(svc, "_ensure_jarvis", lambda: setattr(svc, "_jarvis", _Jarvis()))
    emitidos = []
    svc.cerebroChanged.connect(emitidos.append)
    svc.send("hola")
    t0 = time.monotonic()
    while svc.busy and time.monotonic() - t0 < 5:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    return svc, emitidos


def test_chat_service_arranca_en_local():
    from PySide6.QtWidgets import QApplication

    from jarvis_local.ui.hud.chat_service import ChatService
    from jarvis_local.ui.hud.conversation_model import ConversationModel
    from jarvis_local.ui.hud.viewmodel import ViewModel
    QApplication.instance() or QApplication([])
    assert ChatService(ViewModel(), ConversationModel()).cerebro == "local"


@pytest.mark.parametrize("cerebro", ["nube", "local"])
def test_chat_service_publica_el_cerebro_del_turno(monkeypatch, cerebro):
    cliente = MagicMock()
    cliente.cerebro = cerebro
    svc, emitidos = _turno_chat_service(monkeypatch, cliente)
    assert svc.cerebro == cerebro
    assert emitidos == [cerebro]


def test_chat_service_la_vision_de_pantalla_cuenta_como_nube(monkeypatch):
    """La visión llama a Claude por fuera del cliente híbrido."""
    cliente = MagicMock()
    cliente.cerebro = "local"
    svc, emitidos = _turno_chat_service(monkeypatch, cliente, "tool", "see_screen")
    assert svc.cerebro == "nube" and emitidos == ["nube"]
    svc, emitidos = _turno_chat_service(monkeypatch, cliente, "tool", "see_screen",
                                        tool_ok=False)
    assert emitidos == ["local"]
    svc, emitidos = _turno_chat_service(monkeypatch, cliente, "tool", "open_app")
    assert emitidos == ["local"]


def test_chat_service_con_cliente_sin_indicador_dice_local(monkeypatch):
    svc, emitidos = _turno_chat_service(monkeypatch, object())
    assert svc.cerebro == "local" and emitidos == ["local"]


# ── (d) correos_recientes ───────────────────────────────────────────────

@pytest.fixture
def google_sin_nada(tmp_path, monkeypatch):
    """Ni cliente OAuth ni token: la máquina de alguien que no autorizó."""
    monkeypatch.setattr(gcalendar, "CREDENTIALS_FILE", tmp_path / "credentials.json")
    monkeypatch.setattr(gauth, "GMAIL_TOKEN_FILE", tmp_path / "token_gmail.json")
    return tmp_path


def test_correos_sin_credenciales_devuelve_error_accionable(google_sin_nada):
    plan = gmail.correos_recientes()
    assert plan.status == ActionStatus.ERROR
    assert ERROR_ACCIONABLE in plan.result
    texto, pendiente = execute("correos_recientes", {})
    assert ERROR_ACCIONABLE in texto and pendiente is False


def test_correos_con_cliente_pero_sin_token_devuelve_error_accionable(google_sin_nada):
    (google_sin_nada / "credentials.json").write_text("{}", encoding="utf-8")
    plan = gmail.correos_recientes()
    assert plan.status == ActionStatus.ERROR
    assert plan.result == ERROR_ACCIONABLE


def test_correos_con_token_revocado_pide_autorizar(google_sin_nada):
    (google_sin_nada / "credentials.json").write_text("{}", encoding="utf-8")
    (google_sin_nada / "token_gmail.json").write_text("{}", encoding="utf-8")
    with patch.object(gauth, "cargar_credenciales",
                      side_effect=gcalendar.ReauthRequired("revocado")):
        plan = gmail.correos_recientes()
    assert plan.status == ActionStatus.ERROR
    assert ERROR_ACCIONABLE in plan.result


def _servicio_gmail(mensajes):
    """Doble del cliente de la API de Gmail."""
    servicio = MagicMock()
    api = servicio.users.return_value.messages.return_value
    api.list.return_value.execute.return_value = {
        "messages": [{"id": m["id"]} for m in mensajes]}
    por_id = {m["id"]: m for m in mensajes}
    api.get.side_effect = lambda **k: MagicMock(
        execute=MagicMock(return_value=por_id[k["id"]]))
    return servicio, api


def _mensaje(ident, de, asunto, no_leido=True):
    return {"id": ident, "labelIds": ["INBOX"] + (["UNREAD"] if no_leido else []),
            "payload": {"headers": [
                {"name": "From", "value": de}, {"name": "Subject", "value": asunto},
                {"name": "Date", "value": "Fri, 04 Dec 2026 09:30:00 -0500"}]}}


def test_correos_recientes_lista_remitente_y_asunto():
    servicio, api = _servicio_gmail([
        _mensaje("a1", "Ana Ruiz <ana@example.com>", "Reunion  del\nlunes"),
        _mensaje("b2", "soporte@example.com", "", no_leido=False)])
    with patch.object(gmail, "_servicio", return_value=servicio):
        plan = gmail.correos_recientes(limite=99)
    assert plan.status == ActionStatus.EXECUTED and plan.risk == RiskLevel.READ
    assert "Ana Ruiz: Reunion del lunes (sin leer)" in plan.result
    assert "soporte@example.com: (sin asunto)" in plan.result
    assert api.list.call_args.kwargs == {"userId": "me", "labelIds": ["INBOX"],
                                         "maxResults": gmail.LIMITE_MAXIMO}
    assert api.get.call_args.kwargs["format"] == "metadata"   # nunca el cuerpo


def test_correos_solo_no_leidos_filtra_por_etiqueta():
    servicio, api = _servicio_gmail([])
    with patch.object(gmail, "_servicio", return_value=servicio):
        plan = gmail.correos_recientes(solo_no_leidos=True)
    assert api.list.call_args.kwargs["labelIds"] == ["INBOX", "UNREAD"]
    assert plan.result == "No tiene correos sin leer, senor."


def test_asunto_larguisimo_se_recorta():
    servicio, _ = _servicio_gmail([_mensaje("a", "x@example.com", "A" * 500)])
    with patch.object(gmail, "_servicio", return_value=servicio):
        correo = gmail.leer_correos()[0]
    assert len(correo["asunto"]) == 120


def test_rechazo_403_de_google_es_error_accionable():
    servicio, api = _servicio_gmail([])
    error = RuntimeError("insufficient scope")
    error.resp = MagicMock(status=403)
    api.list.return_value.execute.side_effect = error
    with patch.object(gmail, "_servicio", return_value=servicio):
        plan = gmail.correos_recientes()
    assert plan.status == ActionStatus.ERROR and ERROR_ACCIONABLE in plan.result


def test_fallo_de_red_no_se_disfraza_de_falta_de_permiso():
    servicio, api = _servicio_gmail([])
    api.list.return_value.execute.side_effect = OSError("sin red")
    with patch.object(gmail, "_servicio", return_value=servicio):
        plan = gmail.correos_recientes()
    assert plan.status == ActionStatus.ERROR
    assert "sin red" in plan.result and ERROR_ACCIONABLE not in plan.result


def test_gmail_es_solo_lectura_y_no_toca_el_token_de_calendar():
    assert gauth.GMAIL_SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]
    assert gauth.GMAIL_TOKEN_FILE != gcalendar.TOKEN_FILE
    assert gauth.MSG_AUTORIZA_GMAIL == ERROR_ACCIONABLE


# ── gauth: flujo local de autorización (simulado, nunca real) ───────────

def test_gauth_sin_cliente_oauth_explica_los_pasos(google_sin_nada):
    pytest.importorskip("google_auth_oauthlib")
    with patch.object(gauth, "autorizar") as flujo:
        ok, mensaje = gauth.autorizar_gmail()
    assert ok is False and "credentials.json" in mensaje
    flujo.assert_not_called()


def test_gauth_guarda_el_token_con_permisos_restringidos(google_sin_nada):
    pytest.importorskip("google_auth_oauthlib")
    (google_sin_nada / "credentials.json").write_text("{}", encoding="utf-8")
    flujo = MagicMock()
    flujo.run_local_server.return_value.to_json.return_value = '{"token": "t"}'
    with patch("google_auth_oauthlib.flow.InstalledAppFlow.from_client_secrets_file",
               return_value=flujo) as desde:
        ok, mensaje = gauth.autorizar_gmail()
    assert ok is True and "solo lectura" in mensaje
    assert desde.call_args.args[1] == gauth.GMAIL_SCOPES
    token = google_sin_nada / "token_gmail.json"
    assert json.loads(token.read_text(encoding="utf-8")) == {"token": "t"}
    if os.name != "nt":
        assert token.stat().st_mode & 0o777 == 0o600


def test_gauth_main_devuelve_codigo_de_error_si_falla(capsys):
    with patch.object(gauth, "autorizar_gmail", return_value=(False, "no se pudo")):
        assert gauth.main() == 1
    assert "no se pudo" in capsys.readouterr().out


# ── (c) preparame_el_dia ────────────────────────────────────────────────

AHORA = datetime(2026, 12, 4, 9, 5)      # viernes


@pytest.fixture
def fuentes(monkeypatch):
    """Dobles de las cuatro fuentes de solo lectura."""
    datos = {
        "eventos": [{"titulo": "Reunion de equipo", "todo_el_dia": False,
                     "inicio": datetime(2026, 12, 4, 11, 0),
                     "fin": datetime(2026, 12, 4, 12, 0)}],
        "clima": "Bogota: 18 grados, parcialmente nublado.",
        "recordatorios": [{"texto": "Llamar al banco",
                           "hora": datetime(2026, 12, 4, 16, 0)}],
        "correos": [{"id": "1", "de": "Ana Ruiz", "asunto": "Presupuesto",
                     "fecha": "2026-12-04 08:10", "no_leido": True},
                    {"id": "2", "de": "Luis", "asunto": "Factura",
                     "fecha": "2026-12-04 08:40", "no_leido": True}],
    }
    monkeypatch.setattr(dia, "eventos_de_hoy", lambda ahora: datos["eventos"])
    monkeypatch.setattr(dia, "clima_actual", lambda: datos["clima"])
    monkeypatch.setattr(dia, "recordatorios_de_hoy", lambda ahora: datos["recordatorios"])
    monkeypatch.setattr(dia, "correos_sin_leer", lambda: datos["correos"])
    monkeypatch.setattr(dia, "_ultima", None)
    monkeypatch.setattr(dia, "_ahora", lambda: AHORA)
    return datos


def test_preparar_dia_resume_las_cuatro_fuentes(fuentes):
    plan = dia.preparar_dia(AHORA)
    assert plan.status == ActionStatus.EXECUTED and plan.risk == RiskLevel.READ
    for trozo in ("viernes 4 de diciembre", "18 grados", "11:00: Reunion de equipo",
                  "16:00: Llamar al banco", "Ana Ruiz: Presupuesto",
                  "Bloques propuestos:", "No he ejecutado nada"):
        assert trozo in plan.result


def test_los_bloques_respetan_eventos_almuerzo_y_no_se_solapan(fuentes):
    tarjeta = dia.construir_tarjeta(AHORA)
    bloques = tarjeta["bloques"]
    assert bloques[0] == {"inicio": "09:15", "fin": "09:45", "tipo": "correo",
                          "titulo": "Revisar correo (2 sin leer)"}
    assert {"inicio": "11:00", "fin": "12:00", "tipo": "evento",
            "titulo": "Reunion de equipo"} in bloques
    assert {"inicio": "13:00", "fin": "14:00", "tipo": "pausa",
            "titulo": "Almuerzo"} in bloques
    assert {"inicio": "16:00", "fin": "16:00", "tipo": "recordatorio",
            "titulo": "Llamar al banco"} in bloques
    con_duracion = [b for b in bloques if b["inicio"] != b["fin"]]
    for anterior, siguiente in zip(con_duracion, con_duracion[1:], strict=False):
        assert anterior["fin"] <= siguiente["inicio"]
    assert con_duracion[-1]["fin"] <= "20:00"
    for b in con_duracion:
        if b["tipo"] == "enfoque":
            ini = datetime.strptime(b["inicio"], "%H:%M")
            fin = datetime.strptime(b["fin"], "%H:%M")
            assert 30 <= (fin - ini).seconds / 60 <= 90


def test_la_tarjeta_es_serializable_y_tiene_la_forma_esperada(fuentes):
    dia.preparar_dia(AHORA)
    tarjeta = dia.ultima_tarjeta()
    assert json.loads(json.dumps(tarjeta)) == tarjeta
    assert tarjeta["tipo"] == "plan_dia" and tarjeta["fecha"] == "2026-12-04"
    assert set(tarjeta["secciones"]) == {"eventos", "clima", "recordatorios", "correos"}
    assert tarjeta["secciones"]["correos"]["items"][0] == {
        "de": "Ana Ruiz", "asunto": "Presupuesto", "fecha": "2026-12-04 08:10"}
    assert tarjeta["resumen"]
    # Es una copia: tocarla no altera la guardada.
    tarjeta["bloques"].clear()
    assert dia.ultima_tarjeta()["bloques"]


def test_una_fuente_caida_no_tumba_el_plan(fuentes, monkeypatch):
    def _sin_gmail():
        raise dia.FuenteNoDisponible(ERROR_ACCIONABLE)

    def _roto(ahora):
        raise ValueError("calendario roto")
    monkeypatch.setattr(dia, "correos_sin_leer", _sin_gmail)
    monkeypatch.setattr(dia, "eventos_de_hoy", _roto)
    plan = dia.preparar_dia(AHORA)
    assert plan.status == ActionStatus.EXECUTED
    assert f"Correo: no disponible. {ERROR_ACCIONABLE}" in plan.result
    assert "Agenda: no disponible. Fallo inesperado: calendario roto" in plan.result
    assert "18 grados" in plan.result and "Llamar al banco" in plan.result
    tarjeta = dia.ultima_tarjeta()
    assert tarjeta["secciones"]["correos"]["ok"] is False
    assert not any(b["tipo"] == "correo" for b in tarjeta["bloques"])


def test_eventos_con_zona_horaria_no_rompen_el_plan(fuentes):
    """Calendar devuelve horas con zona; el reloj puede no llevarla."""
    from datetime import timedelta, timezone
    bogota = timezone(timedelta(hours=-5))
    fuentes["eventos"][0]["inicio"] = datetime(2026, 12, 4, 11, 0, tzinfo=bogota)
    fuentes["eventos"][0]["fin"] = datetime(2026, 12, 4, 12, 0, tzinfo=bogota)
    ahora = datetime(2026, 12, 4, 9, 5, tzinfo=bogota)
    bloques = dia.construir_tarjeta(ahora)["bloques"]
    assert {"inicio": "11:00", "fin": "12:00", "tipo": "evento",
            "titulo": "Reunion de equipo"} in bloques


def test_el_resumen_lleva_solo_la_linea_accionable_del_error(fuentes, monkeypatch):
    def _sin_gmail():
        raise dia.FuenteNoDisponible(ERROR_ACCIONABLE + "\nPaso 1\nPaso 2")

    def _reauth(ahora):
        raise dia.FuenteNoDisponible(gcalendar.REAUTH_MSG)
    monkeypatch.setattr(dia, "correos_sin_leer", _sin_gmail)
    monkeypatch.setattr(dia, "eventos_de_hoy", _reauth)
    tarjeta = dia.construir_tarjeta(AHORA)
    assert f"Correo: no disponible. {ERROR_ACCIONABLE}\n" in tarjeta["resumen"]
    assert "Paso 1" not in tarjeta["resumen"]
    assert "python -m jarvis_local.cli --reauth-calendar" in tarjeta["resumen"]
    assert "Paso 2" in tarjeta["secciones"]["correos"]["error"]   # detalle completo


def test_sin_cliente_de_calendar_la_agenda_dice_como_autorizar(
        fuentes, tmp_path, monkeypatch):
    pytest.importorskip("googleapiclient")
    monkeypatch.undo()
    monkeypatch.setattr(gcalendar, "CREDENTIALS_FILE", tmp_path / "credentials.json")
    with pytest.raises(dia.FuenteNoDisponible) as e:
        dia.eventos_de_hoy(AHORA)
    assert "--reauth-calendar" in str(e.value).splitlines()[0]


def test_de_noche_no_propone_bloques(fuentes):
    tarjeta = dia.construir_tarjeta(datetime(2026, 12, 4, 21, 30))
    assert tarjeta["bloques"] == [] and tarjeta["acciones_propuestas"] == []
    assert "ya termino" in tarjeta["resumen"]


def test_preparar_dia_solo_propone_nunca_ejecuta(fuentes):
    with patch("jarvis_local.tools.reminders.set_reminder") as crear, \
         patch("jarvis_local.tools.email_sender.plan_email") as correo:
        tarjeta = dia.construir_tarjeta(AHORA)
    crear.assert_not_called()
    correo.assert_not_called()
    acciones = tarjeta["acciones_propuestas"]
    assert 1 <= len(acciones) <= 3
    for accion in acciones:
        assert accion["herramienta"] == "crear_recordatorio"
        assert get_tool(accion["herramienta"]) is not None
        assert accion["requiere_confirmacion"] is dia.requiere_confirmacion(
            "crear_recordatorio")


def test_lo_irreversible_y_lo_desconocido_requieren_confirmacion():
    for herramienta in ("enviar_correo", "borrar_archivo", "herramienta_fantasma"):
        assert dia.requiere_confirmacion(herramienta) is True
    assert dia.requiere_confirmacion("clima") is False


def test_la_tarjeta_no_va_a_los_parametros_auditados(fuentes):
    assert dia.preparar_dia(AHORA).params == {}


# ── registro, parser y agente ───────────────────────────────────────────

def test_las_dos_herramientas_estan_en_el_catalogo_como_lectura():
    for nombre in ("correos_recientes", "preparame_el_dia"):
        contrato = catalog.by_name(nombre)
        assert contrato is not None and get_tool(nombre) is not None
        assert contrato.risk == RiskLevel.READ
        assert contrato.needs_confirmation is False


@pytest.mark.parametrize("frase, intent, argumentos", [
    ("preparame el dia", "prepare_day", {}),
    ("prepárame el día", "prepare_day", {}),
    ("organiza mi dia", "prepare_day", {}),
    ("tengo correos nuevos?", "recent_emails", {"solo_no_leidos": True}),
    ("revisa mi correo", "recent_emails", {"solo_no_leidos": False}),
    ("leeme los correos sin leer", "recent_emails", {"solo_no_leidos": True}),
])
def test_el_parser_reconoce_las_frases_nuevas(frase, intent, argumentos):
    r = parse_intent(frase)
    assert (r.kind, r.tool, r.arguments) == ("tool_read", intent, argumentos)


@pytest.mark.parametrize("frase, intent", [
    ("envia un correo a juan@x.com diciendo hola", "send_email"),
    ("abre gmail", "open_website"),
    ("resumen del dia", "daily_briefing"),
])
def test_el_parser_no_roba_frases_de_otras_herramientas(frase, intent):
    assert parse_intent(frase).tool == intent


@pytest.mark.parametrize("frase", [
    "cual es mi correo",
    "mi correo es x@y.com",
    "recuerda que mi correo es x@y.com",
    "recuerdame revisar mi correo a las 5",
    "anota que tengo correos pendientes",
    "olvida mi correo",
    "busca en google como recuperar mi correo",
])
def test_hablar_del_correo_no_es_leer_la_bandeja(frase):
    assert parse_intent(frase).tool != "recent_emails"


def _llamada(nombre, args):
    return {"role": "assistant", "content": "",
            "tool_calls": [{"function": {"name": nombre, "arguments": args}}]}


def test_el_agente_arma_el_resumen_y_pide_confirmacion_antes_de_actuar(
        fuentes, tmp_path, monkeypatch):
    """Claude (doble) prepara el día y después intenta enviar un correo: el
    resumen sale armado, el correo queda PENDIENTE de /confirmar y no se envía."""
    monkeypatch.setattr(decision_log, "LOG_PATH", tmp_path / "decisions.jsonl")
    monkeypatch.setattr(loop, "select_tools", lambda *a, **k: [
        get_tool("preparame_el_dia").schema(), get_tool("enviar_correo").schema()])
    monkeypatch.setattr(loop, "_encadenar_con_claude", lambda: True)
    monkeypatch.setattr(loop, "confidence", lambda mensaje: 0.9)   # sin embeddings
    client = MagicMock()
    client.ultimo_proveedor = "claude"
    client.chat_with_tools.side_effect = [
        _llamada("preparame_el_dia", {}),
        _llamada("enviar_correo", {"to": "ana@example.com", "subject": "Presupuesto",
                                   "body": "Lo reviso hoy a las 9:15."}),
        {"role": "assistant", "content": "no deberia llegar aqui"}]
    secretos = {"email": {"address": "yo@example.com",
                          "app_password": "abcd efgh ijkl mnop"}}
    with patch("jarvis_local.tools.email_sender.get_secrets", return_value=secretos), \
         patch("smtplib.SMTP_SSL") as smtp_ssl, patch("smtplib.SMTP") as smtp:
        r = loop.run_agent(
            client, "preparame el dia y segun eso respondele a Ana que lo reviso hoy")
    assert r.tools_used == ["preparame_el_dia", "enviar_correo"]
    assert r.pending_confirmation is True
    assert "confirmar" in r.text.lower()
    smtp_ssl.assert_not_called()
    smtp.assert_not_called()
    # El resumen se armó con los dobles y el modelo lo vio antes de actuar.
    segunda = json.dumps(client.chat_with_tools.call_args_list[1].args[0],
                         ensure_ascii=False, default=str)
    assert "Reunion de equipo" in segunda and "Bloques propuestos" in segunda
    assert dia.ultima_tarjeta()["secciones"]["clima"]["texto"].startswith("Bogota")
