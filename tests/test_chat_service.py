"""Tests for the chat service (services/chat.py)."""

import pytest

from apps.chat.models import ChatMessage
from services.chat import ChatService


@pytest.mark.django_db
def test_chat_service_append_and_get() -> None:
    """Append messages and retrieve history."""
    platform = "bale"
    user_id = "12345"

    # Append messages
    ChatService.append(platform=platform, platform_user_id=user_id, role="user", content="Hello")
    ChatService.append(
        platform=platform, platform_user_id=user_id, role="assistant", content="Hi there!"
    )
    ChatService.append(
        platform=platform, platform_user_id=user_id, role="user", content="How are you?"
    )

    # Get history
    history = ChatService.get_history(platform=platform, platform_user_id=user_id)
    assert len(history) == 3
    assert history[0].role == "user"
    assert history[0].content == "Hello"
    assert history[1].role == "assistant"
    assert history[2].role == "user"
    assert history[2].content == "How are you?"


@pytest.mark.django_db
def test_chat_service_limit() -> None:
    """History respects the limit parameter."""
    platform = "bale"
    user_id = "67890"

    for i in range(25):
        ChatService.append(
            platform=platform, platform_user_id=user_id, role="user", content=f"msg{i}"
        )

    history = ChatService.get_history(platform=platform, platform_user_id=user_id, limit=10)
    assert len(history) == 10
    # Should get the last 10 messages
    assert history[0].content == "msg15"
    assert history[-1].content == "msg24"


@pytest.mark.django_db
def test_chat_service_clear() -> None:
    """Clear history deletes all messages for a user."""
    platform = "bale"
    user_id = "11111"

    ChatService.append(platform=platform, platform_user_id=user_id, role="user", content="test")
    ChatService.append(
        platform=platform, platform_user_id=user_id, role="assistant", content="test"
    )

    deleted = ChatService.clear_history(platform=platform, platform_user_id=user_id)
    assert deleted == 2

    history = ChatService.get_history(platform=platform, platform_user_id=user_id)
    assert len(history) == 0


@pytest.mark.django_db
def test_chat_service_isolation() -> None:
    """Different users/platforms have isolated histories."""
    ChatService.append(platform="bale", platform_user_id="user1", role="user", content="user1 msg")
    ChatService.append(
        platform="telegram", platform_user_id="user1", role="user", content="tg user1 msg"
    )
    ChatService.append(platform="bale", platform_user_id="user2", role="user", content="user2 msg")

    bale_user1 = ChatService.get_history(platform="bale", platform_user_id="user1")
    tg_user1 = ChatService.get_history(platform="telegram", platform_user_id="user1")
    bale_user2 = ChatService.get_history(platform="bale", platform_user_id="user2")

    assert len(bale_user1) == 1
    assert bale_user1[0].content == "user1 msg"
    assert len(tg_user1) == 1
    assert tg_user1[0].content == "tg user1 msg"
    assert len(bale_user2) == 1
    assert bale_user2[0].content == "user2 msg"


@pytest.mark.django_db
def test_chat_message_model_str() -> None:
    """ChatMessage __str__ representation."""
    msg = ChatMessage(platform="bale", platform_user_id="123", role="user", content="Hello world!")
    assert "bale:123 [user] Hello world!" in str(msg)
