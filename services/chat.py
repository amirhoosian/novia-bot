"""Chat history service for the student AI bot.

Provides high-level operations on ChatMessage without exposing ORM details
to command handlers or views.
"""

from __future__ import annotations

from typing import Literal

from apps.chat.models import ChatMessage

Role = Literal["system", "user", "assistant"]


class ChatService:
    """Stateless service for managing chat history per (platform, user)."""

    @staticmethod
    def append(
        *,
        platform: str,
        platform_user_id: str,
        role: Role,
        content: str,
    ) -> ChatMessage:
        """Append a message to the user's chat history."""
        return ChatMessage.objects.create(
            platform=platform,
            platform_user_id=platform_user_id,
            role=role,
            content=content,
        )

    @staticmethod
    def get_history(
        *,
        platform: str,
        platform_user_id: str,
        limit: int = 20,
    ) -> list[ChatMessage]:
        """Return the most recent messages for a user (oldest first)."""
        # Get latest messages (newest first), then reverse for chronological order
        qs = ChatMessage.objects.filter(
            platform=platform,
            platform_user_id=platform_user_id,
        ).order_by("-created_at")[:limit]
        messages = list(qs)
        messages.reverse()
        return messages

    @staticmethod
    def clear_history(*, platform: str, platform_user_id: str) -> int:
        """Delete all messages for a user. Returns count of deleted rows."""
        deleted, _ = ChatMessage.objects.filter(
            platform=platform,
            platform_user_id=platform_user_id,
        ).delete()
        return deleted

    @staticmethod
    def count_messages(*, platform: str, platform_user_id: str) -> int:
        """Return total message count for a user."""
        return ChatMessage.objects.filter(
            platform=platform,
            platform_user_id=platform_user_id,
        ).count()
