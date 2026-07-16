from django.contrib.auth.models import User
from django.db import models

from ollama.image_processor import chat_message_image_path, teor_persona_image_path
from ollama.teor_api import GENDER_CHOICES, GENDER_FEMALE


class ChatBranch(models.Model):
    """A user-owned chat thread with model and generation settings."""

    class Engine(models.TextChoices):
        OLLAMA = "OL", "Ollama"
        TEOR = "TE", "TEOR"

    class RequestType(models.TextChoices):
        RESPONSE = "RP", "Response"
        CHAT = "CH", "Chat"

    class ResponseType(models.TextChoices):
        STREAM = "ST", "Stream"
        ONETIME = "OT", "One-Time"

    name = models.CharField(max_length=90)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    description = models.TextField(blank=True, null=True)
    prompt = models.TextField(blank=True, null=True)
    request_type = models.CharField(
        max_length=2,
        choices=RequestType.choices,
        default=RequestType.CHAT,
    )
    response_type = models.CharField(
        max_length=2,
        choices=ResponseType.choices,
        default=ResponseType.STREAM,
    )
    selected_model = models.CharField(max_length=90, default="llama3:latest")
    temperature = models.FloatField(default=0.7)
    multimodal = models.BooleanField(default=False)
    think = models.BooleanField(default=False)
    reasoning = models.BooleanField(default=False)
    tools_enabled = models.BooleanField(default=False)
    num_ctx = models.IntegerField(default=2048)
    engine = models.CharField(
        max_length=2,
        choices=Engine.choices,
        default=Engine.OLLAMA,
    )
    teor_persona_id = models.CharField(max_length=64, blank=True, null=True)
    teor_persona_name = models.CharField(max_length=100, blank=True, default="")
    teor_persona_age = models.PositiveSmallIntegerField(default=24)
    teor_persona_gender = models.PositiveSmallIntegerField(
        choices=GENDER_CHOICES,
        blank=True,
        null=True,
    )
    teor_persona_description = models.TextField(blank=True, default="")
    teor_interlocutor_id = models.CharField(max_length=64, blank=True, null=True)
    teor_interlocutor_name = models.CharField(max_length=100, blank=True, default="")
    teor_interlocutor_age = models.PositiveSmallIntegerField(blank=True, null=True)
    teor_interlocutor_gender = models.PositiveSmallIntegerField(
        choices=GENDER_CHOICES,
        blank=True,
        null=True,
    )
    teor_interlocutor_description = models.TextField(blank=True, default="")

    @property
    def is_teor(self) -> bool:
        """Return whether this branch is backed by TEOR."""
        return self.engine == self.Engine.TEOR

    class Meta:
        ordering = ["-id"]

    def __str__(self) -> str:
        """Return the chat branch display name."""
        return self.name


class ChatMessage(models.Model):
    """A single message within a chat branch."""

    class Sender(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"
        SYSTEM = "system", "System"
        TOOL = "tool", "Tool"

    chat_branch = models.ForeignKey(
        ChatBranch, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.CharField(max_length=9, choices=Sender.choices)
    message = models.TextField()
    prompt = models.TextField(blank=True, null=True)
    think = models.TextField(blank=True, default="")
    tool_calls = models.JSONField(default=list, blank=True)
    tool_name = models.CharField(max_length=128, blank=True, default="")
    image = models.ImageField(
        upload_to=chat_message_image_path,
        blank=True,
        null=True,
    )
    emotion_label = models.CharField(max_length=64, blank=True, default="")
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["timestamp"]
        indexes = [
            models.Index(fields=["chat_branch", "timestamp"]),
        ]

    def __str__(self) -> str:
        """Return a short description of the message context."""
        return f"Message in {self.chat_branch.name} at {self.timestamp}"


class TeorUserProfile(models.Model):
    """OWH-stored profile used when registering the user as a TEOR interlocutor."""

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="teor_profile"
    )
    display_name = models.CharField(max_length=100)
    age = models.PositiveSmallIntegerField()
    gender = models.PositiveSmallIntegerField(
        choices=GENDER_CHOICES,
        blank=True,
        null=True,
    )
    description = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"TEOR profile for {self.user.username}"


class TeorPersona(models.Model):
    """A TEOR Persona owned by a user, with local avatar and interlocutor UUID."""

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="teor_personas"
    )
    teor_persona_id = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=100)
    age = models.PositiveSmallIntegerField(default=24)
    gender = models.PositiveSmallIntegerField(
        choices=GENDER_CHOICES,
        default=GENDER_FEMALE,
    )
    description = models.TextField()
    image = models.ImageField(
        upload_to=teor_persona_image_path,
        blank=True,
        null=True,
    )
    interlocutor_id = models.CharField(max_length=64, blank=True, null=True)
    chat_branch = models.OneToOneField(
        ChatBranch,
        on_delete=models.CASCADE,
        related_name="teor_persona",
    )
    # Cached TEOR state (updated after chat / interlocutor fetch)
    ocean_openness = models.FloatField(blank=True, null=True)
    ocean_conscientiousness = models.FloatField(blank=True, null=True)
    ocean_extraversion = models.FloatField(blank=True, null=True)
    ocean_agreeableness = models.FloatField(blank=True, null=True)
    ocean_neuroticism = models.FloatField(blank=True, null=True)
    last_emotion = models.CharField(max_length=64, blank=True, default="")
    last_amygdala_state = models.TextField(blank=True, default="")
    trust = models.FloatField(blank=True, null=True)
    affection = models.FloatField(blank=True, null=True)
    relationship_summary = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.name

    @property
    def gender_label(self) -> str:
        """Return the Russian gender label for display."""
        return dict(GENDER_CHOICES).get(self.gender, "")

    @property
    def has_ocean(self) -> bool:
        """Return whether any OCEAN trait is cached."""
        return any(
            value is not None
            for value in (
                self.ocean_openness,
                self.ocean_conscientiousness,
                self.ocean_extraversion,
                self.ocean_agreeableness,
                self.ocean_neuroticism,
            )
        )
