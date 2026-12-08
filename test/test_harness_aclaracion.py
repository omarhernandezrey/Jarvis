"""El detector de aclaraciones de la batería tolera tildes."""
from jarvis_local.eval.harness import _pide_aclaracion


def test_detecta_aclaracion_con_tildes():
    assert _pide_aclaracion("¿Qué desea que haga exactamente, señor? Necesito que me "
                            "precise la acción o el objeto.")
    assert _pide_aclaracion("¿A qué se refiere, señor?")


def test_respuesta_normal_no_es_aclaracion():
    assert not _pide_aclaracion("Abriendo Chrome, señor. Listo, ya está abierto "
                                "y en primer plano para que trabaje con él ahora.")
