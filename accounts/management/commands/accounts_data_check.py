"""
Run BEFORE migrating the new constraints (usernames, phones). Dry run by default.

    python manage.py accounts_data_check            # report only
    python manage.py accounts_data_check --apply    # normalise phones to +265..., fix double primaries

Reports what needs a HUMAN decision (the command never guesses):
  * usernames that differ only by case (uniq_username_ci)
  * the same number VERIFIED on two accounts (uniq_verified_phone)
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db.models import Count
from django.db.models.functions import Lower

from accounts.models import PhoneNumber, User
from accounts.phones import to_e164


class Command(BaseCommand):
    help = "Check (and optionally normalise) account data before the new constraints."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write the safe fixes.")

    def handle(self, *args, apply=False, **options):
        problems = 0

        dup_names = User.objects.annotate(n=Lower("username")).values("n").annotate(c=Count("id")).filter(c__gt=1)
        for row in dup_names:
            problems += 1
            ids = list(User.objects.filter(username__iexact=row["n"]).values_list("pk", "username"))
            self.stdout.write(f"USERNAME differs only by case: {ids}  -> rename one by hand")

        by_number = defaultdict(list)
        fixed = 0
        for phone in PhoneNumber.objects.all():
            e164 = to_e164(phone.number)
            if e164 and e164 != phone.number:
                fixed += 1
                if apply:
                    PhoneNumber.objects.filter(pk=phone.pk).update(number=e164)
            by_number[e164 or phone.number].append(phone)
        self.stdout.write(f"Phone numbers to normalise: {fixed}{'' if apply else ' (dry run)'}")

        for number, rows in by_number.items():
            if sum(p.is_verified for p in rows) > 1:
                problems += 1
                self.stdout.write(f"PHONE verified on several accounts: {number} -> {[p.user_id for p in rows]}")
            owners = defaultdict(list)
            for p in rows:
                owners[p.user_id].append(p)
            for user_id, mine in owners.items():
                if len(mine) > 1:
                    problems += 1
                    self.stdout.write(f"PHONE duplicated on one user: user {user_id}, {number} -> delete the extra rows by hand")

        for user_id in PhoneNumber.objects.filter(is_primary=True).values("user").annotate(c=Count("id")).filter(c__gt=1).values_list("user", flat=True):
            problems += 1
            self.stdout.write(f"User {user_id} has several primary numbers")
            if apply:
                keep = PhoneNumber.objects.filter(user_id=user_id, is_primary=True).order_by("id").first()
                PhoneNumber.objects.filter(user_id=user_id, is_primary=True).exclude(pk=keep.pk).update(is_primary=False)

        self.stdout.write(self.style.SUCCESS(f"Done. Items needing attention: {problems}"))