"""Per-account login limit, on top of the per-IP limit.

The per-IP limit ("auth" scope) can't stop a spread-out attack: many IPs, one
account. This one counts login attempts per username, whatever the IP, so a
single account can only be guessed at a few times a minute.
"""

from rest_framework.throttling import SimpleRateThrottle


class LoginUsernameThrottle(SimpleRateThrottle):
    scope = "login_username"

    def get_cache_key(self, request, view):
        username = request.data.get("username") if hasattr(request.data, "get") else None
        if not username or not isinstance(username, str):
            return None  # nothing to count; the per-IP limit still applies
        return self.cache_format % {"scope": self.scope, "ident": username.strip().lower()}
