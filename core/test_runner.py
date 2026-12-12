import copy
import logging.config

from django.conf import settings
from django.test.runner import DiscoverRunner
from django.test.utils import override_settings


class TestRunner(DiscoverRunner):
    """Test defaults: no rate limiting (dummy cache), in-memory push, quiet logs.

    Tests that check these features turn them back on with override_settings.
    """

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        # Quiet console in tests. Done via settings (not just the live handler) so a
        # second django.setup() (e.g. importing config.asgi) keeps it quiet.
        # assertLogs attaches its own handler, so log assertions still work.
        quiet = copy.deepcopy(settings.LOGGING)
        quiet["handlers"]["console"]["level"] = "CRITICAL"
        self._overrides = override_settings(
            LOGGING=quiet,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}},
            CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
        )
        self._overrides.enable()
        logging.config.dictConfig(quiet)

    def teardown_test_environment(self, **kwargs):
        self._overrides.disable()
        super().teardown_test_environment(**kwargs)
