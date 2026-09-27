"""AI service for calling DeepSeek / GLM models via HTTPX.

Encapsulates all third-party API logic so views/handlers stay thin.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

import httpx


@dataclass(frozen=True)
class AIMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class AIResponse:
    content: str
    model: str
    usage: dict | None = None


class AIServiceError(Exception):
    """Raised when the AI API returns an error or times out."""


class AIService:
    """Stateless service for calling the configured AI provider."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_base: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.api_key = api_key or os.getenv("AI_API_KEY", "")
        self.api_base = (
            api_base or os.getenv("AI_API_BASE", "https://api.deepseek.com") or ""
        ).rstrip("/")
        self.model = model or os.getenv("AI_MODEL", "deepseek-chat") or "deepseek-chat"
        self.timeout_seconds = timeout_seconds or float(os.getenv("AI_TIMEOUT_SECONDS", "60"))

        if not self.api_key:
            raise AIServiceError("AI_API_KEY is not set")

        # HTTP client is created per-call to avoid connection pooling issues in serverless
        # environments. For long-running processes, consider a shared client.

    def _build_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _build_payload(self, messages: list[AIMessage], **kwargs) -> dict:
        return {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": False,
            **kwargs,
        }

    def chat(self, messages: list[AIMessage], **kwargs) -> AIResponse:
        """Send a chat completion request and return the assistant's reply."""
        url = f"{self.api_base}/chat/completions"
        payload = self._build_payload(messages, **kwargs)

        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.post(url, headers=self._build_headers(), json=payload)
                resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise AIServiceError(
                f"AI API error {exc.response.status_code}: {exc.response.text}"
            ) from exc
        except httpx.RequestError as exc:
            raise AIServiceError(f"AI API request failed: {exc}") from exc

        data = resp.json()
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
            usage = data.get("usage")
        except (KeyError, IndexError) as exc:
            raise AIServiceError(f"Unexpected AI API response format: {data}") from exc

        return AIResponse(content=content, model=self.model, usage=usage)


# Convenience function for simple one-off calls
def ask_ai(question: str, system_prompt: str | None = None) -> str:
    """High-level helper: ask the AI a single question.

    Args:
        question: The user's question.
        system_prompt: Optional system prompt to set context.

    Returns:
        The AI's answer as a string.

    Raises:
        AIServiceError: If the API call fails.
    """
    messages: list[AIMessage] = []
    if system_prompt:
        messages.append(AIMessage(role="system", content=system_prompt))
    messages.append(AIMessage(role="user", content=question))

    service = AIService()
    response = service.chat(messages)
    return response.content
