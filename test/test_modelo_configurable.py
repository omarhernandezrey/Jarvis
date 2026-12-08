"""Modelo de Claude del agente / chat configurable sin editar `config.yaml`.

`JARVIS_AGENT_MODEL` -> claude.agent_model y `JARVIS_CHAT_MODEL` -> claude.model.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import jarvis_local.config as cfg_module


def test_env_override_agent_model(monkeypatch):
    monkeypatch.setenv("JARVIS_AGENT_MODEL", "claude-haiku-5-5")
    monkeypatch.delenv("JARVIS_CHAT_MODEL", raising=False)
    base = cfg_module.reload_config()["claude"]["model"]
    cfg = cfg_module.reload_config()
    assert cfg["claude"]["agent_model"] == "claude-haiku-5-5"
    assert cfg["claude"]["model"] == base  # el de chat no se toca


def test_env_override_chat_model(monkeypatch):
    monkeypatch.setenv("JARVIS_CHAT_MODEL", "modelo-b")
    cfg = cfg_module.reload_config()
    assert cfg["claude"]["model"] == "modelo-b"


def test_env_override_ambos(monkeypatch):
    monkeypatch.setenv("JARVIS_AGENT_MODEL", "modelo-a")
    monkeypatch.setenv("JARVIS_CHAT_MODEL", "modelo-b")
    cfg = cfg_module.reload_config()
    assert cfg["claude"]["agent_model"] == "modelo-a"
    assert cfg["claude"]["model"] == "modelo-b"


def test_sin_env_usa_config_yaml(monkeypatch):
    monkeypatch.delenv("JARVIS_AGENT_MODEL", raising=False)
    monkeypatch.delenv("JARVIS_CHAT_MODEL", raising=False)
    cfg = cfg_module.reload_config()
    assert cfg["claude"]["agent_model"].startswith("claude-")
    assert "ollama" not in cfg


def test_env_vacia_se_ignora(monkeypatch):
    monkeypatch.delenv("JARVIS_AGENT_MODEL", raising=False)
    esperado = cfg_module.reload_config()["claude"]["agent_model"]
    monkeypatch.setenv("JARVIS_AGENT_MODEL", "   ")
    assert cfg_module.reload_config()["claude"]["agent_model"] == esperado


def teardown_function(_):
    cfg_module.reload_config()
