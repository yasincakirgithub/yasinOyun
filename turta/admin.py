from django.contrib import admin

from .models import TurtaPlayer, TurtaRoom


@admin.register(TurtaRoom)
class TurtaRoomAdmin(admin.ModelAdmin):
    list_display = ('room_code', 'status', 'category', 'round_number', 'total_rounds', 'created_at')
    list_filter = ('status', 'category')
    search_fields = ('room_code',)


@admin.register(TurtaPlayer)
class TurtaPlayerAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'room', 'score', 'connected', 'joined_at')
    list_filter = ('connected',)
    search_fields = ('display_name', 'room__room_code')
