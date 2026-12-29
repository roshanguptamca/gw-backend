from django.urls import path

from . import views

app_name = "home_robo"

urlpatterns = [
    path("devices/", views.Devices.as_view(), name="devices"),
    path("devices/<uuid:device_id>/", views.DeviceDetail.as_view(), name="device"),
    path("devices/<uuid:device_id>/capabilities/", views.Capabilities.as_view(), name="capabilities"),
    path("devices/<uuid:device_id>/commands/", views.Commands.as_view(), name="commands"),
    path("devices/<uuid:device_id>/heartbeat/", views.Heartbeat.as_view(), name="heartbeat"),
    path("devices/<uuid:device_id>/commands/claim/", views.Claim.as_view(), name="claim"),
    path("devices/<uuid:device_id>/events/", views.Events.as_view(), name="events"),
]
