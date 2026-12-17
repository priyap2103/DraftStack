"""The Gemini wrapper, tested with a stub client. No network and no real key are used."""
import pytest

from app.ai.llm import GeminiProvider, LLMError
from app.config import Settings


class StubInteraction:
    def __init__(self, text):
        self.output_text = text


class StubClient:
    def __init__(self, text="hello", error=None):
        self.calls, self._text, self._error = [], text, error
        self.interactions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        return StubInteraction(self._text)


def test_the_call_asks_google_not_to_store_it_and_passes_system_and_prompt_separately():
    stub = StubClient("{}")
    out = GeminiProvider(api_key="k", model_name="m-1", client=stub).generate("RULES", "BRIEF AND DOCS")
    call = stub.calls[0]
    assert out == "{}" and call["model"] == "m-1" and call["system_instruction"] == "RULES"
    assert call["input"] == "BRIEF AND DOCS" and call["store"] is False
    assert call["generation_config"]["temperature"] == 0.2 and call["timeout"] == 60.0


def test_a_missing_key_gives_a_clear_error_without_importing_google():
    with pytest.raises(LLMError, match="GEMINI_API_KEY is not set"):
        GeminiProvider(api_key="", model_name="m").generate("s", "p")


def test_sdk_errors_become_safe_errors_that_never_echo_the_prompt():
    class Boom(Exception):
        code = 429

    stub = StubClient(error=Boom("echo: SECRET-BRIEF-TEXT and key AIza123"))
    with pytest.raises(LLMError) as exc:
        GeminiProvider(api_key="k", model_name="m-9", client=stub).generate("s", "SECRET-BRIEF-TEXT")
    msg = str(exc.value)
    assert "Boom" in msg and "429" in msg and "m-9" in msg
    assert "SECRET" not in msg and "AIza" not in msg and exc.value.__cause__ is None


@pytest.mark.parametrize("empty", ["", "   ", None])
def test_an_empty_answer_is_an_error(empty):
    with pytest.raises(LLMError, match="empty"):
        GeminiProvider(api_key="k", client=StubClient(empty)).generate("s", "p")


def test_the_api_key_is_a_secret_in_settings(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-very-secret")
    s = Settings(_env_file=None)
    assert "AIza-very-secret" not in repr(s) and "AIza-very-secret" not in str(s)
    assert s.gemini_api_key.get_secret_value() == "AIza-very-secret"


def test_the_provider_reads_the_key_from_settings(monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-from-env")
    get_settings.cache_clear()
    try:
        assert GeminiProvider(client=StubClient())._api_key == "AIza-from-env"
    finally:
        get_settings.cache_clear()


def test_the_default_model_name_is_a_setting_not_hard_coded(monkeypatch):
    monkeypatch.setenv("LLM_MODEL_NAME", "some-new-model")
    assert Settings(_env_file=None).llm_model_name == "some-new-model"


# ---- Anthropic (Claude), tested with a stub client: no network, no real key -----------------------------------
from app.ai.llm import AnthropicProvider, active_key_name, make_provider  # noqa: E402


class Block:
    def __init__(self, type_, text=""):
        self.type, self.text = type_, text


class StubMessage:
    def __init__(self, blocks, stop_reason="end_turn"):
        self.content, self.stop_reason = blocks, stop_reason


class StubClaude:
    def __init__(self, blocks=None, error=None, stop_reason="end_turn"):
        self.calls, self._blocks, self._error, self._stop = [], blocks, error, stop_reason
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        return StubMessage(self._blocks, self._stop)


def test_claude_gets_the_system_text_and_prompt_separately_and_no_temperature():
    stub = StubClaude([Block("text", "{}")])
    out = AnthropicProvider(api_key="k", model_name="claude-x", client=stub).generate("RULES", "BRIEF AND DOCS")
    call = stub.calls[0]
    assert out == "{}" and call["model"] == "claude-x" and call["system"] == "RULES"
    assert call["messages"] == [{"role": "user", "content": "BRIEF AND DOCS"}]
    assert call["max_tokens"] == 8000 and call["timeout"] == 60.0
    assert "temperature" not in call  # current Claude models answer a temperature setting with a 400 error


def test_only_text_blocks_are_used_and_thinking_blocks_are_ignored():
    stub = StubClaude([Block("thinking", "private reasoning"), Block("text", "{\"a\": "), Block("text", "1}")])
    assert AnthropicProvider(api_key="k", client=stub).generate("s", "p") == '{"a": 1}'


def test_claude_sdk_errors_become_safe_errors_that_never_echo_the_prompt():
    class Boom(Exception):
        status_code = 401

    stub = StubClaude(error=Boom("echo: SECRET-BRIEF-TEXT and key sk-ant-123"))
    with pytest.raises(LLMError) as exc:
        AnthropicProvider(api_key="k", model_name="m-9", client=stub).generate("s", "SECRET-BRIEF-TEXT")
    msg = str(exc.value)
    assert "Boom" in msg and "401" in msg and "m-9" in msg
    assert "SECRET" not in msg and "sk-ant" not in msg and exc.value.__cause__ is None


def test_an_answer_cut_off_by_the_token_limit_is_reported_clearly():
    stub = StubClaude([Block("text", '{"summary": "half')], stop_reason="max_tokens")
    with pytest.raises(LLMError, match="ran out of output tokens"):
        AnthropicProvider(api_key="k", client=stub).generate("s", "p")


@pytest.mark.parametrize("blocks", [[], [Block("thinking", "x")], [Block("text", "   ")]])
def test_claude_empty_answer_is_an_error(blocks):
    with pytest.raises(LLMError, match="empty"):
        AnthropicProvider(api_key="k", client=StubClaude(blocks)).generate("s", "p")


def test_a_missing_claude_key_gives_a_clear_error():
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY is not set"):
        AnthropicProvider(api_key="", model_name="m").generate("s", "p")


def test_the_claude_key_is_a_secret_and_the_provider_reads_it_from_settings(monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-very-secret")
    s = Settings(_env_file=None)
    assert "sk-ant-very-secret" not in repr(s) and "sk-ant-very-secret" not in str(s)
    get_settings.cache_clear()
    try:
        assert AnthropicProvider(client=StubClaude([]))._api_key == "sk-ant-very-secret"
    finally:
        get_settings.cache_clear()


def test_claude_is_the_default_provider_with_its_own_default_model(monkeypatch):
    for name in ("LLM_PROVIDER", "LLM_MODEL_NAME"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert s.llm_provider == "anthropic" and s.llm_model_name is None
    # The providers read the cached global settings, which on a real machine include backend\.env. Use clean ones here.
    monkeypatch.setattr("app.ai.llm.get_settings", lambda: s)
    assert AnthropicProvider(api_key="k", client=StubClaude([])).model_name == "claude-haiku-5-5"
    assert GeminiProvider(api_key="k", client=StubClient()).model_name == "gemini-3.5-flash-lite"


def test_the_provider_setting_chooses_the_class_and_the_key_to_check(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    g = Settings(_env_file=None)
    assert isinstance(make_provider(g), GeminiProvider) and active_key_name(g) == ("GEMINI_API_KEY", False)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    a = Settings(_env_file=None)
    assert isinstance(make_provider(a), AnthropicProvider) and active_key_name(a) == ("ANTHROPIC_API_KEY", True)


def test_an_unknown_provider_name_is_rejected(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "made-up")
    with pytest.raises(Exception):
        Settings(_env_file=None)
