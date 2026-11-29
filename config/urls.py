from django.contrib import admin
from django.urls import path, include
from django.views.generic.base import RedirectView
from django.templatetags.static import static

urlpatterns = [
    path('favicon.ico', RedirectView.as_view(url=static('img/favicon.ico'), permanent=True)),
    path('admin/', admin.site.urls),
    path('', include('attendance.urls')),
]
