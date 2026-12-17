r"""Try every Gemini 'flash' model on your key and report which ones really answer. No key or text is printed.

Run from the project root with the venv active:   python scripts\find_gemini_model.py
Each model gets one tiny call with a 15 second limit. Models that say OK can be used as LLM_MODEL_NAME in backend\.env.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import get_settings  # noqa: E402

SKIP_WORDS = ("image", "tts", "audio", "live", "embedding", "robotics", "computer", "thinking-exp")


def main() -> int:
    settings = get_settings()
    if settings.gemini_api_key is None:
        print("FAIL: GEMINI_API_KEY is missing in backend\\.env")
        return 1
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.gemini_api_key.get_secret_value(),
                          http_options=types.HttpOptions(timeout=15_000))  # milliseconds
    names = []
    try:
        for m in client.models.list():
            n = (m.name or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None)
            can_generate = actions is None or "generateContent" in actions
            if "gemini" in n and "flash" in n and can_generate and not any(w in n for w in SKIP_WORDS):
                names.append(n)
    except Exception as exc:
        print(f"FAIL: could not list models ({type(exc).__name__}). Check the key and your network.")
        return 1
    names.sort()
    print(f"Trying {len(names)} models (15 s each at most):\n")
    working = []
    for n in names:
        start = time.time()
        try:
            reply = client.models.generate_content(model=n, contents="Reply with the single word OK.").text or ""
            ok = bool(reply.strip())
            print(f"  {'OK  ' if ok else 'EMPTY'}  {n}  ({time.time() - start:.1f}s)")
            if ok:
                working.append((time.time() - start, n))
        except Exception as exc:  # class name and HTTP status only
            code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
            print(f"  FAIL  {n}  ({time.time() - start:.1f}s)  {type(exc).__name__} status={code}")
    print()
    if working:
        best = sorted(working)[0][1]
        print(f"Fastest working model: {best}")
        print(f"Put this line in backend\\.env:   LLM_MODEL_NAME={best}")
    else:
        print("No flash model answered. Google may be overloaded right now: wait 10 minutes and run this again.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
