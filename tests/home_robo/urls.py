from django.urls import include, path

urlpatterns = [path("api/robo/v1/", include("apps.home_robo.urls"))]
