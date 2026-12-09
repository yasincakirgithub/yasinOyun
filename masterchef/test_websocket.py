"""WebSocket regression tests for Master Chef (in-memory channel layer).

The timer runs in a background task that writes to the database, so this test
needs a file-backed test database (shared-cache SQLite locks up on concurrent
writers). It skips itself on the default in-memory test DB; point
``DATABASES['default']['TEST']['NAME']`` at a file to run it, e.g. with a
settings module that sets ``DATABASES['default']['TEST'] = {'NAME': '/tmp/mc.sqlite3'}``.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from config.asgi import application

from . import services
from .ai import fallback_round
from .models import ChefRoom


async def wait_for_state(communicator, statuses, timeout=8):
    """Read messages until a state with one of ``statuses`` arrives."""
    while True:
        message = await communicator.receive_json_from(timeout=timeout)
        if message.get("type") == "error":
            raise AssertionError(f"consumer error: {message}")
        state = message.get("state") or {}
        if message.get("type") == "state" and state.get("status") in statuses:
            return state


@override_settings(NVIDIA_API_KEY="")
class MasterChefTimerWebSocketTests(TransactionTestCase):
    """The round must expire even when only the guest's socket is connected."""

    def setUp(self):
        if connection.vendor == 'sqlite' and connection.is_in_memory_db():
            self.skipTest(
                'Shared-cache SQLite cannot run concurrent write transactions; '
                'run this timer test on PostgreSQL (or a file-backed test DB).'
            )
        self.room, self.host, self.host_token = services.create_room("Ada", 60)
        self.room, self.guest, self.guest_token, _ = services.join_room(
            self.room.room_code, "Mert"
        )
        services.mark_connected(self.host.pk, True)
        services.mark_connected(self.guest.pk, True)

    def test_guest_socket_finalizes_the_round_at_the_deadline(self):
        room_code = self.room.room_code
        host_pk = self.host.pk
        guest_token = self.guest_token
        room_pk = self.room.pk

        async def scenario():
            guest = WebsocketCommunicator(
                application, f"/ws/masterchef/{room_code}/"
            )
            connected, _ = await guest.connect()
            self.assertTrue(connected)
            try:
                self.assertEqual(
                    (await guest.receive_json_from())["type"], "auth_required"
                )
                await guest.send_json_to(
                    {"type": "authenticate", "session_token": guest_token}
                )
                # Authenticates while WAITING, so the first timer pass ends.
                lobby = await wait_for_state(guest, {"WAITING"})
                self.assertEqual(lobby["you"]["label"], "B")

                await database_sync_to_async(services.start_game)(
                    room_code, host_pk
                )
                await database_sync_to_async(services.apply_round)(
                    room_code, fallback_round()
                )
                await database_sync_to_async(
                    ChefRoom.objects.filter(pk=room_pk).update
                )(deadline_at=timezone.now() + timedelta(seconds=1))
                # The host's state broadcast is what wakes the guest timer.
                await get_channel_layer().group_send(
                    f"masterchef_room_{room_code}", {"type": "state_changed"}
                )

                playing = await wait_for_state(guest, {"IN_PROGRESS"})
                self.assertEqual(len(playing["options"]), 12)

                finished = await wait_for_state(guest, {"FINISHED"}, timeout=10)
                self.assertIn(finished["result"]["winner"], ("A", "B", "TIE"))
                self.assertTrue(finished["result"]["true_ingredients"])
            finally:
                await guest.disconnect()

        asyncio.run(scenario())

    @patch('masterchef.services.AUTO_ADVANCE_SECONDS', 1)
    def test_next_round_starts_automatically_after_the_result(self):
        room_code = self.room.room_code
        host_pk = self.host.pk
        guest_token = self.guest_token
        room_pk = self.room.pk

        async def scenario():
            guest = WebsocketCommunicator(
                application, f"/ws/masterchef/{room_code}/"
            )
            connected, _ = await guest.connect()
            self.assertTrue(connected)
            try:
                self.assertEqual(
                    (await guest.receive_json_from())["type"], "auth_required"
                )
                await guest.send_json_to(
                    {"type": "authenticate", "session_token": guest_token}
                )
                await wait_for_state(guest, {"WAITING"})

                await database_sync_to_async(services.start_game)(
                    room_code, host_pk
                )
                await database_sync_to_async(services.apply_round)(
                    room_code, fallback_round()
                )
                await database_sync_to_async(
                    ChefRoom.objects.filter(pk=room_pk).update
                )(deadline_at=timezone.now() + timedelta(seconds=1))
                await get_channel_layer().group_send(
                    f"masterchef_room_{room_code}", {"type": "state_changed"}
                )

                await wait_for_state(guest, {"IN_PROGRESS"})
                finished = await wait_for_state(guest, {"FINISHED"}, timeout=10)
                self.assertLess(
                    finished["round_number"], finished["total_rounds"]
                )

                next_round = await wait_for_state(
                    guest, {"IN_PROGRESS"}, timeout=8
                )
                self.assertEqual(next_round["round_number"], 2)
            finally:
                await guest.disconnect()

        asyncio.run(scenario())
