"""
Run BEFORE migrating the new constraints. Dry run by default.

    python manage.py accounts_data_check            # report only
    python manage.py accounts_data_check --apply    # normalise phones to +265..., fix double primaries

It reads ONLY columns that exist before the migration (values()), so it works against the old
schema. It reports what needs a HUMAN decision and never guesses:
  * usernames that differ only by case (uniq_username_ci)
  * the same number VERIFIED on two accounts (uniq_verified_phone)
  * the same number twice on one account (uniq_phone_per_user)
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db.models import Count
from django.db.models.functions import Lower

from accounts.models import PhoneNumber, User
from accounts.phones import to_e164

FIELDS = ("id", "user_id", "number", "is_verified", "is_primary")


class Command(BaseCommand):
    help = "Check (and optionally normalise) account data before the new constraints."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write the safe fixes.")

    def handle(self, *args, apply=False, **options):
        problems = 0

        dup_names = (
            User.objects.annotate(n=Lower("username")).values("n").annotate(c=Count("id")).filter(c__gt=1).order_by()
        )
        for row in dup_names:
            problems += 1
            ids = list(User.objects.filter(username__iexact=row["n"]).values_list("pk", "username"))
            self.stdout.write(f"USERNAME differs only by case: {ids}  -> rename one by hand")

        by_number, to_fix = defaultdict(list), 0
        for phone in PhoneNumber.objects.values(*FIELDS):
            e164 = to_e164(phone["number"])
            if e164 and e164 != phone["number"]:
                to_fix += 1
                if apply:
                    PhoneNumber.objects.filter(pk=phone["id"]).update(number=e164)
            by_number[e164 or phone["number"]].append(phone)
        self.stdout.write(f"Phone numbers to normalise: {to_fix}{'' if apply else ' (dry run)'}")

        for number, rows in by_number.items():
            if sum(p["is_verified"] for p in rows) > 1:
                problems += 1
                self.stdout.write(f"PHONE verified on several accounts: {number} -> {[p['user_id'] for p in rows]}")
            owners = defaultdict(int)
            for p in rows:
                owners[p["user_id"]] += 1
            for user_id, count in owners.items():
                if count > 1:
                    problems += 1
                    self.stdout.write(f"PHONE duplicated on one user: user {user_id}, {number} -> delete the extra rows by hand")

        doubles = (
            PhoneNumber.objects.filter(is_primary=True).values("user_id").annotate(c=Count("id")).filter(c__gt=1).order_by()
        )
        for row in doubles:
            problems += 1
            self.stdout.write(f"User {row['user_id']} has several primary numbers")
            if apply:
                ids = list(PhoneNumber.objects.filter(user_id=row["user_id"], is_primary=True).order_by("id").values_list("id", flat=True))
                PhoneNumber.objects.filter(pk__in=ids[1:]).update(is_primary=False)

        self.stdout.write(self.style.SUCCESS(f"Done. Items needing attention: {problems}"))