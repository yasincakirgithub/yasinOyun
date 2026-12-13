"""Room-flow tests for Turta (no network: the AI is never called)."""

from __future__ import annotations

import json
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import services
from .ai import fallback_question
from .models import TurtaPlayer, TurtaRoom
from .utils import ApiError


@override_settings(TURTA_API_KEY='', NVIDIA_API_KEY='')
class TurtaRoomFlowTests(TestCase):
    def setUp(self):
        self.room, self.host, self.host_token = services.create_room(
            'Ada', 'tarih', 3, 90, 45
        )
        self.room, self.guest, self.guest_token, rejoined = services.join_room(
            self.room.room_code, 'Mert'
        )
        self.assertFalse(rejoined)
        services.mark_connected(self.host.pk, True)
        services.mark_connected(self.guest.pk, True)

    def _start(self):
        services.start_game(self.room.room_code, self.host.pk)
        question = fallback_question('tarih')
        services.apply_question(self.room.room_code, question)
        room = TurtaRoom.objects.get(pk=self.room.pk)
        return room, question

    # ------------------------------------------------------------------
    # Lobby
    # ------------------------------------------------------------------

    def test_lobby_state(self):
        state = services.state_for(self.room.room_code, self.host_token)
        self.assertEqual(state['status'], 'WAITING')
        self.assertEqual(len(state['players']), 2)
        self.assertEqual(state['you']['name'], 'Ada')
        self.assertEqual(state['category'], 'tarih')
        self.assertEqual(state['total_rounds'], 3)
        self.assertTrue(state['can_start'])
        self.assertEqual(state['options'], [])
        self.assertIsNone(state['question'])

    def test_duplicate_name_needs_the_original_token(self):
        with self.assertRaises(ApiError) as caught:
            services.join_room(self.room.room_code, 'Ada')
        self.assertEqual(caught.exception.code, 'name_taken')

        room, player, token, rejoined = services.join_room(
            self.room.room_code, 'Ada', self.host_token
        )
        self.assertTrue(rejoined)
        self.assertEqual(player.pk, self.host.pk)
        self.assertEqual(token, self.host_token)

    def test_start_requires_every_player_connected(self):
        services.mark_connected(self.guest.pk, False)
        with self.assertRaises(ApiError) as caught:
            services.start_game(self.room.room_code, self.host.pk)
        self.assertEqual(caught.exception.code, 'player_disconnected')

    def test_settings_are_host_only(self):
        with self.assertRaises(ApiError) as caught:
            services.set_settings(
                self.room.room_code, self.guest.pk, category='bilim'
            )
        self.assertEqual(caught.exception.code, 'not_host')

        room = services.set_settings(
            self.room.room_code, self.host.pk, category='bilim', total_rounds=5
        )
        self.assertEqual(room.category, 'bilim')
        self.assertEqual(room.total_rounds, 5)

    # ------------------------------------------------------------------
    # Round flow
    # ------------------------------------------------------------------

    def test_question_is_hidden_until_reveal(self):
        room, question = self._start()
        host_state = services.state_for(self.room.room_code, self.host_token)

        self.assertEqual(host_state['status'], 'WRITING')
        self.assertEqual(host_state['question']['text'], question['question'])
        self.assertNotIn('answer', host_state['question'])
        self.assertEqual(host_state['options'], [])
        self.assertIsNone(host_state['result'])

    def test_full_round_scores_truth_and_bluffs(self):
        room, question = self._start()
        services.submit_bluff(self.room.room_code, self.host.pk, 'Ankara')
        services.submit_bluff(self.room.room_code, self.guest.pk, 'İzmir')
        self.assertTrue(services.all_bluffs_submitted(self.room.room_code))

        services.begin_picking(self.room.room_code)
        host_state = services.state_for(self.room.room_code, self.host_token)
        guest_state = services.state_for(self.room.room_code, self.guest_token)

        self.assertEqual(host_state['status'], 'PICKING')
        self.assertNotIn('answer', host_state['question'])
        self.assertIsNone(host_state['result'])

        host_texts = [option['text'] for option in host_state['options']]
        guest_texts = [option['text'] for option in guest_state['options']]
        # A player never sees their own bluff in the options.
        self.assertNotIn('Ankara', host_texts)
        self.assertNotIn('İzmir', guest_texts)
        self.assertIn(question['answer'], host_texts)

        truth_id = next(
            option['id'] for option in host_state['options']
            if option['text'] == question['answer']
        )
        guest_bluff_id = next(
            option['id'] for option in host_state['options']
            if option['text'] == 'İzmir'
        )
        services.submit_pick(self.room.room_code, self.host.pk, guest_bluff_id)
        services.submit_pick(self.room.room_code, self.guest.pk, truth_id)
        self.assertTrue(services.all_picks_in(self.room.room_code))

        room, result = services.reveal_round(self.room.room_code)
        self.assertEqual(room.status, 'REVEAL')
        self.assertEqual(result['true_answer'], question['answer'])
        players = {row['name']: row for row in result['players']}
        # Host fell for the bluff: no point for the truth, 2 for the author.
        self.assertEqual(players['Ada']['round_points'], 0)
        self.assertFalse(players['Ada']['correct_pick'])
        self.assertEqual(players['Mert']['round_points'], 3)
        self.assertTrue(players['Mert']['correct_pick'])
        self.assertEqual(players['Mert']['fooled_count'], 1)

        reveal_state = services.state_for(self.room.room_code, self.guest_token)
        self.assertIn('answer', reveal_state['question'])
        self.assertEqual(reveal_state['you']['score'], 3)

    def test_cannot_submit_truth_or_duplicate_bluff(self):
        self._start()
        answer = TurtaRoom.objects.get(pk=self.room.pk).question['answer']
        with self.assertRaises(ApiError) as caught:
            services.submit_bluff(self.room.room_code, self.host.pk, answer)
        self.assertEqual(caught.exception.code, 'answer_is_truth')

        services.submit_bluff(self.room.room_code, self.host.pk, 'Ankara')
        with self.assertRaises(ApiError) as caught:
            services.submit_bluff(self.room.room_code, self.guest.pk, 'ankara')
        self.assertEqual(caught.exception.code, 'duplicate_answer')

    def test_cannot_pick_own_bluff(self):
        self._start()
        services.submit_bluff(self.room.room_code, self.host.pk, 'Ankara')
        services.submit_bluff(self.room.room_code, self.guest.pk, 'İzmir')
        services.begin_picking(self.room.room_code)
        guest_state = services.state_for(self.room.room_code, self.guest_token)
        own_id = next(
            option['id'] for option in TurtaRoom.objects.get(
                pk=self.room.pk
            ).options
            if option.get('author_id') == str(self.guest.pk)
        )
        with self.assertRaises(ApiError) as caught:
            services.submit_pick(self.room.room_code, self.guest.pk, own_id)
        self.assertEqual(caught.exception.code, 'own_bluff')
        self.assertTrue(guest_state['options'])

    def test_reveal_advances_to_the_next_round(self):
        self._start()
        services.submit_bluff(self.room.room_code, self.host.pk, 'Ankara')
        services.submit_bluff(self.room.room_code, self.guest.pk, 'İzmir')
        services.begin_picking(self.room.room_code)
        services.reveal_round(self.room.room_code)

        TurtaRoom.objects.filter(pk=self.room.pk).update(
            finished_at=timezone.now() - timedelta(seconds=30)
        )
        self.assertEqual(
            services.auto_advance_reveal(self.room.room_code), 'generate'
        )
        room = TurtaRoom.objects.get(pk=self.room.pk)
        self.assertEqual(room.status, 'GENERATING')
        self.assertEqual(room.round_number, 2)
        self.assertEqual(room.options, [])

        services.apply_fallback_question(self.room.room_code)
        room.refresh_from_db()
        self.assertEqual(room.status, 'WRITING')
        self.assertEqual(room.round_number, 2)

    def test_final_reveal_and_rematch(self):
        services.start_game(self.room.room_code, self.host.pk)
        services.apply_question(
            self.room.room_code, fallback_question('tarih')
        )
        TurtaRoom.objects.filter(pk=self.room.pk).update(round_number=3)
        services.submit_bluff(self.room.room_code, self.host.pk, 'Ankara')
        services.submit_bluff(self.room.room_code, self.guest.pk, 'İzmir')
        services.begin_picking(self.room.room_code)
        room, result = services.reveal_round(self.room.room_code)
        self.assertTrue(result['match_over'])

        TurtaRoom.objects.filter(pk=self.room.pk).update(
            finished_at=timezone.now() - timedelta(seconds=30)
        )
        self.assertEqual(
            services.auto_advance_reveal(self.room.room_code), 'finished'
        )
        room.refresh_from_db()
        self.assertEqual(room.status, 'FINISHED')

        room = services.rematch(self.room.room_code, self.host.pk)
        self.assertEqual(room.status, 'WAITING')
        self.assertEqual(room.round_number, 0)
        for player in TurtaPlayer.objects.filter(room=room):
            self.assertEqual(player.score, 0)
            self.assertFalse(player.submitted)

    # ------------------------------------------------------------------
    # Joker
    # ------------------------------------------------------------------

    def test_joker_can_be_used_once_per_round(self):
        self._start()
        context = services.consume_joker(self.room.room_code, self.host.pk)
        self.assertTrue(context['question'])
        self.assertTrue(context['answer'])

        with self.assertRaises(ApiError) as caught:
            services.consume_joker(self.room.room_code, self.host.pk)
        self.assertEqual(caught.exception.code, 'joker_used')

        services.release_joker(self.host.pk)
        context = services.consume_joker(self.room.room_code, self.host.pk)
        self.assertTrue(context['answer'])

    def test_joker_is_not_available_after_submitting(self):
        self._start()
        services.submit_bluff(self.room.room_code, self.host.pk, 'Ankara')
        with self.assertRaises(ApiError) as caught:
            services.consume_joker(self.room.room_code, self.host.pk)
        self.assertEqual(caught.exception.code, 'already_submitted')


@override_settings(TURTA_API_KEY='', NVIDIA_API_KEY='')
class TurtaHttpTests(TestCase):
    def test_pages_render(self):
        for path in ('/turta/', '/turta/room/ABCDEF/', '/oyunlar/'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)

    def test_create_join_and_state_api(self):
        created = self.client.post(
            '/turta/api/rooms/',
            data=json.dumps({
                'name': 'Ada',
                'category': 'bilim',
                'total_rounds': 5,
                'duration': 60,
                'pick_seconds': 30,
            }),
            content_type='application/json',
        )
        self.assertEqual(created.status_code, 201)
        payload = created.json()
        room_code = payload['room_code']
        token = payload['session_token']
        self.assertEqual(len(room_code), 6)

        joined = self.client.post(
            '/turta/api/rooms/join/',
            data=json.dumps({'name': 'Mert', 'room_code': room_code}),
            content_type='application/json',
        )
        self.assertEqual(joined.status_code, 200)

        state = self.client.get(
            '/turta/api/rooms/%s/state/' % room_code,
            HTTP_X_PLAYER_TOKEN=token,
        )
        self.assertEqual(state.status_code, 200)
        body = state.json()['state']
        self.assertEqual(body['status'], 'WAITING')
        self.assertEqual(len(body['players']), 2)
        self.assertEqual(body['category'], 'bilim')

        missing = self.client.get('/turta/api/rooms/ZZZZZZ/state/')
        self.assertEqual(missing.status_code, 404)

    def test_room_page_for_missing_code_still_renders(self):
        response = self.client.get('/turta/room/ZZZZZZ/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-room-exists="0"')
