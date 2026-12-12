"""Act as the payment gateway: send a correctly signed callback to a running server.

python manage.py send_recharge_callback <reference> --status success
python manage.py send_recharge_callback <reference> --status success --times 2   # duplicate
"""

import json
import urllib.error
import urllib.request

from django.core.management.base import BaseCommand

from wallet import webhooks


class Command(BaseCommand):
    help = "Send an HMAC-signed mock gateway callback for a recharge reference."

    def add_arguments(self, parser):
        parser.add_argument("reference")
        parser.add_argument("--status", choices=["success", "failed"], default="success")
        parser.add_argument("--url", default="http://localhost:8000/api/wallet/recharges/callback/")
        parser.add_argument("--times", type=int, default=1, help="Send the same callback N times")

    def handle(self, *args, reference, status, url, times, **options):
        body = json.dumps({"reference": reference, "status": status}).encode()
        for n in range(1, times + 1):
            headers = {"Content-Type": "application/json", **webhooks.signed_headers(body)}
            request = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request) as resp:
                    self.stdout.write(f"#{n} HTTP {resp.status} {resp.read().decode()}")
            except urllib.error.HTTPError as err:
                self.stdout.write(f"#{n} HTTP {err.code} {err.read().decode()}")
