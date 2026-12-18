from django.apps import AppConfig


class CoinsConfig(AppConfig):
    name = "apps.coins"
    label = "coins"
    verbose_name = "COINS"

    def ready(self):
        from . import receivers  # noqa: F401
