import logging

from src import log_setup


def test_unwritable_log_dir_falls_back_to_stream(monkeypatch):
    monkeypatch.setattr(log_setup, "_HANDLER", None)
    monkeypatch.setenv("BROADCASTER_LOG_PATH", "/proc/definitely/not/writable/broadcaster.log")
    h = log_setup.file_handler()
    assert isinstance(h, logging.StreamHandler)
    monkeypatch.setattr(log_setup, "_HANDLER", None)


def test_vercel_uses_tmp(monkeypatch):
    monkeypatch.setattr(log_setup, "_HANDLER", None)
    monkeypatch.delenv("BROADCASTER_LOG_PATH", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    h = log_setup.file_handler()
    assert getattr(h, "baseFilename", "").startswith("/tmp/") or "/private/tmp/" in getattr(h, "baseFilename", "")
    h.close()
    monkeypatch.setattr(log_setup, "_HANDLER", None)
