from django.contrib import admin

from .models import ChefPlayer, ChefRoom


class ChefPlayerInline(admin.TabularInline):
    model = ChefPlayer
    extra = 0
    readonly_fields = ('joined_at', 'last_seen_at')


@admin.register(ChefRoom)
class ChefRoomAdmin(admin.ModelAdmin):
    list_display = ('room_code', 'status', 'dish_name', 'round_number', 'created_at')
    list_filter = ('status',)
    search_fields = ('room_code', 'dish_name')
    inlines = (ChefPlayerInline,)


@admin.register(ChefPlayer)
class ChefPlayerAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'room', 'score', 'submitted', 'connected')
    list_filter = ('submitted', 'connected')
    search_fields = ('display_name', 'room__room_code')
