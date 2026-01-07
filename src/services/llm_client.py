"""
LLM Client - Centralized model initialization.

For this project we hard-require the OpenRouter model:
    meta-llama/llama-3.2-3b-instruct:free

No Gemini fallback is used here, to avoid accidental provider switches.
"""

import os
from dotenv import load_dotenv

load_dotenv()


def get_llm(
    model_name: str = "meta-llama/llama-3.2-3b-instruct:free",
    temperature: float = 0.1,
    max_tokens: int = 2000,
    api_key: str = None,
):
    """
    Get configured LLM instance (OpenRouter only).

    Args:
        model_name: Model identifier (default: meta-llama/llama-3.2-3b-instruct:free)
        temperature: Sampling temperature (0-1)
        max_tokens: Maximum tokens in response

    Returns:
        Configured LLM instance

    Raises:
        ValueError: if OPENROUTER_API_KEY is not set.
    """
    openrouter_key = api_key or os.getenv("GOOGLE_API_KEY")
    if not openrouter_key:
        raise ValueError(
            "OPENROUTER_API_KEY is not set.\n"
            "Set it in your .env, for example:\n"
            "  OPENROUTER_API_KEY=sk-or-v1-...\n"
        )

    from langchain_openai import ChatOpenAI

    print(f"🔧 Initializing OpenRouter LLM: {model_name}")
    return ChatOpenAI(
        model=model_name,
        openai_api_key=openrouter_key,
        openai_api_base="https://openrouter.ai/api/v1",
        temperature=temperature,
        max_tokens=max_tokens,
    )


def get_model_config(api_key: str = None):
    """
    Get current model configuration info.
    """
    openrouter_key = api_key or os.getenv("OPENROUTER_API_KEY")
    if openrouter_key:
        return {
            "provider": "OpenRouter",
            "model": "meta-llama/llama-3.2-3b-instruct:free",
            "api_key_set": True,
            "cost": "FREE",
        }

    return {
        "provider": None,
        "model": None,
        "api_key_set": False,
        "cost": None,
    }


if __name__ == "__main__":
    cfg = get_model_config()
    print("=" * 60)
    print("🤖 LLM Configuration")
    print(f"Provider : {cfg['provider']}")
    print(f"Model    : {cfg['model']}")
    print(f"API Key  : {'SET' if cfg['api_key_set'] else 'NOT SET'}")
    print(f"Cost info: {cfg['cost']}")
    print("=" * 60)