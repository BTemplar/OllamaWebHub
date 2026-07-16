from django.contrib import admin

from .models import ChatBranch, ChatMessage, TeorPersona, TeorUserProfile


class ChatMessageInline(admin.TabularInline):
    model = ChatMessage
    extra = 0
    readonly_fields = ("timestamp",)
    fields = ("sender", "message", "think", "tool_name", "emotion_label", "image", "timestamp")


@admin.register(ChatBranch)
class ChatBranchAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "user",
        "selected_model",
        "request_type",
        "response_type",
        "multimodal",
        "tools_enabled",
        "temperature",
    )
    list_filter = ("request_type", "response_type", "multimodal", "think", "tools_enabled")
    search_fields = ("name", "user__username", "selected_model")
    inlines = [ChatMessageInline]


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ("chat_branch", "sender", "short_message", "emotion_label", "timestamp")
    list_filter = ("sender",)
    search_fields = ("message", "chat_branch__name")
    readonly_fields = ("timestamp",)

    @admin.display(description="Message")
    def short_message(self, obj):
        return obj.message[:80]


@admin.register(TeorUserProfile)
class TeorUserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "display_name", "age", "gender", "updated_at")
    search_fields = ("user__username", "display_name")


@admin.register(TeorPersona)
class TeorPersonaAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "user",
        "gender",
        "age",
        "teor_persona_id",
        "interlocutor_id",
        "trust",
        "affection",
        "created_at",
    )
    search_fields = ("name", "teor_persona_id", "interlocutor_id", "user__username")
    readonly_fields = ("teor_persona_id", "interlocutor_id", "created_at")
