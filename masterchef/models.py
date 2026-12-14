"""Master Chef — çok oyunculu yapay zekâ destekli malzeme seçme oyunu."""

import uuid

from django.db import models
from django.utils import timezone

MIN_PLAYERS = 2
MAX_PLAYERS = 10
TRUE_COUNT = 6
DECOY_COUNT = 6
DURATION_CHOICES = (60, 90, 120)
DEFAULT_DURATION = 90
TOTAL_ROUND_CHOICES = (1, 2, 3, 4, 5)
DEFAULT_TOTAL_ROUNDS = 3
CUISINE_CHOICES = (
    ('world', 'Dünya Sofrası'),
    ('turkish', 'Türk Mutfağı'),
    ('mediterranean', 'Akdeniz Mutfağı'),
    ('asian', 'Asya Mutfağı'),
    ('european', 'Avrupa Mutfağı'),
    ('american', 'Amerika Mutfağı'),
)
DEFAULT_CUISINE = 'world'
ROOM_TTL_HOURS = 12


def default_list():
    return []


class ChefRoom(models.Model):
    STATUS_CHOICES = [
        ('WAITING', 'Oyuncu bekleniyor'),
        ('GENERATING', 'Yemek hazırlanıyor'),
        ('IN_PROGRESS', 'Malzemeler seçiliyor'),
        ('JUDGING', 'Değerlendiriliyor'),
        ('FINISHED', 'Bitti'),
        ('ABANDONED', 'Terk edildi'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    room_code = models.CharField(max_length=12, unique=True, db_index=True)
    host = models.ForeignKey(
        'ChefPlayer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='hosted_rooms',
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='WAITING'
    )
    duration_seconds = models.PositiveSmallIntegerField(default=DEFAULT_DURATION)
    total_rounds = models.PositiveSmallIntegerField(default=DEFAULT_TOTAL_ROUNDS)
    cuisine = models.CharField(
        max_length=20, choices=CUISINE_CHOICES, default=DEFAULT_CUISINE
    )
    round_number = models.PositiveIntegerField(default=0)

    # All dishes for the match, generated in one AI request. ``round_number``
    # indexes the current entry (1-based), so the next dish is at that index.
    prepared_rounds = models.JSONField(default=default_list, blank=True)
    match_scores = models.JSONField(default=dict, blank=True)

    dish_name = models.CharField(max_length=80, blank=True, default='')
    dish_description = models.CharField(max_length=400, blank=True, default='')
    dish_cuisine = models.CharField(max_length=60, blank=True, default='')
    image_prompt = models.CharField(max_length=400, blank=True, default='')

    # Server-side truth. ``options`` is what the browser receives (no is_true).
    true_ingredients = models.JSONField(default=default_list, blank=True)
    decoy_ingredients = models.JSONField(default=default_list, blank=True)
    options = models.JSONField(default=default_list, blank=True)

    winner = models.ForeignKey(
        'ChefPlayer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='wins',
    )
    result = models.JSONField(default=dict, blank=True)

    started_at = models.DateTimeField(null=True, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Master Chef {self.room_code}'

    def active_players(self):
        return self.players.all()

    def is_full(self):
        return self.players.count() >= MAX_PLAYERS

    def deadline_passed(self):
        return bool(self.deadline_at and timezone.now() >= self.deadline_at)


class ChefPlayer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    room = models.ForeignKey(
        ChefRoom, on_delete=models.CASCADE, related_name='players'
    )
    display_name = models.CharField(max_length=30)
    name_key = models.CharField(max_length=60)
    session_token_hash = models.CharField(max_length=64, unique=True)
    connected = models.BooleanField(default=False)
    connection_count = models.PositiveSmallIntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now)

    # Current round.
    selections = models.JSONField(default=default_list, blank=True)
    submitted = models.BooleanField(default=False)
    submitted_at = models.DateTimeField(null=True, blank=True)

    score = models.PositiveSmallIntegerField(null=True, blank=True)
    correct_count = models.PositiveSmallIntegerField(null=True, blank=True)
    wrong_count = models.PositiveSmallIntegerField(null=True, blank=True)
    missed_count = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ['joined_at']
        constraints = [
            models.UniqueConstraint(
                fields=['room', 'name_key'],
                name='masterchef_unique_player_name_per_room',
            ),
        ]

    def __str__(self):
        return f'{self.display_name} @ {self.room.room_code}'

    def reset_round(self):
        self.selections = []
        self.submitted = False
        self.submitted_at = None
        self.score = None
        self.correct_count = None
        self.wrong_count = None
        self.missed_count = None
