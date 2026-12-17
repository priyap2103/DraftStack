"""Talking to a large language model (LLM).

LLMProvider is a tiny interface: give it instructions and a prompt, get text back. There are two
real implementations: Anthropic Claude (the default) and Google Gemini. Everything else in the app (prompt building, validation, guardrails)
works with the interface, so tests use a fake and a different vendor can be added later without touching them.

Security rules kept here:
  * The API key is read from settings (a SecretStr) and used only in this file. It is never logged or printed.
  * Error messages never contain the prompt, the answer, or the server's reply text.
  * store=False asks Google not to keep the interaction for later retrieval (Gemini).
  * Claude: no temperature is sent, because current Claude models reject it with a 400 error.
"""
from typing import Protocol

from app.config import Settings, get_settings

DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "gemini": "gemini-3.5-flash-lite"}


class LLMError(Exception):
    """The model call failed. The message is safe to show (it never contains prompt or document text)."""


class LLMProvider(Protocol):
    model_name: str

    def generate(self, system: str, prompt: str) -> str: ...


class GeminiProvider:
    def __init__(self, api_key: str | None = None, model_name: str | None = None, client=None):
        settings = get_settings()
        if api_key is None and settings.gemini_api_key is not None:
            api_key = settings.gemini_api_key.get_secret_value()
        self._api_key = api_key
        self.model_name = model_name or settings.llm_model_name or DEFAULT_MODELS["gemini"]
        self._client = client  # `client` lets tests pass in a stub instead of calling Google

    def _get_client(self):
        if self._client is None:
            if not self._api_key:
                raise LLMError("GEMINI_API_KEY is not set. Add it to backend\\.env (never paste it into chat or commit it).")
            try:
                from google import genai
            except ImportError as exc:
                raise LLMError("google-genai is not installed. Run: pip install -r requirements.txt") from exc
            self._client = genai.Client(api_key=self._api_key)
        return self._client

    def generate(self, system: str, prompt: str) -> str:
        settings = get_settings()
        client = self._get_client()
        try:
            interaction = client.interactions.create(
                model=self.model_name,
                input=prompt,
                system_instruction=system,
                store=False,
                generation_config={"temperature": settings.llm_temperature,
                                   "max_output_tokens": settings.llm_max_output_tokens},
                timeout=settings.llm_timeout_seconds,
            )
            text = interaction.output_text
        except LLMError:
            raise
        except Exception as exc:  # the SDK raises many kinds of errors; show only the type and status code
            code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
            hint = f", status {code}" if code else ""
            raise LLMError(f"The Gemini call failed ({type(exc).__name__}{hint}). "
                           f"Check the key, the model name '{self.model_name}' (LLM_MODEL_NAME) and your network.") from None
        if not text or not text.strip():
            raise LLMError("The model returned an empty answer.")
        return text


class AnthropicProvider:
    """Claude through the Messages API: system instructions and the user prompt go in separately."""

    def __init__(self, api_key: str | None = None, model_name: str | None = None, client=None):
        settings = get_settings()
        if api_key is None and settings.anthropic_api_key is not None:
            api_key = settings.anthropic_api_key.get_secret_value()
        self._api_key = api_key
        self.model_name = model_name or settings.llm_model_name or DEFAULT_MODELS["anthropic"]
        self._client = client  # tests pass a stub here, so no network and no real key are needed

    def _get_client(self):
        if self._client is None:
            if not self._api_key:
                raise LLMError("ANTHROPIC_API_KEY is not set. Add it to backend\\.env (never paste it into chat or commit it).")
            try:
                import anthropic
            except ImportError as exc:
                raise LLMError("anthropic is not installed. Run: pip install -r backend\\requirements.txt") from exc
            self._client = anthropic.Anthropic(api_key=self._api_key, max_retries=1)
        return self._client

    def generate(self, system: str, prompt: str) -> str:
        settings = get_settings()
        client = self._get_client()
        try:
            message = client.messages.create(
                model=self.model_name,
                max_tokens=settings.llm_max_output_tokens,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                timeout=settings.llm_timeout_seconds,
            )
            text = "".join(b.text for b in message.content if getattr(b, "type", None) == "text")
            stopped_early = getattr(message, "stop_reason", None) == "max_tokens"
        except Exception as exc:  # show only the error type and HTTP status, never the message (it could echo the prompt)
            code = getattr(exc, "status_code", None)
            hint = f", status {code}" if code else ""
            raise LLMError(f"The Claude call failed ({type(exc).__name__}{hint}). "
                           f"Check the key, the model name '{self.model_name}' (LLM_MODEL_NAME) and your network.") from None
        if stopped_early:
            raise LLMError("The model ran out of output tokens before finishing. Raise LLM_MAX_OUTPUT_TOKENS in backend\\.env.")
        if not text.strip():
            raise LLMError("The model returned an empty answer.")
        return text


def active_key_name(settings: Settings | None = None) -> tuple[str, bool]:
    """(name of the key setting for the chosen provider, whether it is set). Never returns the key itself."""
    settings = settings or get_settings()
    if settings.llm_provider == "gemini":
        return "GEMINI_API_KEY", settings.gemini_api_key is not None
    return "ANTHROPIC_API_KEY", settings.anthropic_api_key is not None


def make_provider(settings: Settings | None = None) -> LLMProvider:
    """Build the provider chosen by LLM_PROVIDER in backend\\.env (default: anthropic)."""
    settings = settings or get_settings()
    return GeminiProvider() if settings.llm_provider == "gemini" else AnthropicProvider()
