"""Room-flow tests for Master Chef (no network: the AI key is disabled)."""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from . import services
from .ai import fallback_round
from .models import ChefPlayer, ChefRoom
from .utils import ApiError


@override_settings(NVIDIA_API_KEY='')
class MasterChefRoomFlowTests(TestCase):
    def setUp(self):
        self.room, self.host, self.host_token = services.create_room('Ada', 60)
        self.room, self.guest, self.guest_token, rejoined = services.join_room(
            self.room.room_code, 'Mert'
        )
        self.assertFalse(rejoined)
        services.mark_connected(self.host.pk, True)
        services.mark_connected(self.guest.pk, True)

    def _start(self):
        services.start_game(self.room.room_code, self.host.pk)
        round_data = fallback_round()
        services.apply_round(self.room.room_code, round_data)
        room = ChefRoom.objects.get(pk=self.room.pk)
        return room, round_data

    def test_join_and_lobby_state(self):
        state = services.state_for(self.room.room_code, self.host_token)
        self.assertEqual(state['status'], 'WAITING')
        self.assertEqual(len(state['players']), 2)
        self.assertEqual(state['you']['name'], 'Ada')
        self.assertEqual(state['max_selections'], 6)
        self.assertTrue(state['can_start'])
        self.assertEqual(state['options'], [])

    def test_rejoin_without_token_is_rejected(self):
        with self.assertRaises(ApiError) as caught:
            services.join_room(self.room.room_code, 'Ada')
        self.assertEqual(caught.exception.code, 'name_taken')

    def test_rejoin_with_token_resumes_same_seat(self):
        room, player, token, rejoined = services.join_room(
            self.room.room_code, 'Ada', self.host_token
        )
        self.assertTrue(rejoined)
        self.assertEqual(player.pk, self.host.pk)
        self.assertEqual(token, self.host_token)

    def test_state_hides_which_options_are_true(self):
        room, round_data = self._start()
        state = services.state_for(self.room.room_code, self.guest_token)
        self.assertEqual(state['status'], 'IN_PROGRESS')
        self.assertEqual(len(state['options']), 12)
        for option in state['options']:
            self.assertNotIn('is_true', option)
            self.assertTrue(option['name'])

    def test_selection_cap(self):
        room, _ = self._start()
        option_ids = [option['id'] for option in room.options]
        for option_id in option_ids[:6]:
            services.toggle_selection(self.room.room_code, self.host.pk, option_id)
        with self.assertRaises(ApiError) as caught:
            services.toggle_selection(
                self.room.room_code, self.host.pk, option_ids[6]
            )
        self.assertEqual(caught.exception.code, 'selection_limit')

    def test_full_round_scores_the_more_complete_list(self):
        room, _ = self._start()
        true_ids = [o['id'] for o in room.options if o.get('is_true')]
        decoy_ids = [o['id'] for o in room.options if not o.get('is_true')]
        self.assertEqual(len(true_ids), 6)

        for option_id in true_ids:
            services.toggle_selection(self.room.room_code, self.host.pk, option_id)
        services.submit_selections(self.room.room_code, self.host.pk)

        for option_id in decoy_ids:
            services.toggle_selection(self.room.room_code, self.guest.pk, option_id)
        services.submit_selections(self.room.room_code, self.guest.pk)

        self.assertTrue(services.both_submitted(self.room.room_code))
        finished, result = services.finish_round(self.room.room_code)

        self.assertEqual(finished.status, 'FINISHED')
        self.assertEqual(result['winner'], 'A')
        self.assertEqual(result['judged_by'], 'rules')
        self.assertEqual(result['players']['A']['correct_count'], 6)
        self.assertEqual(result['players']['A']['wrong_count'], 0)
        self.assertEqual(result['players']['A']['score'], 100)
        self.assertEqual(result['players']['B']['correct_count'], 0)
        self.assertEqual(result['players']['B']['wrong_count'], 6)
        self.assertEqual(result['players']['B']['score'], 0)
        self.assertEqual(len(result['true_ingredients']), 6)
        self.assertEqual(finished.winner_id, self.host.pk)

        # A later call must not overwrite the stored result.
        again, second = services.finish_round(self.room.room_code)
        self.assertEqual(again.status, 'FINISHED')
        self.assertIsNotNone(second)

    def test_ai_judge_is_not_called_when_counts_are_decisive(self):
        room, _ = self._start()
        true_ids = [o['id'] for o in room.options if o.get('is_true')]
        for option_id in true_ids:
            services.toggle_selection(self.room.room_code, self.host.pk, option_id)
        with patch('masterchef.services.judge_round') as judge:
            finished, result = services.finish_round(self.room.room_code)
        judge.assert_not_called()
        self.assertEqual(result['winner'], 'A')
        self.assertEqual(result['judged_by'], 'rules')

    def test_ai_judge_only_breaks_an_exact_tie(self):
        self._start()
        with patch('masterchef.services.judge_round') as judge:
            judge.return_value = {
                'winner': 'B',
                'reason': 'Mert tabağı daha dengeli kurdu.',
            }
            finished, result = services.finish_round(self.room.room_code)
        judge.assert_called_once()
        self.assertEqual(result['winner'], 'B')
        self.assertEqual(result['judged_by'], 'nvidia')
        self.assertEqual(result['reason'], 'Mert tabağı daha dengeli kurdu.')
        # Displayed scores stay deterministic; the referee only breaks the tie.
        self.assertEqual(result['scores'], {'A': 0, 'B': 0})

    def test_host_can_start_rematch(self):
        self._start()
        services.submit_selections(self.room.room_code, self.host.pk)
        services.submit_selections(self.room.room_code, self.guest.pk)
        services.finish_round(self.room.room_code)

        room = services.rematch(self.room.room_code, self.host.pk)
        # Default total_rounds is 3, so after round 1, rematch advances to round 2.
        self.assertEqual(room.status, 'IN_PROGRESS')
        self.assertEqual(room.round_number, 2)
        self.assertEqual(len(room.options), 12)

    def _finish_round(self):
        self._start()
        services.submit_selections(self.room.room_code, self.host.pk)
        services.submit_selections(self.room.room_code, self.guest.pk)
        services.finish_round(self.room.room_code)

    def test_auto_advance_starts_the_next_round(self):
        self._finish_round()

        state = services.state_for(self.room.room_code, self.host_token)
        self.assertEqual(state['status'], 'FINISHED')
        self.assertIsNotNone(state['auto_advance_at'])
        self.assertTrue(state['auto_advance_ready'])

        room = services.auto_advance(self.room.room_code)
        self.assertIsNotNone(room)
        self.assertEqual(room.status, 'IN_PROGRESS')
        self.assertEqual(room.round_number, 2)
        self.assertEqual(len(room.options), 12)

    def test_auto_advance_is_idempotent(self):
        self._finish_round()
        services.auto_advance(self.room.room_code)

        self.assertIsNone(services.auto_advance(self.room.room_code))

    def test_auto_advance_waits_for_a_connected_opponent(self):
        self._finish_round()
        services.mark_connected(self.guest.pk, False)

        state = services.state_for(self.room.room_code, self.host_token)
        self.assertFalse(state['auto_advance_ready'])
        self.assertIsNone(services.auto_advance(self.room.room_code))

    def test_auto_advance_stops_on_the_last_round(self):
        self._start()

        # Rounds 1 and 2 roll over automatically.
        for expected_round in (2, 3):
            services.submit_selections(self.room.room_code, self.host.pk)
            services.submit_selections(self.room.room_code, self.guest.pk)
            services.finish_round(self.room.room_code)
            room = services.auto_advance(self.room.room_code)
            self.assertIsNotNone(room)
            self.assertEqual(room.round_number, expected_round)

        # The third round is final: it must stay on the result screen.
        services.submit_selections(self.room.room_code, self.host.pk)
        services.submit_selections(self.room.room_code, self.guest.pk)
        services.finish_round(self.room.room_code)

        state = services.state_for(self.room.room_code, self.host_token)
        self.assertEqual(state['status'], 'FINISHED')
        self.assertTrue(state['result']['match_over'])
        self.assertIsNone(state['auto_advance_at'])
        self.assertIsNone(services.auto_advance(self.room.room_code))


@override_settings(NVIDIA_API_KEY='')
class MasterChefMultiplayerTests(TestCase):
    def _room_with_players(self, names):
        room, host, host_token = services.create_room(names[0], 60)
        members = [(host, host_token)]
        for name in names[1:]:
            room, player, token, _ = services.join_room(room.room_code, name)
            members.append((player, token))
        for player, _ in members:
            services.mark_connected(player.pk, True)
        return room, members

    def test_start_needs_at_least_two_players(self):
        room, host, token = services.create_room('Tek', 60)
        services.mark_connected(host.pk, True)
        state = services.state_for(room.room_code, token)
        self.assertFalse(state['can_start'])
        with self.assertRaises(ApiError) as caught:
            services.start_game(room.room_code, host.pk)
        self.assertEqual(caught.exception.code, 'not_enough_players')

    def test_four_player_round(self):
        room, members = self._room_with_players(['Ada', 'Mert', 'Zeynep', 'Can'])
        host, host_token = members[0]
        state = services.state_for(room.room_code, host_token)
        self.assertEqual([p['label'] for p in state['players']], ['A', 'B', 'C', 'D'])
        self.assertEqual(state['min_players'], 2)
        self.assertEqual(state['max_players'], 10)
        self.assertTrue(state['can_start'])

        services.start_game(room.room_code, host.pk)
        round_data = fallback_round()
        services.apply_round(room.room_code, round_data)
        room = ChefRoom.objects.get(pk=room.pk)
        self.assertEqual(room.match_scores, {'A': 0, 'B': 0, 'C': 0, 'D': 0})

        true_ids = [o['id'] for o in room.options if o.get('is_true')]
        decoy_ids = [o['id'] for o in room.options if not o.get('is_true')]

        def pick(player, option_ids):
            for option_id in option_ids:
                services.toggle_selection(room.room_code, player.pk, option_id)
            services.submit_selections(room.room_code, player.pk)

        pick(members[0][0], true_ids)                       # Ada: all correct
        pick(members[1][0], true_ids[:3] + decoy_ids[:3])   # Mert: half
        pick(members[2][0], decoy_ids)                      # Zeynep: all decoys
        # Can has not submitted yet: the round must stay open.
        self.assertFalse(services.all_submitted(room.room_code))
        self.assertFalse(services.both_submitted(room.room_code))
        services.submit_selections(room.room_code, members[3][0].pk)
        self.assertTrue(services.all_submitted(room.room_code))

        finished, result = services.finish_round(room.room_code)
        self.assertEqual(finished.status, 'FINISHED')
        self.assertEqual(result['winner'], 'A')
        self.assertEqual(list(result['players'].keys()), ['A', 'B', 'C', 'D'])
        self.assertEqual(result['players']['A']['score'], 100)
        self.assertEqual(result['players']['B']['correct_count'], 3)
        self.assertEqual(result['players']['C']['score'], 0)
        self.assertEqual(result['players']['D']['correct_count'], 0)
        self.assertEqual(
            result['match_scores'], {'A': 1, 'B': 0, 'C': 0, 'D': 0}
        )
        self.assertEqual(finished.winner_id, members[0][0].pk)

    def test_room_full_at_ten_players(self):
        room, host, _ = services.create_room('P1', 60)
        for index in range(2, 11):
            services.join_room(room.room_code, f'P{index}')
        self.assertEqual(room.players.count(), 10)
        with self.assertRaises(ApiError) as caught:
            services.join_room(room.room_code, 'P11')
        self.assertEqual(caught.exception.code, 'room_full')


class DurationSettingsTests(TestCase):
    @override_settings(NVIDIA_API_KEY='', MASTERCHEF_DEFAULT_DURATION=120)
    def test_default_duration_comes_from_settings(self):
        room, _, _ = services.create_room('Ada')
        self.assertEqual(room.duration_seconds, 120)

    @override_settings(NVIDIA_API_KEY='')
    def test_unsupported_default_falls_back_to_standard(self):
        with override_settings(MASTERCHEF_DEFAULT_DURATION=45):
            room, _, _ = services.create_room('Ada')
        self.assertEqual(room.duration_seconds, 90)


@override_settings(NVIDIA_API_KEY='')
class MasterChefLifecycleTests(TestCase):
    def setUp(self):
        self.room, self.host, self.host_token = services.create_room('Ada', 60)
        self.room, self.guest, self.guest_token, _ = services.join_room(
            self.room.room_code, 'Mert'
        )
        services.mark_connected(self.host.pk, True)
        services.mark_connected(self.guest.pk, True)
        services.start_game(self.room.room_code, self.host.pk)
        services.apply_round(self.room.room_code, fallback_round())

    def test_expire_round_finalizes_only_after_the_deadline(self):
        self.assertFalse(services.expire_round_if_needed(self.room.room_code))

        ChefRoom.objects.filter(pk=self.room.pk).update(
            deadline_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertTrue(services.expire_round_if_needed(self.room.room_code))
        room = ChefRoom.objects.get(pk=self.room.pk)
        self.assertEqual(room.status, 'FINISHED')
        self.assertTrue(room.result)

        # Idempotent: a second worker must not score the round again.
        self.assertFalse(services.expire_round_if_needed(self.room.room_code))

    def test_stale_judging_is_recovered(self):
        services.claim_finish(self.room.room_code)
        ChefRoom.objects.filter(pk=self.room.pk).update(
            updated_at=timezone.now() - timedelta(
                seconds=services.JUDGING_STALE_SECONDS + 5
            )
        )
        self.assertTrue(services.recover_stale_judging(self.room.room_code))
        room = ChefRoom.objects.get(pk=self.room.pk)
        self.assertEqual(room.status, 'FINISHED')
        self.assertTrue(room.result)

    def test_fresh_judging_is_not_touched(self):
        services.claim_finish(self.room.room_code)
        self.assertFalse(services.recover_stale_judging(self.room.room_code))
        self.assertEqual(
            ChefRoom.objects.get(pk=self.room.pk).status, 'JUDGING'
        )

    def test_connection_count_survives_a_refresh(self):
        services.mark_connected(self.host.pk, True)
        services.mark_connected(self.host.pk, False)
        host = ChefPlayer.objects.get(pk=self.host.pk)
        self.assertTrue(host.connected)
        self.assertEqual(host.connection_count, 1)

        services.mark_connected(self.host.pk, False)
        host.refresh_from_db()
        self.assertFalse(host.connected)
        self.assertEqual(host.connection_count, 0)


