"""WebSocket consumer for Master Chef rooms."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.utils import timezone

from . import services
from .ai import generate_rounds
from .utils import ApiError, allow_rate, origin_is_allowed, valid_room_code

logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 16384


class GameConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.room_code = (
            self.scope['url_route']['kwargs'].get('room_code') or ''
        ).upper()
        self.room_group_name = ''
        self.player_id = None
        self.session_token = ''
        self._timer_task = None
        self._timer_deadline = None
        self._advance_task = None
        self._advance_deadline = None
        self._finishing = False
        self._closed = False

        if not valid_room_code(self.room_code):
            await self.close(code=4404)
            return
        self.room_group_name = f'masterchef_room_{self.room_code}'

        headers = dict(self.scope.get('headers') or [])
        origin = headers.get(b'origin', b'').decode('utf-8', errors='ignore')
        request_host = headers.get(b'host', b'').decode('utf-8', errors='ignore')
        if not origin_is_allowed(origin, request_host):
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        await self.send_json({'type': 'auth_required'})
        logger.info('Master Chef WS connected for room %s', self.room_code)

    async def disconnect(self, close_code):
        self._closed = True
        self._cancel_timer()
        self._cancel_advance()
        if self.room_group_name:
            await self.channel_layer.group_discard(
                self.room_group_name, self.channel_name
            )
        if self.player_id:
            try:
                await self._call(services.mark_connected, self.player_id, False)
                await self._broadcast_state()
            except Exception:  # pragma: no cover - best effort
                logger.debug('Master Chef disconnect cleanup failed', exc_info=True)
        logger.info(
            'Master Chef WS disconnected for room %s (%s)',
            self.room_code,
            close_code,
        )

    async def receive(self, text_data=None, bytes_data=None):
        if bytes_data or not text_data:
            await self.send_error('Geçersiz veri gönderildi.')
            return
        if len(text_data.encode('utf-8')) > MAX_MESSAGE_BYTES:
            await self.send_error('Mesaj çok büyük.')
            return
        try:
            data = json.loads(text_data)
        except (TypeError, ValueError):
            await self.send_error('Geçersiz veri gönderildi.')
            return
        if not isinstance(data, dict):
            await self.send_error('Geçersiz veri gönderildi.')
            return

        handlers = {
            'authenticate': self.handle_authenticate,
            'get_state': self.handle_get_state,
            'ping': self.handle_ping,
            'start_game': self.handle_start_game,
            'set_settings': self.handle_set_settings,
            'set_duration': self.handle_set_duration,
            'toggle_selection': self.handle_toggle_selection,
            'submit': self.handle_submit,
            'rematch': self.handle_rematch,
            'leave': self.handle_leave,
        }
        handler = handlers.get(data.get('type'))
        if not handler:
            await self.send_error(f'Bilinmeyen mesaj tipi: {data.get("type")}')
            return
        try:
            await handler(data)
        except ApiError as exc:
            await self.send_error(exc.message, exc.code)
        except Exception as exc:  # pragma: no cover - defensive
            if type(exc).__name__ == 'ClientDisconnected':
                self._closed = True
                return
            logger.exception(
                'Master Chef WS error handling %s: %s', data.get('type'), exc
            )
            await self.send_error('Beklenmeyen bir hata oluştu.')

    # ------------------------------------------------------------------
    # Authentication / state
    # ------------------------------------------------------------------
    async def handle_authenticate(self, data):
        token = str(
            data.get('session_token') or data.get('token') or ''
        ).strip()
        if not token or len(token) > 200:
            await self.send_error('Oturum anahtarı gerekli.', 'auth_required')
            return
        if self.player_id:
            await self.send_json({'type': 'auth_ok', 'player_id': str(self.player_id)})
            await self.send_state()
            return

        player = await database_sync_to_async(services.authenticate)(
            self.room_code, token
        )
        if not player:
            await self.send_error('Oda veya oturum geçersiz.', 'auth_failed')
            return

        self.player_id = player.pk
        self.session_token = token
        await self._call(services.mark_connected, self.player_id, True)
        await self._call(services.recover_stale_generation, self.room_code)
        await self._call(services.recover_stale_judging, self.room_code)
        await self.send_json({'type': 'auth_ok', 'player_id': str(self.player_id)})
        await self.send_state()
        await self._broadcast_state()

    async def handle_get_state(self, data):
        if not await self._ensure_auth():
            return
        await self.send_state()

    async def handle_ping(self, data):
        await self.send_json({
            'type': 'pong',
            'server_now': timezone.now().isoformat(),
        })

    # ------------------------------------------------------------------
    # Host controls
    # ------------------------------------------------------------------
    async def handle_start_game(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('start', 10):
            await self.send_error('Çok fazla başlatma isteği. Biraz bekle.', 'rate_limited')
            return
        room = await self._call(services.start_game, self.room_code, self.player_id)
        await self._broadcast_state()

        count = max(1, int(room.total_rounds or 1))
        timeout = max(45, int(getattr(settings, 'NVIDIA_TIMEOUT', 45)) + 15 * count)
        try:
            rounds = await asyncio.wait_for(
                database_sync_to_async(generate_rounds, thread_sensitive=False)(
                    count=count,
                    cuisine=room.cuisine,
                ),
                timeout=timeout,
            )
        except asyncio.CancelledError:
            # The host disconnected mid-request; keep the room playable.
            asyncio.create_task(self._generation_fallback())
            raise
        except Exception as exc:
            logger.warning(
                'Master Chef generation failed for %s: %s',
                self.room_code,
                type(exc).__name__,
            )
            rounds = None

        if rounds:
            await self._call(services.apply_match, self.room_code, rounds)
        else:
            await self._call(services.apply_fallback_match, self.room_code)
        await self._broadcast_state()

    async def _generation_fallback(self):
        try:
            await database_sync_to_async(services.apply_fallback_match)(
                self.room_code
            )
            await self._broadcast_state()
        except Exception:  # pragma: no cover - best effort
            logger.debug(
                'Master Chef generation fallback failed for %s',
                self.room_code,
                exc_info=True,
            )

    async def handle_set_settings(self, data):
        if not await self._ensure_auth():
            return
        await self._call(
            services.set_settings,
            self.room_code,
            self.player_id,
            data.get('duration', data.get('seconds')),
            data.get('total_rounds'),
            data.get('cuisine'),
        )
        await self._broadcast_state()

    async def handle_set_duration(self, data):
        await self.handle_set_settings({
            'duration': data.get('seconds', data.get('duration')),
        })

    async def handle_rematch(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('rematch', 10):
            await self.send_error('Çok fazla yeni el isteği. Biraz bekle.', 'rate_limited')
            return
        self._finishing = False
        self._cancel_advance()
        try:
            await self._call(services.rematch, self.room_code, self.player_id)
        except ApiError as exc:
            # The automatic transition may have started the next dish a moment
            # before the host pressed the button; both are idempotent outcomes.
            if exc.code != 'round_running':
                raise
        await self._broadcast_state()

    # ------------------------------------------------------------------
    # Player actions
    # ------------------------------------------------------------------
    async def handle_toggle_selection(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('toggle', 180):
            await self.send_error('Çok hızlı seçim yapıyorsun. Biraz bekle.', 'rate_limited')
            return
        await self._call(
            services.toggle_selection,
            self.room_code,
            self.player_id,
            str(data.get('option_id') or ''),
        )
        await self._broadcast_state()

    async def handle_submit(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('submit', 20):
            await self.send_error('Çok fazla gönderim isteği. Biraz bekle.', 'rate_limited')
            return
        await self._call(services.submit_selections, self.room_code, self.player_id)
        await self._broadcast_state()

        ready = await self._call(services.both_submitted, self.room_code)
        if ready:
            await self._finalize_round()

    async def handle_leave(self, data):
        if not self.player_id:
            return
        await self._call(services.mark_connected, self.player_id, False)
        await self._broadcast_state()

    # ------------------------------------------------------------------
    # Timers / finalization
    # ------------------------------------------------------------------
    def _cancel_timer(self):
        task = self._timer_task
        self._timer_task = None
        self._timer_deadline = None
        # Never cancel the task that is currently finalizing the round.
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _cancel_advance(self):
        task = self._advance_task
        self._advance_task = None
        self._advance_deadline = None
        # A task may broadcast state, which calls back into send_state; never
        # cancel the task that is currently running.
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _arm_auto_advance(self, deadline_iso=None):
        """Start the next dish once the result countdown expires.

        Every authenticated socket arms its own timer, so the round advances
        even if the socket that judged it disappears; the service transition is
        atomic, so only one of them actually starts the dish.
        """
        if not self.player_id or self._closed or not deadline_iso:
            return
        task = self._advance_task
        if (
            deadline_iso == self._advance_deadline
            and task
            and not task.done()
        ):
            return
        self._cancel_advance()
        self._advance_deadline = deadline_iso
        self._advance_task = asyncio.create_task(
            self._auto_advance_loop(deadline_iso)
        )

    async def _auto_advance_loop(self, deadline_iso):
        try:
            deadline = datetime.fromisoformat(deadline_iso)
            delay = (deadline - timezone.now()).total_seconds()
            if delay > 0:
                await asyncio.sleep(min(delay, 300))
            if self._closed:
                return
            advanced = await self._call(services.auto_advance, self.room_code)
            if advanced is not None:
                await self._broadcast_state()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - best effort
            logger.warning(
                'Master Chef auto-advance failed for %s', self.room_code,
                exc_info=True,
            )

    async def _arm_timer(self, deadline_iso=None):
        """Keep one deadline timer per socket.

        Every authenticated socket arms its own timer, so the round still
        expires if the host's socket disappears. Arming is idempotent for the
        same deadline to avoid resetting the timer on every state broadcast.
        """
        if not self.player_id or self._closed or self._finishing:
            return
        task = self._timer_task
        if (
            deadline_iso
            and deadline_iso == self._timer_deadline
            and task
            and not task.done()
        ):
            return
        self._cancel_timer()
        self._timer_deadline = deadline_iso
        self._timer_task = asyncio.create_task(self._timer_loop())

    async def _timer_loop(self):
        try:
            while not self._closed:
                info = await self._call(services.timer_info, self.room_code)
                if not info or info.get('status') != 'IN_PROGRESS':
                    return
                deadline = info.get('deadline_at')
                if not deadline:
                    return
                delay = (deadline - timezone.now()).total_seconds()
                if delay <= 0:
                    break
                await asyncio.sleep(min(delay, 300))
            await self._finalize_round()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            logger.warning('Master Chef timer loop ended unexpectedly', exc_info=True)

    async def _finalize_round(self):
        if self._finishing or self._closed:
            return
        self._finishing = True
        try:
            claimed = await self._call(services.claim_finish, self.room_code)
            if not claimed:
                return
            await self._broadcast_state()
            await database_sync_to_async(
                services.finish_round, thread_sensitive=False
            )(self.room_code, True)
            await self._broadcast_state()
        except Exception:  # pragma: no cover - defensive
            logger.exception('Master Chef finalize failed for %s', self.room_code)
        finally:
            self._cancel_timer()
            self._finishing = False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _ensure_auth(self) -> bool:
        if self.player_id:
            return True
        await self.send_error('Önce oturum doğrulanmalı.', 'auth_required')
        return False

    async def _allow_rate(self, action, limit, window=60) -> bool:
        return await sync_to_async(allow_rate, thread_sensitive=False)(
            f'ws-{action}:{self.player_id}', limit, window
        )

    async def _call(self, func, *args):
        return await database_sync_to_async(func)(*args)

    async def _broadcast_state(self):
        if not self.room_group_name:
            return
        await self.channel_layer.group_send(
            self.room_group_name, {'type': 'state_changed'}
        )

    async def state_changed(self, event):
        await self.send_state()

    async def send_state(self):
        if not self.player_id:
            return
        # Self-heal a round whose deadline passed while this socket was busy
        # (the per-socket timer is the primary trigger). Keep the judge call off
        # the shared thread-sensitive executor.
        await database_sync_to_async(
            services.expire_round_if_needed, thread_sensitive=False
        )(self.room_code)
        state = await database_sync_to_async(services.state_for)(
            self.room_code, self.session_token
        )
        if not state:
            await self.send_error('Oda bulunamadı.', 'room_not_found')
            return
        await self.send_json({'type': 'state', 'state': state})
        if state.get('status') == 'IN_PROGRESS':
            await self._arm_timer(state.get('deadline_at'))
        else:
            self._cancel_timer()
        if (
            state.get('status') == 'FINISHED'
            and state.get('auto_advance_at')
            and state.get('auto_advance_ready')
        ):
            self._arm_auto_advance(state.get('auto_advance_at'))
        else:
            self._cancel_advance()

    async def send_error(self, message, code='error'):
        await self.send_json({
            'type': 'error',
            'code': code,
            'message': message,
        })

    async def send_json(self, payload):
        await self.send(text_data=json.dumps(payload, ensure_ascii=False))
