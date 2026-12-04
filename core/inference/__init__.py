# core/inference/__init__.py
# Inference providers for MARK. Gemini is the only cloud provider; provider
# selection lives in core.llm and credential/budget policy in core.providers.

from __future__ import annotations

from .base import InferenceProvider, ProviderRegistry, get_provider_registry, set_provider_registry
from .gemini import GeminiProvider
