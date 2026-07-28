import logging
import time
from pathlib import Path
from typing import Any, Iterator, Optional

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.db import close_old_connections
from django.db.models import Count, QuerySet
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django_ratelimit.decorators import ratelimit
from prometheus_client import Counter, Histogram
from requests.exceptions import ConnectionError, RequestException

from .image_processor import (
    delete_branch_chat_images,
    delete_chat_message_images,
    get_validated_image_bytes,
)
from .models import ChatBranch, ChatMessage, TeorPersona
from .services import (
    build_ollama_messages,
    collect_ollama_response,
    collect_ollama_with_tools,
    get_available_models,
    get_models_with_reasoning,
    get_multimodal_models,
    get_tool_capable_models,
    iter_ollama_response,
)
from .sse import format_sse
from .teor_api import GENDER_CHOICES, get_teor_client
from .teor_services import (
    UI_MODE_OLLAMA,
    UI_MODE_SESSION_KEY,
    UI_MODE_TEOR,
    TEOR_CHAT_CLEAR_ERROR,
    TEOR_CONNECTION_ERROR,
    TEOR_PERSONA_CREATE_ERROR,
    TEOR_PERSONA_DELETE_ERROR,
    apply_chat_personality,
    clear_teor_chat,
    create_teor_persona,
    ensure_teor_interlocutor,
    gender_label,
    get_or_create_teor_profile,
    parse_persona_post,
    parse_profile_post,
    profile_is_complete,
    refresh_relationship_state,
    save_teor_profile,
    soft_delete_teor_persona,
    sync_teor_history,
    update_teor_persona_avatar,
)

logger = logging.getLogger(__name__)

CHAT_REQUESTS = Counter(
    "chat_requests_total",
    "Total chat requests",
    ["request_type", "model"],
)
MESSAGE_TYPES = Counter(
    "chat_message_types_total",
    "Count of different message types",
    ["sender", "has_image"],
)
REQUEST_DURATION = Histogram(
    "chat_request_duration_seconds",
    "Duration of chat processing",
    ["request_type", "model"],
)
ERROR_COUNTER = Counter(
    "chat_errors_total",
    "Total errors in chat processing",
    ["error_type"],
)

SYSTEM_ERROR_MESSAGE = "Oops... something went wrong... try again"
STOPPED_SUFFIX = "\n\n*[generation stopped]*"
RATE_LIMIT_MESSAGE = "Too many requests. Please wait a moment and try again."


def _get_ui_mode(request: HttpRequest) -> str:
    """Return the active UI mode, forcing Ollama when TEOR is disabled."""
    if not settings.TEOR_ENABLED:
        return UI_MODE_OLLAMA
    return request.session.get(UI_MODE_SESSION_KEY, UI_MODE_OLLAMA)


def _checkbox_enabled(post: Any, name: str) -> bool:
    """
    Interpret a checkbox value from POST data.

    Args:
        post: Request POST mapping.
        name (str): Form field name.

    Returns:
        bool: True when the field value equals ``True``.
    """
    return post.get(name) == "True"


def _apply_branch_from_post(branch: ChatBranch, post: Any) -> None:
    """
    Update a chat branch from submitted form data.

    Args:
        branch (ChatBranch): Branch instance to update.
        post: Request POST mapping.

    Raises:
        ValueError: If the chat name is empty or numeric fields are invalid.
    """
    name = post.get("name", "").strip()
    if not name:
        raise ValueError("Chat name cannot be empty")
    branch.name = name
    branch.description = post.get("description") or None
    branch.prompt = post.get("prompt", "")
    branch.engine = ChatBranch.Engine.OLLAMA
    branch.request_type = post.get("request_type", ChatBranch.RequestType.CHAT)
    branch.response_type = post.get(
        "response_type", ChatBranch.ResponseType.STREAM
    )
    branch.selected_model = post.get("model") or branch.selected_model
    branch.temperature = float(post.get("temperature", branch.temperature))
    branch.multimodal = _checkbox_enabled(post, "multimodal")
    branch.think = _checkbox_enabled(post, "think")
    branch.reasoning = _checkbox_enabled(post, "reasoning")
    branch.tools_enabled = _checkbox_enabled(post, "tools_enabled")
    if branch.tools_enabled:
        branch.request_type = ChatBranch.RequestType.CHAT
    branch.num_ctx = int(post.get("num_ctx", branch.num_ctx))


def _user_message_payload(message: ChatMessage) -> dict[str, Any]:
    """
    Build a JSON-serializable payload for a user message SSE event.

    Args:
        message (ChatMessage): User message instance.

    Returns:
        dict[str, Any]: Message id, content, timestamp, and optional image URL.
    """
    image_url = message.image.url if message.image else None
    return {
        "id": message.id,
        "content": message.message,
        "timestamp": message.timestamp.isoformat(),
        "image_url": image_url,
    }


def _sse_error(message: str) -> StreamingHttpResponse:
    """
    Return a single-event SSE response containing an error payload.

    Args:
        message (str): Error text for the client.

    Returns:
        StreamingHttpResponse: SSE response with cache-busting headers.
    """
    response = StreamingHttpResponse(
        iter([format_sse("error", {"message": message})]),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


def _truncate_messages_after(branch: ChatBranch, message: ChatMessage) -> list[int]:
    """
    Delete messages after the given point and remove their stored images.

    Args:
        branch (ChatBranch): Chat branch owning the messages.
        message (ChatMessage): Last message that should remain in history.

    Returns:
        list[int]: Primary keys of removed messages.
    """
    to_remove = branch.messages.filter(id__gt=message.id)
    removed = list(to_remove.values_list("id", flat=True))
    delete_chat_message_images(to_remove)
    to_remove.delete()
    return removed


def _prepare_regeneration(
    branch: ChatBranch, message_id: int
) -> tuple[Optional[ChatMessage], list[int], Optional[str]]:
    """
    Prepare history for regenerating from a user or assistant message.

    Args:
        branch (ChatBranch): Chat branch owning the messages.
        message_id (int): Message id to regenerate from.

    Returns:
        tuple[Optional[ChatMessage], list[int], Optional[str]]:
            User message to answer, removed message ids, and optional error text.
    """
    target = get_object_or_404(ChatMessage, id=message_id, chat_branch=branch)

    if target.sender == ChatMessage.Sender.SYSTEM:
        return None, [], "Cannot regenerate from system messages"

    if target.sender == ChatMessage.Sender.ASSISTANT:
        user_message = (
            branch.messages.filter(sender=ChatMessage.Sender.USER, id__lt=target.id)
            .order_by("-id")
            .first()
        )
        if not user_message:
            return None, [], "No user message found for regeneration"
        to_remove = branch.messages.filter(id__gte=target.id)
        removed_ids = list(to_remove.values_list("id", flat=True))
        delete_chat_message_images(to_remove)
        to_remove.delete()
    else:
        user_message = target
        removed_ids = _truncate_messages_after(branch, target)

    return user_message, removed_ids, None


def _prepare_edit_and_regenerate(
    branch: ChatBranch, message_id: int, new_content: str
) -> tuple[Optional[ChatMessage], list[int], Optional[str]]:
    """
    Update a user message and truncate subsequent history.

    Args:
        branch (ChatBranch): Chat branch owning the messages.
        message_id (int): User message id to edit.
        new_content (str): Replacement message text.

    Returns:
        tuple[Optional[ChatMessage], list[int], Optional[str]]:
            Updated user message, removed message ids, and optional error text.
    """
    target = get_object_or_404(
        ChatMessage,
        id=message_id,
        chat_branch=branch,
        sender=ChatMessage.Sender.USER,
    )
    new_content = new_content.strip()
    if not new_content:
        return None, [], "Message cannot be empty"

    target.message = new_content
    target.save(update_fields=["message"])
    removed_ids = _truncate_messages_after(branch, target)
    return target, removed_ids, None


def _parse_message_submission(
    request: HttpRequest, branch: ChatBranch
) -> tuple[Optional[ChatMessage], Optional[str]]:
    """
    Create a new user message from a POST submission.

    Args:
        request (HttpRequest): Current HTTP request.
        branch (ChatBranch): Chat branch receiving the message.

    Returns:
        tuple[Optional[ChatMessage], Optional[str]]:
            Created user message and optional validation error text.
    """
    message_text = request.POST.get("message", "").strip()
    img_file = request.FILES.get("image")
    has_image = img_file is not None
    image_bytes = None

    if img_file:
        try:
            image_bytes = get_validated_image_bytes(img_file)
        except ValueError as exc:
            ERROR_COUNTER.labels(error_type="image_processing").inc()
            return None, str(exc)

    if not message_text and not has_image:
        return None, "Message cannot be empty"

    user_message = ChatMessage.objects.create(
        chat_branch=branch,
        sender=ChatMessage.Sender.USER,
        message=message_text,
    )

    if image_bytes is not None:
        ext = Path(img_file.name).suffix.lower() or ".png"
        user_message.image.save(
            f"{user_message.id}{ext}",
            ContentFile(image_bytes),
            save=True,
        )

    MESSAGE_TYPES.labels(sender="user", has_image=str(has_image)).inc()
    return user_message, None


def _resolve_stream_request(
    request: HttpRequest, branch: ChatBranch
) -> tuple[Optional[ChatMessage], list[int], Optional[str], Optional[str]]:
    """
    Resolve the user message and stream preamble for an SSE request.

    Args:
        request (HttpRequest): Current HTTP request.
        branch (ChatBranch): Chat branch receiving the message.

    Returns:
        tuple[Optional[ChatMessage], list[int], Optional[str], Optional[str]]:
            User message, removed ids, lead SSE event name, and optional error.
    """
    edit_id = request.POST.get("edit_message_id")
    regenerate_id = request.POST.get("regenerate_message_id")

    if edit_id and regenerate_id:
        return None, [], None, "Invalid request: choose edit or regenerate, not both"

    if edit_id:
        user_message, removed_ids, error = _prepare_edit_and_regenerate(
            branch, edit_id, request.POST.get("message", "")
        )
        if error:
            return None, [], None, error
        return user_message, removed_ids, "message_updated", None

    if regenerate_id:
        user_message, removed_ids, error = _prepare_regeneration(branch, regenerate_id)
        if error:
            return None, removed_ids, None, error
        return user_message, removed_ids, None, None

    user_message, error = _parse_message_submission(request, branch)
    if error:
        return None, [], None, error
    return user_message, [], "user_message", None


def _yield_lead_events(
    user_message: ChatMessage,
    removed_ids: list[int],
    lead_event: Optional[str],
) -> Iterator[str]:
    """
    Yield initial SSE events before assistant generation starts.

    Args:
        user_message (ChatMessage): User message included in lead events.
        removed_ids (list[int]): Truncated message ids, if any.
        lead_event (Optional[str]): Lead event name for the user message.

    Yields:
        str: Formatted SSE event payloads.
    """
    if removed_ids:
        yield format_sse("truncated", {"removed_ids": removed_ids})
    if lead_event == "user_message":
        yield format_sse("user_message", _user_message_payload(user_message))
    elif lead_event == "message_updated":
        yield format_sse("message_updated", _user_message_payload(user_message))


def _save_assistant_reply(
    branch: ChatBranch,
    full_content: str,
    full_thinking: str,
    emotion_label: str = "",
    tool_calls: Optional[list[dict[str, Any]]] = None,
) -> ChatMessage:
    """
    Persist a completed assistant reply.

    Args:
        branch (ChatBranch): Chat branch receiving the reply.
        full_content (str): Assistant message text.
        full_thinking (str): Assistant reasoning text.
        emotion_label (str): Optional TEOR emotion label.
        tool_calls (Optional[list[dict[str, Any]]]): Optional tool call payloads.

    Returns:
        ChatMessage: Saved assistant message instance.
    """
    assistant = ChatMessage.objects.create(
        chat_branch=branch,
        sender=ChatMessage.Sender.ASSISTANT,
        message=full_content,
        think=full_thinking,
        emotion_label=emotion_label or "",
        tool_calls=tool_calls or [],
    )
    MESSAGE_TYPES.labels(sender="assistant", has_image="False").inc()
    return assistant


def _save_tool_turn(branch: ChatBranch, turn: dict[str, Any]) -> list[ChatMessage]:
    """
    Persist an assistant tool-call turn and its tool results.

    Args:
        branch (ChatBranch): Chat branch receiving the turn.
        turn (dict[str, Any]): Tool turn payload with content, thinking,
            tool_calls, and results.

    Returns:
        list[ChatMessage]: Saved assistant and tool messages.
    """
    saved: list[ChatMessage] = []
    assistant = _save_assistant_reply(
        branch,
        turn.get("content") or "",
        turn.get("thinking") or "",
        tool_calls=turn.get("tool_calls") or [],
    )
    saved.append(assistant)
    for result in turn.get("results") or []:
        tool_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.TOOL,
            message=result.get("content") or "",
            tool_name=result.get("name") or "",
        )
        MESSAGE_TYPES.labels(sender="tool", has_image="False").inc()
        saved.append(tool_msg)
    return saved


def _record_request_metrics(branch: ChatBranch, start_time: float) -> None:
    """
    Record Prometheus metrics for a completed chat request.

    Args:
        branch (ChatBranch): Chat branch used for the request.
        start_time (float): Monotonic start timestamp from ``time.time()``.
    """
    REQUEST_DURATION.labels(
        request_type=branch.request_type,
        model=branch.selected_model,
    ).observe(time.time() - start_time)
    CHAT_REQUESTS.labels(
        request_type="message",
        model=branch.selected_model,
    ).inc()


def _ensure_teor_interlocutor_for_branch(
    branch: ChatBranch, request: HttpRequest
) -> TeorPersona:
    """
    Ensure the TEOR persona and interlocutor exist for a TEOR chat branch.

    Args:
        branch (ChatBranch): TEOR-backed chat branch.
        request (HttpRequest): Current request for profile lookup.

    Returns:
        TeorPersona: Local persona linked to the branch.

    Raises:
        ValueError: If persona or profile data is missing.
    """
    try:
        persona = branch.teor_persona
    except TeorPersona.DoesNotExist as exc:
        raise ValueError("TEOR persona not found for this chat") from exc

    profile = get_or_create_teor_profile(request.user)
    if not profile_is_complete(profile):
        raise ValueError("Complete your TEOR profile before chatting")

    ensure_teor_interlocutor(persona, profile)
    persona.refresh_from_db()
    return persona


def _teor_assistant_reply(
    branch: ChatBranch,
    user_message: ChatMessage,
    request: HttpRequest,
    removed_ids: Optional[list[int]] = None,
    lead_event: Optional[str] = None,
) -> Iterator[str]:
    """
    Run a one-step TEOR dialogue turn and emit the reply over SSE.

    Args:
        branch (ChatBranch): TEOR-backed chat branch.
        user_message (ChatMessage): User message being answered.
        request (HttpRequest): Current request for user defaults.
        removed_ids (Optional[list[int]]): Truncated message ids for lead events.
        lead_event (Optional[str]): Lead SSE event name for the user message.

    Yields:
        str: Formatted SSE event payloads.
    """
    close_old_connections()
    start_time = time.time()

    yield from _yield_lead_events(user_message, removed_ids or [], lead_event)
    yield format_sse("generating", {"engine": "teor"})

    try:
        persona = _ensure_teor_interlocutor_for_branch(branch, request)
        payload = get_teor_client().chat(
            persona.teor_persona_id,
            persona.interlocutor_id,
            user_message.message,
        )
        full_content = payload.get("reply", "")

        if full_content:
            emotion = payload.get("emotion") or ""
            amygdala_state = payload.get("amygdala_state") or ""
            personality = payload.get("personality") or {}
            apply_chat_personality(
                persona,
                personality,
                emotion=emotion,
                amygdala_state=amygdala_state,
            )
            relationship = refresh_relationship_state(persona)
            persona.refresh_from_db()
            assistant = _save_assistant_reply(
                branch, full_content, "", emotion_label=emotion
            )
            yield format_sse(
                "done",
                {
                    "message_id": assistant.id,
                    "content": full_content,
                    "thinking": "",
                    "timestamp": assistant.timestamp.isoformat(),
                    "engine": "teor",
                    "emotion": emotion or None,
                    "amygdala_state": amygdala_state or None,
                    "personality": personality or None,
                    "trust": persona.trust
                    if persona.trust is not None
                    else relationship.get("trust"),
                    "affection": persona.affection
                    if persona.affection is not None
                    else relationship.get("affection"),
                    "relationship_summary": persona.relationship_summary
                    or relationship.get("relationship_summary"),
                    "interlocutor_name": payload.get("interlocutor_name"),
                },
            )
        else:
            ERROR_COUNTER.labels(error_type="teor_empty_response").inc()
            system_msg = ChatMessage.objects.create(
                chat_branch=branch,
                sender=ChatMessage.Sender.SYSTEM,
                message=SYSTEM_ERROR_MESSAGE,
            )
            yield format_sse(
                "error",
                {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
            )
    except ValueError as exc:
        ERROR_COUNTER.labels(error_type="teor_validation").inc()
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=str(exc),
        )
        yield format_sse(
            "error",
            {"message": str(exc), "message_id": system_msg.id},
        )
    except RequestException as exc:
        ERROR_COUNTER.labels(error_type="teor_connection").inc()
        logger.error("TEOR connection error: %s", exc)
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=TEOR_CONNECTION_ERROR,
        )
        yield format_sse(
            "error",
            {"message": TEOR_CONNECTION_ERROR, "message_id": system_msg.id},
        )
    except Exception as exc:
        ERROR_COUNTER.labels(error_type="teor_general").inc()
        logger.exception("TEOR processing error: %s", exc)
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=SYSTEM_ERROR_MESSAGE,
        )
        yield format_sse(
            "error",
            {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
        )
    finally:
        _record_request_metrics(branch, start_time)
        close_old_connections()


def _streaming_assistant_reply(
    branch: ChatBranch,
    user_message: ChatMessage,
    removed_ids: Optional[list[int]] = None,
    lead_event: Optional[str] = None,
) -> Iterator[str]:
    """
    Stream assistant output from Ollama and persist the final reply.

    Args:
        branch (ChatBranch): Chat branch with generation settings.
        user_message (ChatMessage): User message being answered.
        removed_ids (Optional[list[int]]): Truncated message ids for lead events.
        lead_event (Optional[str]): Lead SSE event name for the user message.

    Yields:
        str: Formatted SSE event payloads.
    """
    close_old_connections()
    start_time = time.time()
    content_parts: list[str] = []
    thinking_parts: list[str] = []
    saved_any = False
    final_content = ""
    final_thinking = ""

    yield from _yield_lead_events(user_message, removed_ids or [], lead_event)
    ollama_messages = build_ollama_messages(branch.messages)

    try:
        for chunk in iter_ollama_response(branch, ollama_messages):
            chunk_type = chunk.get("type")
            if chunk_type == "content":
                content_parts.append(chunk["text"])
                yield format_sse("chunk", chunk)
            elif chunk_type == "thinking":
                thinking_parts.append(chunk["text"])
                yield format_sse("chunk", chunk)
            elif chunk_type == "tool_call":
                yield format_sse(
                    "tool_call",
                    {
                        "name": chunk.get("name") or "",
                        "arguments": chunk.get("arguments") or {},
                    },
                )
            elif chunk_type == "tool_result":
                yield format_sse(
                    "tool_result",
                    {
                        "name": chunk.get("name") or "",
                        "content": chunk.get("content") or "",
                    },
                )
            elif chunk_type == "tool_turn":
                saved = _save_tool_turn(branch, chunk)
                saved_any = True
                content_parts = []
                thinking_parts = []
                yield format_sse(
                    "tool_turn",
                    {
                        "message_ids": [msg.id for msg in saved],
                        "tool_calls": chunk.get("tool_calls") or [],
                        "results": chunk.get("results") or [],
                    },
                )
            elif chunk_type == "final":
                final_content = chunk.get("content") or ""
                final_thinking = chunk.get("thinking") or ""
                if chunk.get("error") and not final_content and not saved_any:
                    system_msg = ChatMessage.objects.create(
                        chat_branch=branch,
                        sender=ChatMessage.Sender.SYSTEM,
                        message=chunk["error"],
                    )
                    yield format_sse(
                        "error",
                        {"message": chunk["error"], "message_id": system_msg.id},
                    )
                    return
            elif chunk_type == "tool_calls":
                # Intermediate stream marker; agent loop handles execution.
                continue
            else:
                yield format_sse("chunk", chunk)

        if branch.tools_enabled:
            full_content = final_content
            full_thinking = final_thinking
        else:
            full_content = "".join(content_parts)
            full_thinking = "".join(thinking_parts)

        if full_content or saved_any:
            if full_content or not saved_any:
                assistant = _save_assistant_reply(branch, full_content, full_thinking)
                yield format_sse(
                    "done",
                    {
                        "message_id": assistant.id,
                        "content": full_content,
                        "thinking": full_thinking,
                        "timestamp": assistant.timestamp.isoformat(),
                    },
                )
            else:
                # Tool turns saved but no final text; still close the stream.
                yield format_sse(
                    "done",
                    {
                        "message_id": None,
                        "content": "",
                        "thinking": "",
                        "timestamp": None,
                    },
                )
        else:
            ERROR_COUNTER.labels(error_type="empty_response").inc()
            system_msg = ChatMessage.objects.create(
                chat_branch=branch,
                sender=ChatMessage.Sender.SYSTEM,
                message=SYSTEM_ERROR_MESSAGE,
            )
            yield format_sse(
                "error",
                {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
            )
    except GeneratorExit:
        full_content = "".join(content_parts) or final_content
        full_thinking = "".join(thinking_parts) or final_thinking
        if full_content:
            ChatMessage.objects.create(
                chat_branch=branch,
                sender=ChatMessage.Sender.ASSISTANT,
                message=full_content + STOPPED_SUFFIX,
                think=full_thinking,
            )
        raise
    except (ConnectionError, RequestException) as exc:
        ERROR_COUNTER.labels(error_type="connection").inc()
        logger.error("Ollama connection error: %s", exc)
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=SYSTEM_ERROR_MESSAGE,
        )
        yield format_sse(
            "error",
            {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
        )
    except Exception as exc:
        ERROR_COUNTER.labels(error_type="general").inc()
        logger.exception("Stream processing error: %s", exc)
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=SYSTEM_ERROR_MESSAGE,
        )
        yield format_sse(
            "error",
            {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
        )
    finally:
        _record_request_metrics(branch, start_time)
        close_old_connections()


def _onetime_assistant_reply(
    branch: ChatBranch,
    user_message: ChatMessage,
    removed_ids: Optional[list[int]] = None,
    lead_event: Optional[str] = None,
) -> Iterator[str]:
    """
    Generate a one-shot assistant reply and emit it over SSE.

    Args:
        branch (ChatBranch): Chat branch with generation settings.
        user_message (ChatMessage): User message being answered.
        removed_ids (Optional[list[int]]): Truncated message ids for lead events.
        lead_event (Optional[str]): Lead SSE event name for the user message.

    Yields:
        str: Formatted SSE event payloads.
    """
    close_old_connections()
    start_time = time.time()

    yield from _yield_lead_events(user_message, removed_ids or [], lead_event)
    yield format_sse("generating", {})
    ollama_messages = build_ollama_messages(branch.messages)

    try:
        if branch.tools_enabled:
            saved_any = False
            full_content = ""
            full_thinking = ""
            for chunk in collect_ollama_with_tools(branch, ollama_messages):
                chunk_type = chunk.get("type")
                if chunk_type == "tool_call":
                    yield format_sse(
                        "tool_call",
                        {
                            "name": chunk.get("name") or "",
                            "arguments": chunk.get("arguments") or {},
                        },
                    )
                elif chunk_type == "tool_result":
                    yield format_sse(
                        "tool_result",
                        {
                            "name": chunk.get("name") or "",
                            "content": chunk.get("content") or "",
                        },
                    )
                elif chunk_type == "tool_turn":
                    saved = _save_tool_turn(branch, chunk)
                    saved_any = True
                    yield format_sse(
                        "tool_turn",
                        {
                            "message_ids": [msg.id for msg in saved],
                            "tool_calls": chunk.get("tool_calls") or [],
                            "results": chunk.get("results") or [],
                        },
                    )
                elif chunk_type == "final":
                    full_content = chunk.get("content") or ""
                    full_thinking = chunk.get("thinking") or ""
                    if chunk.get("error") and not full_content and not saved_any:
                        system_msg = ChatMessage.objects.create(
                            chat_branch=branch,
                            sender=ChatMessage.Sender.SYSTEM,
                            message=chunk["error"],
                        )
                        yield format_sse(
                            "error",
                            {
                                "message": chunk["error"],
                                "message_id": system_msg.id,
                            },
                        )
                        return

            if full_content or not saved_any:
                if not full_content and not saved_any:
                    ERROR_COUNTER.labels(error_type="empty_response").inc()
                    system_msg = ChatMessage.objects.create(
                        chat_branch=branch,
                        sender=ChatMessage.Sender.SYSTEM,
                        message=SYSTEM_ERROR_MESSAGE,
                    )
                    yield format_sse(
                        "error",
                        {
                            "message": SYSTEM_ERROR_MESSAGE,
                            "message_id": system_msg.id,
                        },
                    )
                    return
                if full_content or not saved_any:
                    assistant = _save_assistant_reply(
                        branch, full_content, full_thinking
                    )
                    yield format_sse(
                        "done",
                        {
                            "message_id": assistant.id,
                            "content": full_content,
                            "thinking": full_thinking,
                            "timestamp": assistant.timestamp.isoformat(),
                        },
                    )
                else:
                    yield format_sse(
                        "done",
                        {
                            "message_id": None,
                            "content": "",
                            "thinking": "",
                            "timestamp": None,
                        },
                    )
            else:
                yield format_sse(
                    "done",
                    {
                        "message_id": None,
                        "content": "",
                        "thinking": "",
                        "timestamp": None,
                    },
                )
            return

        full_content, full_thinking = collect_ollama_response(branch, ollama_messages)

        if full_content:
            assistant = _save_assistant_reply(branch, full_content, full_thinking)
            yield format_sse(
                "done",
                {
                    "message_id": assistant.id,
                    "content": full_content,
                    "thinking": full_thinking,
                    "timestamp": assistant.timestamp.isoformat(),
                },
            )
        else:
            ERROR_COUNTER.labels(error_type="empty_response").inc()
            system_msg = ChatMessage.objects.create(
                chat_branch=branch,
                sender=ChatMessage.Sender.SYSTEM,
                message=SYSTEM_ERROR_MESSAGE,
            )
            yield format_sse(
                "error",
                {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
            )
    except (ConnectionError, RequestException) as exc:
        ERROR_COUNTER.labels(error_type="connection").inc()
        logger.error("Ollama connection error: %s", exc)
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=SYSTEM_ERROR_MESSAGE,
        )
        yield format_sse(
            "error",
            {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
        )
    except Exception as exc:
        ERROR_COUNTER.labels(error_type="general").inc()
        logger.exception("One-time processing error: %s", exc)
        system_msg = ChatMessage.objects.create(
            chat_branch=branch,
            sender=ChatMessage.Sender.SYSTEM,
            message=SYSTEM_ERROR_MESSAGE,
        )
        yield format_sse(
            "error",
            {"message": SYSTEM_ERROR_MESSAGE, "message_id": system_msg.id},
        )
    finally:
        _record_request_metrics(branch, start_time)
        close_old_connections()


def _stream_assistant_reply(
    branch: ChatBranch,
    user_message: ChatMessage,
    request: HttpRequest,
    removed_ids: Optional[list[int]] = None,
    lead_event: Optional[str] = None,
) -> Iterator[str]:
    """
    Dispatch to streaming or one-time assistant generation based on branch settings.

    Args:
        branch (ChatBranch): Chat branch with generation settings.
        user_message (ChatMessage): User message being answered.
        request (HttpRequest): Current request.
        removed_ids (Optional[list[int]]): Truncated message ids for lead events.
        lead_event (Optional[str]): Lead SSE event name for the user message.

    Yields:
        str: Formatted SSE event payloads.
    """
    if branch.is_teor:
        yield from _teor_assistant_reply(
            branch,
            user_message,
            request,
            removed_ids=removed_ids,
            lead_event=lead_event,
        )
        return

    if branch.response_type == ChatBranch.ResponseType.ONETIME:
        yield from _onetime_assistant_reply(
            branch, user_message, removed_ids=removed_ids, lead_event=lead_event
        )
    else:
        yield from _streaming_assistant_reply(
            branch, user_message, removed_ids=removed_ids, lead_event=lead_event
        )


@login_required
def create_chat(request: HttpRequest) -> HttpResponse:
    """
    Create a new chat branch from submitted settings.

    Args:
        request (HttpRequest): Current HTTP request.

    Returns:
        HttpResponse: Redirect to the new chat or back to chat home on error.
    """
    if request.method != "POST":
        return redirect("chat_home")

    try:
        new_branch = ChatBranch(user=request.user)
        _apply_branch_from_post(new_branch, request.POST)
        new_branch.save()
        CHAT_REQUESTS.labels(request_type="create", model=new_branch.selected_model).inc()
        messages.success(request, "Chat successfully created!")
        return redirect("chat_detail", branch_id=new_branch.id)
    except (TypeError, ValueError) as exc:
        ERROR_COUNTER.labels(error_type="create_chat").inc()
        messages.error(request, f"Error: {exc}")
        return redirect("chat_home")


@login_required
def chat_view(
    request: HttpRequest,
    branch_id: Optional[int] = None,
    persona_id: Optional[int] = None,
) -> HttpResponse:
    """
    Render the chat page in Ollama or TEOR UI mode.

    Args:
        request (HttpRequest): Current HTTP request.
        branch_id (Optional[int]): Selected Ollama chat branch id.
        persona_id (Optional[int]): Selected TEOR persona id.

    Returns:
        HttpResponse: Rendered chat page.
    """
    user = request.user
    ui_mode = _get_ui_mode(request)

    if persona_id is not None and settings.TEOR_ENABLED:
        request.session[UI_MODE_SESSION_KEY] = UI_MODE_TEOR
        ui_mode = UI_MODE_TEOR

    available_models = get_available_models()
    branches: QuerySet[ChatBranch] | list[ChatBranch] = []
    personas: QuerySet[TeorPersona] | list[TeorPersona] = []
    selected_branch = None
    selected_persona = None
    chat_messages: QuerySet[ChatMessage] | list[ChatMessage] = []
    teor_profile = None
    teor_profile_complete = False
    display_name = user.username

    if settings.TEOR_ENABLED:
        teor_profile = get_or_create_teor_profile(user)
        teor_profile_complete = profile_is_complete(teor_profile)
        if teor_profile_complete:
            display_name = teor_profile.display_name

    if settings.TEOR_ENABLED and ui_mode == UI_MODE_TEOR:
        personas = TeorPersona.objects.filter(user=user).select_related("chat_branch")
        if persona_id:
            selected_persona = get_object_or_404(TeorPersona, id=persona_id, user=user)
            selected_branch = selected_persona.chat_branch
            if (
                not selected_branch.messages.exists()
                and selected_persona.interlocutor_id
            ):
                try:
                    sync_teor_history(selected_persona)
                except RequestException as exc:
                    logger.warning("TEOR history sync failed: %s", exc)
            chat_messages = selected_branch.messages.all()
    else:
        branches = (
            ChatBranch.objects.filter(user=user, engine=ChatBranch.Engine.OLLAMA)
            .annotate(message_count=Count("messages"))
        )
        if branch_id:
            selected_branch = get_object_or_404(
                ChatBranch,
                id=branch_id,
                user=user,
                engine=ChatBranch.Engine.OLLAMA,
            )
            chat_messages = selected_branch.messages.all()

    return render(
        request,
        "chat/chat.html",
        {
            "ui_mode": ui_mode,
            "branches": branches,
            "personas": personas,
            "selected_branch": selected_branch,
            "selected_persona": selected_persona,
            "teor_profile": teor_profile,
            "teor_profile_complete": teor_profile_complete,
            "display_name": display_name,
            "chat_messages": chat_messages,
            "models": available_models,
            "multimodal": get_multimodal_models(),
            "reasoning": get_models_with_reasoning(),
            "tool_models": get_tool_capable_models(),
            "gender_choices": GENDER_CHOICES,
            "persona_gender_label": gender_label(
                selected_persona.gender if selected_persona else None
            ),
        },
    )


@require_POST
@login_required
def set_ui_mode(request: HttpRequest) -> HttpResponse:
    """Switch between Ollama and TEOR UI modes."""
    if not settings.TEOR_ENABLED:
        return redirect("chat_home")

    mode = request.POST.get("mode", UI_MODE_OLLAMA)
    if mode == UI_MODE_TEOR:
        # Always enter TEOR UI so history/personas remain reachable even when
        # the TEOR service is down; only warn about the connection failure.
        if not get_teor_client().is_available():
            messages.error(request, TEOR_CONNECTION_ERROR)
        request.session[UI_MODE_SESSION_KEY] = UI_MODE_TEOR
        return redirect("teor_home")

    request.session[UI_MODE_SESSION_KEY] = UI_MODE_OLLAMA
    return redirect("chat_home")


@require_POST
@login_required
def save_teor_profile_view(request: HttpRequest) -> HttpResponse:
    """Save the user's TEOR interlocutor profile."""
    if not settings.TEOR_ENABLED:
        return redirect("chat_home")

    try:
        display_name, age, gender, description = parse_profile_post(request.POST)
        save_teor_profile(request.user, display_name, age, gender, description)
        messages.success(request, "TEOR profile saved")
    except ValueError as exc:
        messages.error(request, str(exc))
    except RequestException as exc:
        ERROR_COUNTER.labels(error_type="teor_profile_sync").inc()
        logger.error("TEOR profile sync failed: %s", exc)
        messages.success(request, "TEOR profile saved locally")
        messages.warning(request, TEOR_CONNECTION_ERROR)

    candidate = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/teor/"
    if not url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        candidate = "/teor/"
    return redirect(candidate)


@require_POST
@login_required
def create_teor_persona_view(request: HttpRequest) -> HttpResponse:
    """Create a TEOR persona and redirect to its chat."""
    if not settings.TEOR_ENABLED:
        return redirect("chat_home")

    request.session[UI_MODE_SESSION_KEY] = UI_MODE_TEOR

    try:
        name, age, gender, description = parse_persona_post(request.POST)
        image_bytes = None
        image_name = "avatar.png"
        img_file = request.FILES.get("image")
        if img_file:
            image_bytes = get_validated_image_bytes(img_file)
            image_name = Path(img_file.name).name or image_name

        persona = create_teor_persona(
            request.user,
            name,
            age,
            gender,
            description,
            image_bytes=image_bytes,
            image_name=image_name,
        )
        messages.success(request, f"Persona «{persona.name}» created")
        return redirect("teor_persona_detail", persona_id=persona.id)
    except RequestException as exc:
        ERROR_COUNTER.labels(error_type="create_teor_persona").inc()
        logger.error("TEOR persona creation failed: %s", exc)
        messages.error(request, TEOR_CONNECTION_ERROR)
        return redirect("teor_home")
    except ValueError as exc:
        ERROR_COUNTER.labels(error_type="create_teor_persona").inc()
        messages.error(request, f"{TEOR_PERSONA_CREATE_ERROR} {exc}")
        return redirect("teor_home")


@require_POST
@login_required
def update_teor_persona_avatar_view(
    request: HttpRequest, persona_id: int
) -> HttpResponse:
    """Upload or replace a TEOR persona avatar after creation."""
    if not settings.TEOR_ENABLED:
        return redirect("chat_home")

    persona = get_object_or_404(TeorPersona, id=persona_id, user=request.user)
    request.session[UI_MODE_SESSION_KEY] = UI_MODE_TEOR

    img_file = request.FILES.get("image")
    if not img_file:
        messages.error(request, "Select an image to upload")
        return redirect("teor_persona_detail", persona_id=persona.id)

    try:
        image_bytes = get_validated_image_bytes(img_file)
        image_name = Path(img_file.name).name or "avatar.png"
        update_teor_persona_avatar(persona, image_bytes, image_name=image_name)
        messages.success(request, f"Avatar for «{persona.name}» updated")
    except ValueError as exc:
        ERROR_COUNTER.labels(error_type="update_teor_persona_avatar").inc()
        messages.error(request, str(exc))

    return redirect("teor_persona_detail", persona_id=persona.id)


@require_POST
@login_required
@ratelimit(key="user", rate=settings.CHAT_STREAM_RATE, method="POST", block=False)
def stream_message(request: HttpRequest, branch_id: int) -> HttpResponse:
    """
    Accept a chat action and stream the assistant reply over SSE.

    Args:
        request (HttpRequest): Current HTTP request.
        branch_id (int): Chat branch id.

    Returns:
        HttpResponse: SSE stream or single-event SSE error response.
    """
    if getattr(request, "limited", False):
        return _sse_error(RATE_LIMIT_MESSAGE)

    branch = get_object_or_404(ChatBranch, id=branch_id, user=request.user)
    if branch.is_teor and not settings.TEOR_ENABLED:
        return _sse_error("TEOR mode is disabled on this server")
    user_message, removed_ids, lead_event, error = _resolve_stream_request(
        request, branch
    )
    if error:
        return _sse_error(error)

    response = StreamingHttpResponse(
        _stream_assistant_reply(
            branch,
            user_message,
            request,
            removed_ids=removed_ids,
            lead_event=lead_event,
        ),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@require_POST
@login_required
def edit_chat(request: HttpRequest, branch_id: int) -> HttpResponse:
    """
    Update chat branch settings from submitted form data.

    Args:
        request (HttpRequest): Current HTTP request.
        branch_id (int): Chat branch id.

    Returns:
        HttpResponse: Redirect back to the edited chat.
    """
    branch = get_object_or_404(ChatBranch, id=branch_id, user=request.user)
    try:
        _apply_branch_from_post(branch, request.POST)
        branch.save()
        CHAT_REQUESTS.labels(request_type="edit", model=branch.selected_model).inc()
        messages.success(request, "Chat updated successfully")
    except (TypeError, ValueError) as exc:
        ERROR_COUNTER.labels(error_type="edit_chat").inc()
        messages.error(request, f"Error: {exc}")
    return redirect("chat_detail", branch_id=branch.id)


@require_POST
@login_required
def delete_chat(request: HttpRequest, branch_id: int) -> HttpResponse:
    """
    Delete a chat branch and its stored image files.

    Args:
        request (HttpRequest): Current HTTP request.
        branch_id (int): Chat branch id.

    Returns:
        HttpResponse: Redirect to chat home.
    """
    branch = get_object_or_404(ChatBranch, id=branch_id, user=request.user)
    model_name = branch.selected_model
    saved_branch_id = branch.id
    branch.delete()
    delete_branch_chat_images(saved_branch_id)
    CHAT_REQUESTS.labels(request_type="delete", model=model_name).inc()
    return redirect("chat_home")


@require_POST
@login_required
def delete_all_messages(request: HttpRequest, branch_id: int) -> HttpResponse:
    """
    Clear all messages and image files from a chat branch.

    Args:
        request (HttpRequest): Current HTTP request.
        branch_id (int): Chat branch id.

    Returns:
        HttpResponse: Redirect back to the chat.
    """
    branch = get_object_or_404(ChatBranch, id=branch_id, user=request.user)
    CHAT_REQUESTS.labels(
        request_type="clear_messages",
        model=branch.selected_model,
    ).inc()

    try:
        persona = branch.teor_persona
    except TeorPersona.DoesNotExist:
        persona = None

    if persona is not None:
        try:
            clear_teor_chat(persona)
            messages.success(request, "Chat cleared in TEOR and locally")
        except RequestException as exc:
            ERROR_COUNTER.labels(error_type="teor_clear_chat").inc()
            logger.error("TEOR chat clear failed: %s", exc)
            messages.error(request, TEOR_CHAT_CLEAR_ERROR)
        return redirect("teor_persona_detail", persona_id=persona.id)

    delete_branch_chat_images(branch.id)
    branch.messages.all().delete()
    return redirect("chat_detail", branch_id=branch.id)


@require_POST
@login_required
def delete_teor_persona_view(
    request: HttpRequest, persona_id: int
) -> HttpResponse:
    """Soft-delete a TEOR persona remotely and remove local records."""
    if not settings.TEOR_ENABLED:
        return redirect("chat_home")

    persona = get_object_or_404(TeorPersona, id=persona_id, user=request.user)
    request.session[UI_MODE_SESSION_KEY] = UI_MODE_TEOR
    name = persona.name

    try:
        soft_delete_teor_persona(persona)
        messages.success(request, f"Persona «{name}» deleted")
    except RequestException as exc:
        ERROR_COUNTER.labels(error_type="delete_teor_persona").inc()
        logger.error("TEOR persona delete failed: %s", exc)
        messages.error(request, TEOR_PERSONA_DELETE_ERROR)
        return redirect("teor_persona_detail", persona_id=persona.id)

    return redirect("teor_home")

