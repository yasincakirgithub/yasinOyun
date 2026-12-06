from django.core.management.base import BaseCommand
from django.utils import timezone

from masterchef.models import ChefRoom


class Command(BaseCommand):
    help = 'Delete expired Master Chef rooms and all related data.'

    def handle(self, *args, **options):
        now = timezone.now()
        queryset = ChefRoom.objects.filter(expires_at__isnull=False, expires_at__lt=now)
        count = queryset.count()
        queryset.delete()
        self.stdout.write(
            self.style.SUCCESS(f'Deleted {count} expired Master Chef room(s).')
        )
