from django.urls import path

from . import consumers

websocket_urlpatterns = [
    path(
        'ws/turta/<str:room_code>/',
        consumers.GameConsumer.as_asgi(),
    ),
]
