from aninexus_backend import config


def test_assistant_key_requires_explicit_configuration(monkeypatch, tmp_path) -> None:
    backend_root = tmp_path / "backend"
    legacy_key = tmp_path / "apikey" / "ai_assistant.txt"
    legacy_key.parent.mkdir()
    legacy_key.write_text("old-local-key", encoding="utf-8")
    monkeypatch.setattr(config, "BACKEND_ROOT", backend_root)
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.delenv("AI_ASSISTANT_API_KEY", raising=False)
    monkeypatch.delenv("AI_ASSISTANT_API_KEY_FILE", raising=False)

    assert config.Settings.from_environment().assistant_api_key is None

    monkeypatch.setenv("AI_ASSISTANT_API_KEY_FILE", str(legacy_key))
    assert config.Settings.from_environment().assistant_api_key == "old-local-key"
