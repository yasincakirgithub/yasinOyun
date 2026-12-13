"""WebSocket regression test for Turta (in-memory channel layer).

Like the Master Chef timer test this needs a file-backed test database;
shared-cache in-memory SQLite locks up when the consumer writes from a
worker thread. It skips itself on the default in-memory test DB.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from channels.testing import WebsocketCommunicator
from django.db import connection
from django.test import TransactionTestCase, override_settings

from config.asgi import application

from . import services
from .ai import fallback_question


async def wait_for_state(communicator, statuses, timeout=8):
    """Read messages until a state with one of ``statuses`` arrives."""
    while True:
        message = await communicator.receive_json_from(timeout=timeout)
        if message.get('type') == 'error':
            raise AssertionError('consumer error: %s' % message)
        state = message.get('state') or {}
        if message.get('type') == 'state' and state.get('status') in statuses:
            return state


@override_settings(TURTA_API_KEY='', NVIDIA_API_KEY='')
class TurtaWebSocketTests(TransactionTestCase):
    def setUp(self):
        if connection.vendor == 'sqlite' and connection.is_in_memory_db():
            self.skipTest(
                'Shared-cache SQLite cannot run concurrent write transactions; '
                'run this test on PostgreSQL (or a file-backed test DB).'
            )
        self.room, self.host, self.host_token = services.create_room(
            'Ada', 'tarih', 3, 60, 45
        )
        self.room, self.guest, self.guest_token, _ = services.join_room(
            self.room.room_code, 'Mert'
        )
        services.mark_connected(self.host.pk, True)
        services.mark_connected(self.guest.pk, True)
        self.question = fallback_question('tarih')

    def test_full_round_over_two_sockets(self):
        room_code = self.room.room_code
        host_token = self.host_token
        guest_token = self.guest_token
        question = self.question

        async def scenario():
            host = WebsocketCommunicator(application, f'/ws/turta/{room_code}/')
            connected, _ = await host.connect()
            self.assertTrue(connected)
            guest = None
            try:
                self.assertEqual(
                    (await host.receive_json_from())['type'], 'auth_required'
                )
                await host.send_json_to({
                    'type': 'authenticate', 'session_token': host_token,
                })
                lobby = await wait_for_state(host, {'WAITING'})
                self.assertTrue(lobby['can_start'])

                await host.send_json_to({'type': 'start_game'})
                writing = await wait_for_state(host, {'WRITING'})
                self.assertEqual(writing['question']['text'], question['question'])
                self.assertNotIn('answer', writing['question'])

                guest = WebsocketCommunicator(
                    application, f'/ws/turta/{room_code}/'
                )
                connected, _ = await guest.connect()
                self.assertTrue(connected)
                self.assertEqual(
                    (await guest.receive_json_from())['type'], 'auth_required'
                )
                await guest.send_json_to({
                    'type': 'authenticate', 'session_token': guest_token,
                })
                await wait_for_state(guest, {'WRITING'})

                await host.send_json_to({
                    'type': 'submit_bluff', 'text': 'Ankara',
                })
                await guest.send_json_to({
                    'type': 'submit_bluff', 'text': 'İzmir',
                })

                picking = await wait_for_state(host, {'PICKING'})
                guest_picking = await wait_for_state(guest, {'PICKING'})
                host_texts = [option['text'] for option in picking['options']]
                guest_texts = [
                    option['text'] for option in guest_picking['options']
                ]
                self.assertIn(question['answer'], host_texts)
                self.assertNotIn('Ankara', host_texts)
                self.assertIn('Ankara', guest_texts)
                self.assertNotIn('İzmir', guest_texts)
                self.assertNotIn('answer', picking['question'])

                truth_id = next(
                    option['id'] for option in picking['options']
                    if option['text'] == question['answer']
                )
                host_bluff_id = next(
                    option['id'] for option in guest_picking['options']
                    if option['text'] == 'Ankara'
                )
                await host.send_json_to({
                    'type': 'submit_pick', 'option_id': truth_id,
                })
                await guest.send_json_to({
                    'type': 'submit_pick', 'option_id': host_bluff_id,
                })

                reveal = await wait_for_state(host, {'REVEAL'})
                self.assertEqual(
                    reveal['result']['true_answer'], question['answer']
                )
                rows = {
                    row['name']: row for row in reveal['result']['players']
                }
                self.assertEqual(rows['Ada']['round_points'], 3)
                self.assertTrue(rows['Ada']['correct_pick'])
                self.assertEqual(rows['Ada']['fooled_count'], 1)
                self.assertEqual(rows['Mert']['round_points'], 0)
            finally:
                await host.disconnect()
                if guest is not None:
                    await guest.disconnect()

        with patch(
            'turta.consumers.generate_question', return_value=question
        ):
            asyncio.run(scenario())
