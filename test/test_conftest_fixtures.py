"""Los fixtures compartidos funcionan sin servicios externos."""
import requests


def test_jarvis_mock_no_necesita_red(monkeypatch, request):
    def sin_red(*a, **k):
        raise requests.ConnectionError("sin red")
    monkeypatch.setattr(requests.sessions.Session, "request", sin_red)
    j, mc = request.getfixturevalue("jarvis_mock")
    assert j.client is mc
