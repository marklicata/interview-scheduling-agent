from scheduling_agent.core.llm import foundry_endpoint


def test_endpoint_from_resource(monkeypatch):
    monkeypatch.delenv("AZURE_FOUNDRY_ENDPOINT", raising=False)
    monkeypatch.setenv("AZURE_FOUNDRY_RESOURCE", "example-foundry")
    assert foundry_endpoint() == "https://example-foundry.cognitiveservices.azure.com"


def test_explicit_endpoint_wins(monkeypatch):
    monkeypatch.setenv("AZURE_FOUNDRY_RESOURCE", "example-foundry")
    monkeypatch.setenv("AZURE_FOUNDRY_ENDPOINT", "https://custom.example/")
    assert foundry_endpoint() == "https://custom.example/"


def test_none_when_unconfigured(monkeypatch):
    monkeypatch.delenv("AZURE_FOUNDRY_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_FOUNDRY_RESOURCE", raising=False)
    assert foundry_endpoint() is None
