import mimetypes

from django.apps import AppConfig
from django.conf import settings


class PrincpalConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'princpal'

    def ready(self):
        if settings.DEBUG:
            # Windows may classify .mjs as text/plain in the development server.
            mimetypes.add_type('application/javascript', '.mjs')
