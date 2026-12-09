from django.urls import path

from . import views

app_name = 'masterchef'

urlpatterns = [
    path('', views.home, name='home'),
    path('api/rooms/', views.api_create_room, name='api_create_room'),
    path('api/rooms/join/', views.api_join_room, name='api_join_room'),
    path('api/rooms/<str:room_code>/state/', views.api_state, name='api_state'),
    path('api/rooms/<str:room_code>/settings/', views.api_set_settings, name='api_set_settings'),
    path('room/<str:room_code>/', views.game_room, name='game_room'),
]
