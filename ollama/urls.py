from django.urls import path
from . import views

urlpatterns = [
    path('', views.chat_view, name='chat_home'),
    path('chat/new/', views.create_chat, name='chat_create'),
    path('chat/<int:branch_id>/', views.chat_view, name='chat_detail'),
    path('chat/<int:branch_id>/stream/', views.stream_message, name='chat_stream'),
    path('chat/<int:branch_id>/edit/', views.edit_chat, name='chat_edit'),
    path('chat/<int:branch_id>/delete/', views.delete_chat, name='chat_delete'),
    path('branch/<int:branch_id>/delete-messages/', views.delete_all_messages, name='delete_all_messages'),
    path('teor/', views.chat_view, name='teor_home'),
    path('teor/mode/', views.set_ui_mode, name='set_ui_mode'),
    path('teor/profile/', views.save_teor_profile_view, name='teor_profile_save'),
    path('teor/persona/new/', views.create_teor_persona_view, name='teor_persona_create'),
    path('teor/persona/<int:persona_id>/', views.chat_view, name='teor_persona_detail'),
    path(
        'teor/persona/<int:persona_id>/avatar/',
        views.update_teor_persona_avatar_view,
        name='teor_persona_avatar',
    ),
    path(
        'teor/persona/<int:persona_id>/delete/',
        views.delete_teor_persona_view,
        name='teor_persona_delete',
    ),
]