"""
Repair command (SDD §4.3: "a recompute command repairs any drift").

    python manage.py recompute_balances                 # dry run: report drift only
    python manage.py recompute_balances --apply         # fix balances + rebuild allocations
    python manage.py recompute_balances --org 3 --apply # one business only

Covers customers (balance + allocations) and suppliers (balance).
Dry run is the default so nothing changes by accident.
"""
from django.core.management.base import BaseCommand

from customers.models import Customer
from customers.services import refresh_customer
from suppliers.models import Supplier


class Command(BaseCommand):
    help = "Report (and optionally fix) drift in cached customer and supplier balances."

    def add_arguments(self, parser):
        parser.add_argument("--org", type=int, help="Only this organization id.")
        parser.add_argument(
            "--apply", action="store_true",
            help="Write the fixes. Without this flag nothing is changed.",
        )

    def handle(self, *args, org=None, apply=False, **options):
        customers = Customer.objects.all()
        suppliers = Supplier.objects.all()
        if org:
            customers = customers.filter(organization_id=org)
            suppliers = suppliers.filter(organization_id=org)

        drifted = 0

        for c in customers.iterator():
            expected = c.calculate_balance()
            if c.outstanding_balance != expected:
                drifted += 1
                self.stdout.write(
                    f"customer #{c.pk} {c.name}: stored {c.outstanding_balance} -> {expected}"
                )
            if apply:
                refresh_customer(c)  # also rebuilds allocations

        for s in suppliers.iterator():
            expected = s.calculate_balance()
            if s.outstanding_balance != expected:
                drifted += 1
                self.stdout.write(
                    f"supplier #{s.pk} {s.name}: stored {s.outstanding_balance} -> {expected}"
                )
            if apply:
                s.update_balance()

        verb = "fixed" if apply else "found (dry run, nothing changed)"
        self.stdout.write(self.style.SUCCESS(f"Balances with drift {verb}: {drifted}"))