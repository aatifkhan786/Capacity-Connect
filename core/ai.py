"""Shared Gemini AI helper using the official google-genai SDK."""
import os

from django.conf import settings
from google import genai
from google.genai import types
from google.genai.errors import APIError

FALLBACK_MODELS = (
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemma-4-26b-a4b-it",
)


def _candidate_models():
    configured = (os.environ.get("GEMINI_MODEL") or getattr(settings, "GEMINI_MODEL", "") or "gemini-3.1-flash-lite").strip()
    models = []
    for m in (configured, *FALLBACK_MODELS):
        if m and m not in models:
            models.append(m)
    return models


def generate_gemini_reply(contents, system_instruction="", temperature=0.2, max_output_tokens=2048):
    """Call Gemini via google-genai with model fallbacks and graceful error handling.

    Returns ``(reply_text, error_message)``.
    """
    api_key = (os.environ.get("GEMINI_API_KEY") or getattr(settings, "GEMINI_API_KEY", "") or "").strip()
    if not api_key:
        return None, "Gemini API key is not configured in environment variables."

    if isinstance(contents, str):
        sdk_contents = [types.Content(role="user", parts=[types.Part.from_text(text=contents)])]
    else:
        sdk_contents = []
        for turn in contents:
            role = turn.get("role", "user")
            parts = turn.get("parts")
            if parts:
                text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict))
            else:
                text = str(turn.get("text", ""))
            if text.strip():
                sdk_contents.append(types.Content(role=role, parts=[types.Part.from_text(text=text)]))

    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=system_instruction or None,
        temperature=temperature,
        max_output_tokens=max_output_tokens,
    )

    last_error = "Could not reach Gemini AI right now. Please try again."
    for model in _candidate_models():
        try:
            response = client.models.generate_content(model=model, contents=sdk_contents, config=config)
            text = (getattr(response, "text", None) or "").strip()
            if text:
                return text, None
            last_error = "AI could not generate a response. Please rephrase and try again."
        except APIError as exc:
            code = getattr(exc, "code", None)
            if code in (400, 401, 403):
                return None, f"Gemini API authentication/config error ({code}). Please check GEMINI_API_KEY."
            last_error = f"Gemini AI temporarily busy ({code or 'API error'}). Please try again."
        except Exception:
            last_error = "Could not reach Gemini AI right now. Please try again."

    return None, last_error
