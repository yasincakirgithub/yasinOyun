"""Turta — Zarta tarzı çok oyunculu bilgi ve blöf oyunu."""

import uuid

from django.db import models
from django.utils import timezone

MIN_PLAYERS = 2
MAX_PLAYERS = 10

CATEGORY_CHOICES = (
    ('karisik', 'Karışık'),
    ('genel', 'Genel Kültür'),
    ('tarih', 'Tarih'),
    ('cografya', 'Coğrafya'),
    ('bilim', 'Bilim'),
    ('sanat', 'Sanat & Edebiyat'),
    ('spor', 'Spor'),
    ('yemek', 'Yeme & İçme'),
    ('muzik', 'Müzik'),
    ('sinema', 'Sinema & Dizi'),
    ('mitoloji', 'Mitoloji'),
    ('teknoloji', 'Teknoloji'),
)
DEFAULT_CATEGORY = 'karisik'

DURATION_CHOICES = (60, 90, 120)
DEFAULT_DURATION = 90
PICK_DURATION_CHOICES = (30, 45, 60)
DEFAULT_PICK_DURATION = 45

TOTAL_ROUND_CHOICES = (3, 5, 7)
DEFAULT_TOTAL_ROUNDS = 3

ROOM_TTL_HOURS = 12
# Sonuç ekranı bu süre sonunda kendiliğinden ilerler.
REVEAL_SECONDS = 14


def default_dict():
    return {}


def default_list():
    return []


class TurtaRoom(models.Model):
    STATUS_CHOICES = [
        ('WAITING', 'Oyuncu bekleniyor'),
        ('GENERATING', 'Soru hazırlanıyor'),
        ('WRITING', 'Blöf yazılıyor'),
        ('PICKING', 'Doğru cevap seçiliyor'),
        ('REVEAL', 'Tur sonucu'),
        ('FINISHED', 'Oyun bitti'),
        ('ABANDONED', 'Terk edildi'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    room_code = models.CharField(max_length=12, unique=True, db_index=True)
    host = models.ForeignKey(
        'TurtaPlayer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hosted_rooms',
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='WAITING'
    )
    category = models.CharField(
        max_length=20, choices=CATEGORY_CHOICES, default=DEFAULT_CATEGORY
    )
    total_rounds = models.PositiveSmallIntegerField(default=DEFAULT_TOTAL_ROUNDS)
    duration_seconds = models.PositiveSmallIntegerField(default=DEFAULT_DURATION)
    pick_seconds = models.PositiveSmallIntegerField(default=DEFAULT_PICK_DURATION)
    round_number = models.PositiveIntegerField(default=0)

    # Current round. ``question`` is server-side truth plus display data.
    question = models.JSONField(default=default_dict, blank=True)
    used_questions = models.JSONField(default=default_list, blank=True)
    # ``options`` contains the true answer and every submitted bluff.
    options = models.JSONField(default=default_list, blank=True)
    result = models.JSONField(default=default_dict, blank=True)

    started_at = models.DateTimeField(null=True, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Turta {self.room_code}'

    def is_full(self):
        return self.players.count() >= MAX_PLAYERS

    def deadline_passed(self):
        return bool(self.deadline_at and timezone.now() >= self.deadline_at)


class TurtaPlayer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    room = models.ForeignKey(
        TurtaRoom, on_delete=models.CASCADE, related_name='players'
    )
    display_name = models.CharField(max_length=30)
    name_key = models.CharField(max_length=60)
    session_token_hash = models.CharField(max_length=64, unique=True)
    connected = models.BooleanField(default=False)
    connection_count = models.PositiveSmallIntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now)

    # Match score is cumulative; round_score belongs to the current round.
    score = models.IntegerField(default=0)
    round_score = models.IntegerField(default=0)

    # Writing phase.
    fake_answer = models.CharField(max_length=120, blank=True, default='')
    submitted = models.BooleanField(default=False)
    submitted_at = models.DateTimeField(null=True, blank=True)
    joker_used = models.BooleanField(default=False)

    # Picking phase.
    pick_option_id = models.CharField(max_length=40, blank=True, default='')
    picked = models.BooleanField(default=False)
    picked_at = models.DateTimeField(null=True, blank=True)

    # Reveal data.
    correct_pick = models.BooleanField(null=True, blank=True)
    fooled_count = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ['joined_at']
        constraints = [
            models.UniqueConstraint(
                fields=['room', 'name_key'],
                name='turta_unique_player_name_per_room',
            ),
        ]

    def __str__(self):
        return f'{self.display_name} @ {self.room.room_code}'

    def reset_round(self):
        self.fake_answer = ''
        self.submitted = False
        self.submitted_at = None
        self.joker_used = False
        self.pick_option_id = ''
        self.picked = False
        self.picked_at = None
        self.correct_pick = None
        self.fooled_count = None
        self.round_score = 0
