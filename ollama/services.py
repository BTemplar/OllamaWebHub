import logging
from typing import Any, Iterator, Optional

from django.conf import settings
from django.core.cache import cache
from django.db.models import QuerySet

from ollama.image_processor import image_field_to_base64
from ollama.models import ChatBranch, ChatMessage
from ollama.ollama_api import get_ollama_client

logger = logging.getLogger(__name__)

PROMPT_PREFIX = (
    "This is a SYSTEM message. NEVER respond to it, it describes your "
    "behavior PATTERN or INSTRUCTIONS that the user wants you to FOLLOW: "
)

MAX_TOOL_ROUNDS = 5


def get_available_models() -> list[str]:
    """
    Return cached Ollama model names, excluding embedding models.

    Returns:
        list[str]: Available model names from the Ollama server.
    """
    cache_key = "ollama_available_models"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    payload = get_ollama_client().list_models()
    models = []
    if payload and isinstance(payload.get("models"), list):
        models = [
            model["name"]
            for model in payload["models"]
            if "embed" not in model.get("name", "")
        ]

    cache.set(cache_key, models, settings.OLLAMA_MODELS_CACHE_SECONDS)
    return models


def _model_base_name(model_name: str) -> str:
    """
    Extract the base model name without tag suffix.

    Args:
        model_name (str): Full Ollama model name, e.g. ``llama3:latest``.

    Returns:
        str: Lowercased base model name.
    """
    return model_name.split(":", 1)[0].lower()


def _get_model_capability_lists() -> dict[str, list[str]]:
    """
    Build cached lists of capability-tagged model base names.

    Returns:
        dict[str, list[str]]: Keys ``multimodal``, ``reasoning``, and ``tools``.
    """
    cache_key = "ollama_model_capabilities"
    cached = cache.get(cache_key)
    if cached is not None:
        # Older cache entries may omit tools; rebuild when missing.
        if "tools" in cached:
            return cached

    client = get_ollama_client()
    multimodal = []
    reasoning = []
    tools = []
    seen_multimodal = set()
    seen_reasoning = set()
    seen_tools = set()

    for model_name in get_available_models():
        payload = client.show_model(model_name)
        if not payload:
            continue
        capabilities = payload.get("capabilities") or []
        base_name = _model_base_name(model_name)
        if "vision" in capabilities and base_name not in seen_multimodal:
            seen_multimodal.add(base_name)
            multimodal.append(base_name)
        if "thinking" in capabilities and base_name not in seen_reasoning:
            seen_reasoning.add(base_name)
            reasoning.append(base_name)
        if "tools" in capabilities and base_name not in seen_tools:
            seen_tools.add(base_name)
            tools.append(base_name)

    result = {
        "multimodal": multimodal,
        "reasoning": reasoning,
        "tools": tools,
    }
    cache.set(cache_key, result, settings.OLLAMA_MODELS_CACHE_SECONDS)
    return result


def get_multimodal_models() -> list[str]:
    """
    Return base names of models that support vision input.

    Returns:
        list[str]: Multimodal-capable model base names.
    """
    return _get_model_capability_lists()["multimodal"]


def get_models_with_reasoning() -> list[str]:
    """
    Return base names of models that support thinking/reasoning output.

    Returns:
        list[str]: Reasoning-capable model base names.
    """
    return _get_model_capability_lists()["reasoning"]


def get_tool_capable_models() -> list[str]:
    """
    Return base names of models that support tool calling.

    Returns:
        list[str]: Tool-capable model base names.
    """
    return _get_model_capability_lists()["tools"]


def build_ollama_messages(
    queryset: QuerySet[ChatMessage], max_messages: Optional[int] = None
) -> list[dict[str, Any]]:
    """
    Convert stored chat messages into Ollama API message payloads.

    Args:
        queryset (QuerySet[ChatMessage]): Branch messages queryset.
        max_messages (Optional[int]): History limit; defaults to settings value.

    Returns:
        list[dict[str, Any]]: Messages with roles, content, and optional images.
    """
    max_messages = max_messages or settings.CHAT_MAX_CONTEXT_MESSAGES
    history = list(
        queryset.order_by("-timestamp")[:max_messages].only(
            "sender",
            "message",
            "image",
            "timestamp",
            "tool_calls",
            "tool_name",
        )
    )
    history.reverse()

    messages = []
    for msg in history:
        if msg.sender == ChatMessage.Sender.SYSTEM:
            continue
        if msg.sender == ChatMessage.Sender.TOOL:
            messages.append(
                {
                    "role": "tool",
                    "tool_name": msg.tool_name or "",
                    "content": msg.message,
                }
            )
            continue
        role = (
            "assistant"
            if msg.sender == ChatMessage.Sender.ASSISTANT
            else msg.sender
        )
        entry: dict[str, Any] = {"role": role, "content": msg.message}
        if msg.sender == ChatMessage.Sender.ASSISTANT and msg.tool_calls:
            entry["tool_calls"] = msg.tool_calls
        if msg.image:
            entry["images"] = [image_field_to_base64(msg.image)]
        messages.append(entry)
    return messages


def get_api_kwargs(branch: ChatBranch) -> dict[str, Any]:
    """
    Build keyword arguments passed to the Ollama API client.

    Args:
        branch (ChatBranch): Chat branch with generation settings.

    Returns:
        dict[str, Any]: API options such as temperature, context size, and think flag.
    """
    kwargs: dict[str, Any] = {
        "num_ctx": branch.num_ctx,
        "temperature": branch.temperature,
        "system_prompt": PROMPT_PREFIX + (branch.prompt or ""),
        "think": branch.think,
        "timeout": 300,
    }
    if branch.tools_enabled:
        from ollama.tools import get_builtin_tool_schemas

        kwargs["tools"] = get_builtin_tool_schemas()
    return kwargs


def _stream_chat_turn(
    branch: ChatBranch, ollama_messages: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    """
    Stream a single Ollama chat turn, optionally with tools.

    Args:
        branch (ChatBranch): Chat branch with model and request settings.
        ollama_messages (list[dict[str, Any]]): Prepared Ollama message history.

    Yields:
        dict[str, Any]: Content, thinking, or tool_calls chunks.
    """
    client = get_ollama_client()
    api_kwargs = get_api_kwargs(branch)
    data: dict[str, Any] = {
        "model": branch.selected_model,
        "messages": client.prepare_messages(
            ollama_messages, api_kwargs.get("system_prompt")
        ),
        "think": api_kwargs.get("think", False),
        "stream": True,
        "options": client.build_options(api_kwargs),
    }
    if api_kwargs.get("tools"):
        data["tools"] = api_kwargs["tools"]
    response = client.open_stream("chat", data, timeout=api_kwargs.get("timeout", 300))
    try:
        yield from client.iter_chat_stream(response)
    finally:
        response.close()


def iter_ollama_with_tools(
    branch: ChatBranch, ollama_messages: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    """
    Run a streaming agent loop with built-in tools.

    Yields content/thinking chunks, tool_call/tool_result events, tool_turn
    persistence markers, and a final event when the model stops calling tools.

    Args:
        branch (ChatBranch): Chat branch with tools enabled.
        ollama_messages (list[dict[str, Any]]): Prepared Ollama message history.

    Yields:
        dict[str, Any]: Agent-loop event dictionaries.
    """
    from ollama.tools import execute_tool, normalize_tool_arguments

    messages = list(ollama_messages)

    for _ in range(MAX_TOOL_ROUNDS):
        turn_content: list[str] = []
        turn_thinking: list[str] = []
        tool_calls: list[dict[str, Any]] = []

        for chunk in _stream_chat_turn(branch, messages):
            chunk_type = chunk.get("type")
            if chunk_type == "content":
                turn_content.append(chunk["text"])
                yield chunk
            elif chunk_type == "thinking":
                turn_thinking.append(chunk["text"])
                yield chunk
            elif chunk_type == "tool_calls":
                tool_calls = list(chunk.get("tool_calls") or [])

        content = "".join(turn_content)
        thinking = "".join(turn_thinking)

        if not tool_calls:
            yield {"type": "final", "content": content, "thinking": thinking}
            return

        results: list[dict[str, str]] = []
        for call in tool_calls:
            function = call.get("function") or {}
            name = function.get("name") or ""
            arguments = normalize_tool_arguments(function.get("arguments"))
            yield {"type": "tool_call", "name": name, "arguments": arguments}
            result = execute_tool(name, arguments)
            yield {"type": "tool_result", "name": name, "content": result}
            results.append({"name": name, "content": result})

        yield {
            "type": "tool_turn",
            "content": content,
            "thinking": thinking,
            "tool_calls": tool_calls,
            "results": results,
        }

        messages.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
        )
        for result in results:
            messages.append(
                {
                    "role": "tool",
                    "tool_name": result["name"],
                    "content": result["content"],
                }
            )

    yield {
        "type": "final",
        "content": "",
        "thinking": "",
        "error": "Reached maximum tool call rounds.",
    }


def collect_ollama_with_tools(
    branch: ChatBranch, ollama_messages: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    """
    Run a non-streaming agent loop with built-in tools.

    Args:
        branch (ChatBranch): Chat branch with tools enabled.
        ollama_messages (list[dict[str, Any]]): Prepared Ollama message history.

    Yields:
        dict[str, Any]: Agent-loop event dictionaries (batched content/thinking).
    """
    from ollama.tools import execute_tool, normalize_tool_arguments

    client = get_ollama_client()
    api_kwargs = get_api_kwargs(branch)
    messages = list(ollama_messages)

    for _ in range(MAX_TOOL_ROUNDS):
        result = client.chat(
            branch.selected_model,
            messages,
            stream=False,
            **api_kwargs,
        )
        message = result.get("message") or {}
        content = message.get("content") or ""
        thinking = message.get("thinking") or ""
        tool_calls = list(message.get("tool_calls") or [])

        if content:
            yield {"type": "content", "text": content}
        if thinking:
            yield {"type": "thinking", "text": thinking}

        if not tool_calls:
            yield {"type": "final", "content": content, "thinking": thinking}
            return

        results: list[dict[str, str]] = []
        for call in tool_calls:
            function = call.get("function") or {}
            name = function.get("name") or ""
            arguments = normalize_tool_arguments(function.get("arguments"))
            yield {"type": "tool_call", "name": name, "arguments": arguments}
            tool_result = execute_tool(name, arguments)
            yield {"type": "tool_result", "name": name, "content": tool_result}
            results.append({"name": name, "content": tool_result})

        yield {
            "type": "tool_turn",
            "content": content,
            "thinking": thinking,
            "tool_calls": tool_calls,
            "results": results,
        }

        messages.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
        )
        for tool_result in results:
            messages.append(
                {
                    "role": "tool",
                    "tool_name": tool_result["name"],
                    "content": tool_result["content"],
                }
            )

    yield {
        "type": "final",
        "content": "",
        "thinking": "",
        "error": "Reached maximum tool call rounds.",
    }


def iter_ollama_response(
    branch: ChatBranch, ollama_messages: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    """
    Stream normalized content and thinking chunks from Ollama.

    Args:
        branch (ChatBranch): Chat branch with model and request settings.
        ollama_messages (list[dict[str, Any]]): Prepared Ollama message history.

    Yields:
        dict[str, Any]: Chunk dictionaries with ``type`` and ``text`` keys.
    """
    if branch.tools_enabled:
        yield from iter_ollama_with_tools(branch, ollama_messages)
        return

    client = get_ollama_client()
    api_kwargs = get_api_kwargs(branch)
    if branch.request_type == ChatBranch.RequestType.CHAT:
        data = {
            "model": branch.selected_model,
            "messages": client.prepare_messages(
                ollama_messages, api_kwargs.get("system_prompt")
            ),
            "think": api_kwargs.get("think", False),
            "stream": True,
            "options": client.build_options(api_kwargs),
        }
        response = client.open_stream("chat", data, timeout=api_kwargs.get("timeout", 300))
        iterator = client.iter_chat_stream
    else:
        data = {
            "model": branch.selected_model,
            "prompt": client.messages_to_prompt(
                ollama_messages, api_kwargs.get("system_prompt")
            ),
            "think": api_kwargs.get("think", False),
            "stream": True,
            "options": client.build_options(api_kwargs),
        }
        response = client.open_stream(
            "generate", data, timeout=api_kwargs.get("timeout", 300)
        )
        iterator = client.iter_generate_stream
    try:
        yield from iterator(response)
    finally:
        response.close()


def collect_ollama_response(
    branch: ChatBranch, ollama_messages: list[dict[str, Any]]
) -> tuple[str, str]:
    """
    Collect a full non-streaming assistant reply from Ollama.

    Args:
        branch (ChatBranch): Chat branch with model and request settings.
        ollama_messages (list[dict[str, Any]]): Prepared Ollama message history.

    Returns:
        tuple[str, str]: Assistant content and thinking text.
    """
    client = get_ollama_client()
    api_kwargs = get_api_kwargs(branch)
    if branch.request_type == ChatBranch.RequestType.CHAT:
        result = client.chat(
            branch.selected_model,
            ollama_messages,
            stream=False,
            **api_kwargs,
        )
    else:
        result = client.generate_response(
            branch.selected_model,
            ollama_messages,
            stream=False,
            **api_kwargs,
        )
    message = result.get("message", {})
    return message.get("content", ""), message.get("thinking", "")
