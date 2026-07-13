from typing import Any, Optional

import requests
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import HttpRequest
from django.utils.dateparse import parse_datetime

from ollama.image_processor import (
    delete_branch_chat_images,
    delete_stored_chat_image,
)
from ollama.models import ChatBranch, ChatMessage, TeorPersona, TeorUserProfile
from ollama.teor_api import GENDER_CHOICES, GENDER_FEMALE, GENDER_MALE, get_teor_client

UI_MODE_SESSION_KEY = "ui_mode"
UI_MODE_OLLAMA = "ollama"
UI_MODE_TEOR = "teor"

TEOR_CONNECTION_ERROR = (
    "Не удалось подключиться к TEOR. Проверьте, что сервис запущен "
    "и TEOR_API_URL указан верно."
)
TEOR_PERSONA_CREATE_ERROR = "Не удалось создать персону в TEOR."
TEOR_INTERLOCUTOR_CONFLICT = (
    "Собеседник с таким именем помечен на удаление в TEOR. "
    "Выберите другое имя профиля или дождитесь физической очистки."
)
TEOR_CHAT_CLEAR_ERROR = "Не удалось очистить чат в TEOR."
TEOR_PERSONA_DELETE_ERROR = "Не удалось удалить персону в TEOR."


def get_ui_mode(request: HttpRequest) -> str:
    """Return the active UI mode, forcing Ollama when TEOR is disabled."""
    if not settings.TEOR_ENABLED:
        return UI_MODE_OLLAMA
    return request.session.get(UI_MODE_SESSION_KEY, UI_MODE_OLLAMA)


def gender_label(gender: Optional[int]) -> str:
    """Return the Russian label for a TEOR gender code."""
    if gender is None:
        return ""
    return dict(GENDER_CHOICES).get(gender, "")


def parse_gender(value: Any) -> int:
    """
    Parse and validate a TEOR gender code from form/API input.

    Args:
        value: Raw gender value.

    Returns:
        int: ``0`` (female) or ``1`` (male).

    Raises:
        ValueError: If the value is missing or invalid.
    """
    if value is None or value == "":
        raise ValueError("Gender is required")
    try:
        gender = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Gender must be 0 (female) or 1 (male)") from exc
    if gender not in (GENDER_FEMALE, GENDER_MALE):
        raise ValueError("Gender must be 0 (female) or 1 (male)")
    return gender


def get_or_create_teor_profile(user: User) -> TeorUserProfile:
    """
    Return the user's TEOR interlocutor profile, creating an empty shell if needed.

    Args:
        user (User): Authenticated user.

    Returns:
        TeorUserProfile: Profile row for the user.
    """
    profile, _ = TeorUserProfile.objects.get_or_create(
        user=user,
        defaults={
            "display_name": user.username,
            "age": 25,
            "description": "",
        },
    )
    return profile


def profile_is_complete(profile: TeorUserProfile) -> bool:
    """Return whether the profile has the minimum fields for TEOR registration."""
    return bool(
        profile.display_name.strip()
        and profile.age
        and profile.gender in (GENDER_FEMALE, GENDER_MALE)
    )


def save_teor_profile(
    user: User,
    display_name: str,
    age: int,
    gender: int,
    description: str,
) -> TeorUserProfile:
    """
    Persist the user's TEOR interlocutor profile in OWH and sync linked TEOR rows.

    Args:
        user (User): Authenticated user.
        display_name (str): Interlocutor display name.
        age (int): Interlocutor age.
        gender (int): ``0`` or ``1``.
        description (str): Short relationship/profile description.

    Returns:
        TeorUserProfile: Saved profile instance.
    """
    profile, _ = TeorUserProfile.objects.update_or_create(
        user=user,
        defaults={
            "display_name": display_name.strip(),
            "age": age,
            "gender": gender,
            "description": description.strip(),
        },
    )
    _sync_profile_to_linked_interlocutors(user, profile)
    return profile


def _sync_profile_to_linked_interlocutors(
    user: User, profile: TeorUserProfile
) -> None:
    """PATCH TEOR interlocutors already linked to the user's personas."""
    client = get_teor_client()
    personas = TeorPersona.objects.filter(
        user=user, interlocutor_id__isnull=False
    ).exclude(interlocutor_id="")
    for persona in personas:
        try:
            client.patch_interlocutor(
                persona.teor_persona_id,
                persona.interlocutor_id,
                name=profile.display_name,
                age=profile.age,
                gender=profile.gender,
                description=profile.description or None,
            )
        except requests.exceptions.RequestException:
            # Local profile is still saved; TEOR sync can retry on next chat.
            continue
        branch = persona.chat_branch
        branch.teor_interlocutor_name = profile.display_name
        branch.teor_interlocutor_age = profile.age
        branch.teor_interlocutor_gender = profile.gender
        branch.teor_interlocutor_description = profile.description
        branch.save(
            update_fields=[
                "teor_interlocutor_name",
                "teor_interlocutor_age",
                "teor_interlocutor_gender",
                "teor_interlocutor_description",
            ]
        )


def create_teor_persona(
    user: User,
    name: str,
    age: int,
    gender: int,
    description: str,
    image_bytes: Optional[bytes] = None,
    image_name: str = "avatar.png",
) -> TeorPersona:
    """
    Create a TEOR Persona via API and store it locally with a chat branch.

    Args:
        user (User): Persona owner.
        name (str): Persona name.
        age (int): Persona age.
        gender (int): ``0`` or ``1``.
        description (str): Persona description for OCEAN extraction.
        image_bytes (Optional[bytes]): Optional avatar image bytes.
        image_name (str): Filename used when saving the avatar.

    Returns:
        TeorPersona: Newly created local persona record.
    """
    payload = get_teor_client().create_persona(name, age, gender, description)
    teor_persona_id = payload["persona_id"]
    ocean = payload.get("ocean") or {}

    with transaction.atomic():
        branch = ChatBranch.objects.create(
            user=user,
            name=name,
            description=description[:90] if description else None,
            engine=ChatBranch.Engine.TEOR,
            request_type=ChatBranch.RequestType.CHAT,
            response_type=ChatBranch.ResponseType.ONETIME,
            teor_persona_id=teor_persona_id,
            teor_persona_name=payload.get("name", name),
            teor_persona_age=payload.get("age", age),
            teor_persona_gender=payload.get("gender", gender),
            teor_persona_description=payload.get("description", description),
        )
        persona = TeorPersona.objects.create(
            user=user,
            teor_persona_id=teor_persona_id,
            name=payload.get("name", name),
            age=payload.get("age", age),
            gender=payload.get("gender", gender),
            description=payload.get("description", description),
            chat_branch=branch,
            ocean_openness=ocean.get("openness"),
            ocean_conscientiousness=ocean.get("conscientiousness"),
            ocean_extraversion=ocean.get("extraversion"),
            ocean_agreeableness=ocean.get("agreeableness"),
            ocean_neuroticism=ocean.get("neuroticism"),
        )
        if image_bytes:
            persona.image.save(image_name, ContentFile(image_bytes), save=True)

    return persona


def update_teor_persona_avatar(
    persona: TeorPersona,
    image_bytes: bytes,
    image_name: str = "avatar.png",
) -> TeorPersona:
    """
    Replace a persona's local avatar image.

    Args:
        persona (TeorPersona): Persona to update.
        image_bytes (bytes): Validated avatar image bytes.
        image_name (str): Filename used when saving the avatar.

    Returns:
        TeorPersona: Updated persona instance.
    """
    old_name = persona.image.name if persona.image else ""
    persona.image.save(image_name, ContentFile(image_bytes), save=True)
    if old_name and old_name != persona.image.name:
        delete_stored_chat_image(old_name)
    return persona


def ensure_teor_interlocutor(persona: TeorPersona, profile: TeorUserProfile) -> str:
    """
    Register the user's interlocutor for a persona and persist the TEOR UUID.

    Args:
        persona (TeorPersona): Local persona record.
        profile (TeorUserProfile): User interlocutor profile.

    Returns:
        str: TEOR interlocutor UUID.

    Raises:
        ValueError: If the profile lacks required fields or TEOR returns 409.
    """
    if persona.interlocutor_id:
        return persona.interlocutor_id

    if not profile_is_complete(profile):
        raise ValueError("Complete your TEOR profile before chatting")

    try:
        payload = get_teor_client().register_interlocutor(
            persona.teor_persona_id,
            profile.display_name,
            gender=profile.gender,
            age=profile.age,
            description=profile.description or None,
        )
    except requests.exceptions.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 409:
            raise ValueError(TEOR_INTERLOCUTOR_CONFLICT) from exc
        raise

    interlocutor_id = payload["interlocutor_id"]
    persona.interlocutor_id = interlocutor_id
    persona.save(update_fields=["interlocutor_id"])

    branch = persona.chat_branch
    branch.teor_interlocutor_id = interlocutor_id
    branch.teor_interlocutor_name = payload.get(
        "interlocutor_name", profile.display_name
    )
    branch.teor_interlocutor_age = payload.get("age", profile.age)
    branch.teor_interlocutor_gender = payload.get("gender", profile.gender)
    branch.teor_interlocutor_description = profile.description
    branch.save(
        update_fields=[
            "teor_interlocutor_id",
            "teor_interlocutor_name",
            "teor_interlocutor_age",
            "teor_interlocutor_gender",
            "teor_interlocutor_description",
        ]
    )
    return interlocutor_id


def apply_chat_personality(
    persona: TeorPersona,
    personality: Optional[dict[str, Any]],
    emotion: Optional[str] = None,
    amygdala_state: Optional[str] = None,
) -> None:
    """
    Cache OCEAN / emotion fields from a TEOR ``POST /chat`` response.

    Args:
        persona (TeorPersona): Local persona to update.
        personality (Optional[dict[str, Any]]): OCEAN traits from TEOR.
        emotion (Optional[str]): Emotion label from TEOR.
        amygdala_state (Optional[str]): Amygdala state text from TEOR.
    """
    update_fields: list[str] = []
    if personality:
        mapping = {
            "ocean_openness": "openness",
            "ocean_conscientiousness": "conscientiousness",
            "ocean_extraversion": "extraversion",
            "ocean_agreeableness": "agreeableness",
            "ocean_neuroticism": "neuroticism",
        }
        for attr, key in mapping.items():
            if key in personality and personality[key] is not None:
                setattr(persona, attr, personality[key])
                update_fields.append(attr)
    if emotion is not None:
        persona.last_emotion = emotion or ""
        update_fields.append("last_emotion")
    if amygdala_state is not None:
        persona.last_amygdala_state = amygdala_state or ""
        update_fields.append("last_amygdala_state")
    if update_fields:
        persona.save(update_fields=update_fields)


def refresh_relationship_state(persona: TeorPersona) -> dict[str, Any]:
    """
    Fetch interlocutor state from TEOR and cache trust/affection/summary.

    Args:
        persona (TeorPersona): Local persona with a linked interlocutor.

    Returns:
        dict[str, Any]: TEOR interlocutor payload (empty if unavailable).
    """
    if not persona.interlocutor_id:
        return {}
    try:
        payload = get_teor_client().get_interlocutor(
            persona.teor_persona_id,
            persona.interlocutor_id,
        )
    except requests.exceptions.RequestException:
        return {}

    persona.trust = payload.get("trust")
    persona.affection = payload.get("affection")
    summary = payload.get("relationship_summary")
    persona.relationship_summary = summary or ""
    persona.save(
        update_fields=["trust", "affection", "relationship_summary"]
    )
    return payload


def clear_teor_chat(persona: TeorPersona) -> None:
    """
    Delete TEOR-side chat traces and local messages for the persona branch.

    Args:
        persona (TeorPersona): Persona whose chat should be cleared.

    Raises:
        requests.exceptions.RequestException: If TEOR delete fails.
    """
    if persona.interlocutor_id:
        get_teor_client().delete_chat(
            persona.teor_persona_id,
            persona.interlocutor_id,
        )
    branch = persona.chat_branch
    delete_branch_chat_images(branch.id)
    branch.messages.all().delete()
    persona.last_emotion = ""
    persona.last_amygdala_state = ""
    persona.save(update_fields=["last_emotion", "last_amygdala_state"])


def soft_delete_teor_persona(persona: TeorPersona) -> None:
    """
    Soft-delete the persona in TEOR and remove the local OWH records.

    Args:
        persona (TeorPersona): Persona to delete.

    Raises:
        requests.exceptions.RequestException: If TEOR delete fails.
    """
    get_teor_client().delete_persona(persona.teor_persona_id)
    branch = persona.chat_branch
    branch_id = branch.id
    avatar_name = persona.image.name if persona.image else ""
    # Deleting the branch cascades to TeorPersona via the OneToOne FK.
    branch.delete()
    delete_branch_chat_images(branch_id)
    if avatar_name:
        delete_stored_chat_image(avatar_name)


def sync_teor_history(persona: TeorPersona, page_size: int = 500) -> int:
    """
    Import TEOR chat history into an empty local branch.

    Only runs when the local branch has no messages and an interlocutor is linked.

    Args:
        persona (TeorPersona): Persona to sync.
        page_size (int): TEOR page size (max 500).

    Returns:
        int: Number of messages imported.
    """
    branch = persona.chat_branch
    if branch.messages.exists() or not persona.interlocutor_id:
        return 0

    client = get_teor_client()
    offset = 0
    imported = 0
    to_create: list[ChatMessage] = []

    while True:
        try:
            payload = client.get_chat_history(
                persona.teor_persona_id,
                persona.interlocutor_id,
                limit=page_size,
                offset=offset,
            )
        except requests.exceptions.RequestException:
            break

        remote_messages = payload.get("messages") or []
        if not remote_messages:
            break

        for item in remote_messages:
            role = item.get("role")
            content = (item.get("content") or "").strip()
            if not content:
                continue
            if role == "interlocutor":
                sender = ChatMessage.Sender.USER
            elif role == "persona":
                sender = ChatMessage.Sender.ASSISTANT
            else:
                continue

            msg = ChatMessage(
                chat_branch=branch,
                sender=sender,
                message=content,
                emotion_label=(item.get("emotion_label") or "")
                if sender == ChatMessage.Sender.ASSISTANT
                else "",
            )
            ts = item.get("timestamp")
            if ts:
                parsed = parse_datetime(ts)
                if parsed is not None:
                    msg.timestamp = parsed
            to_create.append(msg)
            imported += 1

        total = payload.get("total")
        offset += len(remote_messages)
        if total is not None and offset >= total:
            break
        if len(remote_messages) < page_size:
            break

    if to_create:
        ChatMessage.objects.bulk_create(to_create)
        # Preserve remote ordering when auto_now_add would ignore custom timestamps
        # by updating timestamps individually if set on instances after bulk_create.
        for msg in to_create:
            if getattr(msg, "timestamp", None) and msg.pk:
                ChatMessage.objects.filter(pk=msg.pk).update(timestamp=msg.timestamp)

    return imported


def parse_profile_post(post: Any) -> tuple[str, int, int, str]:
    """
    Parse TEOR profile fields from POST data.

    Args:
        post: Request POST mapping.

    Returns:
        tuple[str, int, int, str]: Display name, age, gender, and description.

    Raises:
        ValueError: If validation fails.
    """
    display_name = post.get("display_name", "").strip()
    if not display_name:
        raise ValueError("Name is required")
    if len(display_name) > 100:
        raise ValueError("Name must be at most 100 characters")

    try:
        age = int(post.get("age", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("Age is required") from exc
    if age < 1 or age > 150:
        raise ValueError("Age must be between 1 and 150")

    gender = parse_gender(post.get("gender"))

    description = post.get("description", "").strip()
    if len(description) > 2000:
        raise ValueError("Description must be at most 2000 characters")

    return display_name, age, gender, description


def parse_persona_post(post: Any) -> tuple[str, int, int, str]:
    """
    Parse TEOR persona creation fields from POST data.

    Args:
        post: Request POST mapping.

    Returns:
        tuple[str, int, int, str]: Name, age, gender, and description.

    Raises:
        ValueError: If validation fails.
    """
    name = post.get("name", "").strip()
    if not name:
        raise ValueError("Persona name is required")
    if len(name) > 100:
        raise ValueError("Persona name must be at most 100 characters")

    try:
        age = int(post.get("age", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError("Persona age is required") from exc
    if age < 1 or age > 150:
        raise ValueError("Persona age must be between 1 and 150")

    gender = parse_gender(post.get("gender"))

    description = post.get("description", "").strip()
    if not description:
        raise ValueError("Persona description is required")
    if len(description) > 2000:
        raise ValueError("Persona description must be at most 2000 characters")

    return name, age, gender, description
