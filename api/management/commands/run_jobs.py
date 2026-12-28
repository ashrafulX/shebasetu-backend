from django.core.management.base import BaseCommand

from api.jobs import run_all_jobs


class Command(BaseCommand):
    help = 'Run scheduled background jobs (outbox delivery, reminders, past appointment closure, overdue escalations).'

    def handle(self, *args, **options):
        summary = run_all_jobs()
        self.stdout.write(self.style.SUCCESS(f'Jobs completed: {summary}'))
