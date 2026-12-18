from django.core.management.base import BaseCommand, CommandError

from apps.coins import tasks


class Command(BaseCommand):
    help = "Reconcile pending payments with the gateways and wallets with the ledger."

    def add_arguments(self, parser):
        parser.add_argument("what", choices=["payments", "wallets", "all"], default="all",
                            nargs="?")
        parser.add_argument("--older-than", type=int, default=10,
                            help="payments: only those pending for this many minutes")

    def handle(self, *args, **opts):
        failed = False
        if opts["what"] in ("payments", "all"):
            self.stdout.write(f"payments: {tasks.reconcile_payments(opts['older_than'])}")
        if opts["what"] in ("wallets", "all"):
            result = tasks.reconcile_wallets()
            self.stdout.write(f"wallets: checked {result['checked']}, drift {len(result['drift'])}")
            for user_id, problems in result["drift"].items():
                self.stderr.write(f"  {user_id}: {problems}")
            failed = bool(result["drift"])
        if failed:
            raise CommandError("Wallet balances differ from the ledger.")
