r"""Find out WHY the Gemini call fails, in three small steps. Prints no key, no brief, no document text.

Run from the project root with the venv active:   python scripts\ping_gemini.py
  Step 1  list models      -> proves the key works and Google can be reached
  Step 2  tiny plain call  -> proves the model name works (older generate_content style)
  Step 3  tiny call in the style the app uses (interactions.create)
Each step has a 25 second limit and prints how long it took and the error class.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.ai.llm import DEFAULT_MODELS  # noqa: E402
from app.config import get_settings  # noqa: E402


def attempt(label, fn):
    start = time.time()
    try:
        result = fn()
        print(f"  OK    {label}  ({time.time() - start:.1f}s)  {result}")
        return True
    except Exception as exc:  # we only print the class and the HTTP status, never the message (it may echo input)
        code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
        print(f"  FAIL  {label}  ({time.time() - start:.1f}s)  {type(exc).__name__}  status={code}")
        return False


def main() -> int:
    settings = get_settings()
    if settings.gemini_api_key is None:
        print("FAIL: GEMINI_API_KEY is missing in backend\\.env")
        return 1
    from google import genai
    from google.genai import types

    model = settings.llm_model_name or DEFAULT_MODELS["gemini"]
    client = genai.Client(
        api_key=settings.gemini_api_key.get_secret_value(),
        http_options=types.HttpOptions(timeout=25_000),  # this setting is in MILLISECONDS
    )
    print(f"Model from settings: {model}")

    names: list[str] = []

    def list_models():
        for m in client.models.list():
            n = (m.name or "").replace("models/", "")
            if "gemini" in n and "flash" in n:
                names.append(n)
        return f"{len(names)} flash models, e.g. {sorted(names)[:8]}"

    ok1 = attempt("1 list models", list_models)
    ok2 = attempt(f"2 plain call ({model})",
                  lambda: len(client.models.generate_content(model=model, contents="Say OK.").text or "") and "got a reply")

    def interactions_call():
        r = client.interactions.create(model=model, input="Say OK.", timeout=25)
        return "got a reply" if r.output_text else "empty reply"

    ok3 = attempt(f"3 app-style call ({model})", interactions_call)
    print()
    if not ok1:
        print("Step 1 failed: the problem is the key or the network (firewall, VPN, proxy, college Wi-Fi), not the model name.")
    elif not ok2 and not ok3:
        print("Key and network work, but the model call fails: try a model name from the list above in backend\\.env as LLM_MODEL_NAME=...")
    elif ok2 and not ok3:
        print("The plain call works but the app-style call does not: tell Claude, it will switch the app to generate_content.")
    else:
        print("All three work. Run python scripts\\check_llm.py again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
