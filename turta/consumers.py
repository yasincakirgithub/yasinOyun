"""WebSocket consumer for Turta rooms."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from . import services
from .ai import generate_question, suggest_bluff
from .utils import ApiError, allow_rate, origin_is_allowed, valid_room_code

logger = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 16384
GENERATION_LOCK_SECONDS = 180


class GameConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.room_code = (
            self.scope['url_route']['kwargs'].get('room_code') or ''
        ).upper()
        self.room_group_name = ''
        self.player_id = None
        self.session_token = ''
        self._phase_task = None
        self._phase_deadline = None
        self._reveal_task = None
        self._reveal_deadline = None
        self._generation_task = None
        self._closed = False

        if not valid_room_code(self.room_code):
            await self.close(code=4404)
            return
        self.room_group_name = 'turta_room_%s' % self.room_code

        headers = dict(self.scope.get('headers') or [])
        origin = headers.get(b'origin', b'').decode('utf-8', errors='ignore')
        request_host = headers.get(b'host', b'').decode('utf-8', errors='ignore')
        if not origin_is_allowed(origin, request_host):
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.accept()
        await self.send_json({'type': 'auth_required'})
        logger.info('Turta WS connected for room %s', self.room_code)

    async def disconnect(self, close_code):
        self._closed = True
        self._cancel_phase_timer()
        self._cancel_reveal_timer()
        if self._generation_task and not self._generation_task.done():
            self._generation_task.cancel()
        if self.room_group_name:
            await self.channel_layer.group_discard(
                self.room_group_name, self.channel_name
            )
        if self.player_id:
            try:
                await self._call(services.mark_connected, self.player_id, False)
                await self._broadcast_state()
            except Exception:  # pragma: no cover - best effort
                logger.debug('Turta disconnect cleanup failed', exc_info=True)
        logger.info(
            'Turta WS disconnected for room %s (%s)', self.room_code, close_code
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
            'submit_bluff': self.handle_submit_bluff,
            'submit_pick': self.handle_submit_pick,
            'suggest_bluff': self.handle_suggest_bluff,
            'rematch': self.handle_rematch,
            'leave': self.handle_leave,
        }
        handler = handlers.get(data.get('type'))
        if not handler:
            await self.send_error('Bilinmeyen mesaj tipi: %s' % data.get('type'))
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
                'Turta WS error handling %s: %s', data.get('type'), exc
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
        await self._call(services.start_game, self.room_code, self.player_id)
        await self._broadcast_state()
        await self._generate_round()

    async def _generate_round(self):
        """Ask Nemotron for a fresh question, falling back to the bank."""
        if self._closed:
            return
        context = await self._call(services.room_context, self.room_code)
        if not context or context.get('status') != 'GENERATING':
            return

        lock_key = 'turta:generating:%s' % self.room_code
        claimed = await sync_to_async(cache.add, thread_sensitive=False)(
            lock_key, 1, timeout=GENERATION_LOCK_SECONDS
        )
        if not claimed:
            return

        task = self._generation_task
        if task and not task.done() and task is not asyncio.current_task():
            await sync_to_async(cache.delete, thread_sensitive=False)(lock_key)
            return

        try:
            try:
                timeout = max(
                    45,
                    int(getattr(settings, 'TURTA_TIMEOUT', 0)
                        or getattr(settings, 'NVIDIA_TIMEOUT', 60) or 60) + 25,
                )
            except (TypeError, ValueError):
                timeout = 85
            try:
                question = await asyncio.wait_for(
                    database_sync_to_async(generate_question, thread_sensitive=False)(
                        category=context.get('category') or 'karisik',
                        exclude=list(context.get('used_questions') or []),
                    ),
                    timeout=timeout,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    'Turta question generation failed for %s: %s',
                    self.room_code,
                    type(exc).__name__,
                )
                question = None

            if question:
                await self._call(services.apply_question, self.room_code, question)
            else:
                await self._call(services.apply_fallback_question, self.room_code)
            await self._broadcast_state()
        finally:
            await sync_to_async(cache.delete, thread_sensitive=False)(lock_key)

    async def handle_set_settings(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('settings', 30):
            await self.send_error('Çok fazla ayar değişikliği. Biraz bekle.', 'rate_limited')
            return
        await self._call(
            services.set_settings,
            self.room_code,
            self.player_id,
            data.get('category'),
            data.get('total_rounds'),
            data.get('duration', data.get('seconds')),
            data.get('pick_seconds', data.get('pick_duration')),
        )
        await self._broadcast_state()

    async def handle_rematch(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('rematch', 10):
            await self.send_error('Çok fazla yeni oyun isteği. Biraz bekle.', 'rate_limited')
            return
        await self._call(services.rematch, self.room_code, self.player_id)
        await self._broadcast_state()

    # ------------------------------------------------------------------
    # Player actions
    # ------------------------------------------------------------------
    async def handle_submit_bluff(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('bluff', 20):
            await self.send_error('Çok fazla gönderim isteği. Biraz bekle.', 'rate_limited')
            return
        await self._call(
            services.submit_bluff, self.room_code, self.player_id, data.get('text')
        )
        await self._broadcast_state()

        if await self._call(services.all_bluffs_submitted, self.room_code):
            await self._call(services.begin_picking, self.room_code)
            await self._broadcast_state()
            await self._maybe_finish_picking()

    async def handle_submit_pick(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('pick', 20):
            await self.send_error('Çok fazla seçim isteği. Biraz bekle.', 'rate_limited')
            return
        await self._call(
            services.submit_pick,
            self.room_code,
            self.player_id,
            str(data.get('option_id') or ''),
        )
        await self._broadcast_state()
        await self._maybe_finish_picking()

    async def _maybe_finish_picking(self):
        if await self._call(services.all_picks_in, self.room_code):
            await self._call(services.reveal_round, self.room_code)
            await self._broadcast_state()

    async def handle_suggest_bluff(self, data):
        if not await self._ensure_auth():
            return
        if not await self._allow_rate('joker', 5):
            await self.send_error('Joker için çok fazla istek. Biraz bekle.', 'rate_limited')
            return
        context = await self._call(
            services.consume_joker, self.room_code, self.player_id
        )
        try:
            suggestion = await asyncio.wait_for(
                database_sync_to_async(suggest_bluff, thread_sensitive=False)(
                    context['question'], context['answer'], context['category']
                ),
                timeout=max(30, int(getattr(settings, 'TURTA_TIMEOUT', 0)
                                    or getattr(settings, 'NVIDIA_TIMEOUT', 45) or 45)),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info('Turta joker failed for %s: %s', self.room_code, type(exc).__name__)
            await self._call(services.release_joker, self.player_id)
            await self._broadcast_state()
            await self.send_error(
                'Joker şu anda cevap veremedi. Kendi blöfünü yazabilirsin.',
                'joker_failed',
            )
            return
        await self.send_json({'type': 'joker', 'suggestion': suggestion})
        await self._broadcast_state()

    async def handle_leave(self, data):
        if not self.player_id:
            return
        await self._call(services.mark_connected, self.player_id, False)
        await self._broadcast_state()

    # ------------------------------------------------------------------
    # Timers / phase progression
    # ------------------------------------------------------------------
    def _cancel_phase_timer(self):
        task = self._phase_task
        self._phase_task = None
        self._phase_deadline = None
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _cancel_reveal_timer(self):
        task = self._reveal_task
        self._reveal_task = None
        self._reveal_deadline = None
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _arm_phase_timer(self, deadline_iso=None):
        if not self.player_id or self._closed or not deadline_iso:
            return
        task = self._phase_task
        if (
            deadline_iso == self._phase_deadline
            and task
            and not task.done()
        ):
            return
        self._cancel_phase_timer()
        self._phase_deadline = deadline_iso
        self._phase_task = asyncio.create_task(self._phase_loop(deadline_iso))

    async def _phase_loop(self, deadline_iso):
        try:
            deadline = datetime.fromisoformat(deadline_iso)
            delay = (deadline - timezone.now()).total_seconds()
            if delay > 0:
                await asyncio.sleep(min(delay, 300))
            if self._closed:
                return
            await self._call(services.advance_phase, self.room_code)
            await self._broadcast_state()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            logger.warning('Turta phase timer failed', exc_info=True)

    async def _arm_reveal_timer(self, deadline_iso=None):
        if not self.player_id or self._closed or not deadline_iso:
            return
        task = self._reveal_task
        if (
            deadline_iso == self._reveal_deadline
            and task
            and not task.done()
        ):
            return
        self._cancel_reveal_timer()
        self._reveal_deadline = deadline_iso
        self._reveal_task = asyncio.create_task(self._reveal_loop(deadline_iso))

    async def _reveal_loop(self, deadline_iso):
        try:
            deadline = datetime.fromisoformat(deadline_iso)
            delay = (deadline - timezone.now()).total_seconds()
            if delay > 0:
                await asyncio.sleep(min(delay, 300))
            if self._closed:
                return
            outcome = await self._call(services.auto_advance_reveal, self.room_code)
            if outcome == 'generate':
                await self._generate_round()
            await self._broadcast_state()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - defensive
            logger.warning('Turta reveal timer failed', exc_info=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _ensure_auth(self):
        if self.player_id:
            return True
        await self.send_error('Önce oturum doğrulanmalı.', 'auth_required')
        return False

    async def _allow_rate(self, action, limit, window=60):
        return await sync_to_async(allow_rate, thread_sensitive=False)(
            'ws-%s:%s' % (action, self.player_id), limit, window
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
        await database_sync_to_async(
            services.advance_phase, thread_sensitive=False
        )(self.room_code)
        state = await database_sync_to_async(services.state_for)(
            self.room_code, self.session_token
        )
        if not state:
            await self.send_error('Oda bulunamadı.', 'room_not_found')
            return
        await self.send_json({'type': 'state', 'state': state})

        status = state.get('status')
        if status in ('WRITING', 'PICKING'):
            await self._arm_phase_timer(state.get('deadline_at'))
        else:
            self._cancel_phase_timer()

        if status == 'REVEAL' and state.get('auto_advance_at'):
            await self._arm_reveal_timer(state.get('auto_advance_at'))
        else:
            self._cancel_reveal_timer()

        if status == 'GENERATING':
            task = self._generation_task
            if not task or task.done():
                self._generation_task = asyncio.create_task(self._generate_round())

    async def send_error(self, message, code='error'):
        await self.send_json({
            'type': 'error',
            'code': code,
            'message': message,
        })

    async def send_json(self, payload):
        await self.send(text_data=json.dumps(payload, ensure_ascii=False))
