from django.contrib import admin
from django.urls import path, include
from django.http import HttpResponse
import os
from django.conf import settings

def favicon_view(request):
    for base in [
        os.path.join(settings.BASE_DIR, 'attendance', 'static', 'img'),
        os.path.join(settings.BASE_DIR, 'staticfiles', 'img')
    ]:
        ico_path = os.path.join(base, 'favicon.ico')
        if os.path.exists(ico_path):
            with open(ico_path, 'rb') as f:
                response = HttpResponse(f.read(), content_type='image/x-icon')
                response['Cache-Control'] = 'public, max-age=86400'
                return response
    return HttpResponse(status=404)

def favicon_png_view(request):
    for base in [
        os.path.join(settings.BASE_DIR, 'attendance', 'static', 'img'),
        os.path.join(settings.BASE_DIR, 'staticfiles', 'img')
    ]:
        png_path = os.path.join(base, 'favicon-32x32.png')
        if os.path.exists(png_path):
            with open(png_path, 'rb') as f:
                response = HttpResponse(f.read(), content_type='image/png')
                response['Cache-Control'] = 'public, max-age=86400'
                return response
    return HttpResponse(status=404)

urlpatterns = [
    path('favicon.ico', favicon_view, name='favicon'),
    path('favicon.png', favicon_png_view, name='favicon_png'),
    path('admin/', admin.site.urls),
    path('', include('attendance.urls')),
]
