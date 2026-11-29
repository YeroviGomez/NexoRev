"""
URL configuration for NexoRev project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.conf import settings
from django.conf.urls.static import static
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import include, path
from princpal import views as principal_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('media/<path:path>', principal_views.media_file_view, name='media_file'),
    path('login/', include('login.urls')),
    path('', include('login.urls')),
    path('registro/', include('crear_cuenta.urls')),
    path('principal/api/notificaciones/', include('notificaciones.urls')),
    path('principal/', include('princpal.urls')),
    path('ajustes/', include('ajustes.urls')),
    path('mensajeria/', include('mensajeria.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += staticfiles_urlpatterns()
