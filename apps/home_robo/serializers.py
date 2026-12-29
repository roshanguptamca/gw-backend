from rest_framework import serializers

from .models import Command, Device

# These are virtual capabilities only. No driver or physical actuator is included.
ACTIONS = {
    "expression.set": ("expression", serializers.ChoiceField(choices=["idle", "happy", "listening", "speaking"])),
    "light.set": ("on", serializers.BooleanField()),
    "head.rotate": ("degrees", serializers.IntegerField(min_value=-30, max_value=30)),
    "movement.forward": ("duration_ms", serializers.IntegerField(min_value=100, max_value=500)),
    "movement.stop": (None, None),
    "audio.speak": ("text", serializers.CharField(max_length=240)),
    "camera.capture": (None, None),
    "sensor.distance": (None, None),
}


class CapabilitySerializer(serializers.Serializer):
    capabilities = serializers.ListField(
        child=serializers.ChoiceField(choices=list(ACTIONS)), max_length=len(ACTIONS), allow_empty=True
    )

    def validate_capabilities(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("Duplicate capabilities.")
        return value


class RegisterSerializer(CapabilitySerializer):
    name = serializers.CharField(max_length=80)


class DeviceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Device
        fields = ["id", "name", "capabilities", "enabled", "last_seen", "created_at"]
        read_only_fields = fields


class RegisterOutput(DeviceSerializer):
    device_token = serializers.CharField(read_only=True)

    class Meta(DeviceSerializer.Meta):
        fields = DeviceSerializer.Meta.fields + ["device_token"]


class CommandInput(serializers.Serializer):
    request_id = serializers.UUIDField()
    action = serializers.ChoiceField(choices=list(ACTIONS))
    parameters = serializers.DictField()
    ttl_ms = serializers.IntegerField(min_value=1000, max_value=30000, default=5000)

    def validate(self, attrs):
        key, field = ACTIONS[attrs["action"]]
        params = attrs["parameters"]
        if set(params) != ({key} if key else set()):
            raise serializers.ValidationError({"parameters": "Unexpected or missing parameters."})
        if key:
            attrs["parameters"] = {key: field.run_validation(params[key])}
        return attrs


class CommandSerializer(serializers.ModelSerializer):
    class Meta:
        model = Command
        fields = [
            "id",
            "request_id",
            "action",
            "parameters",
            "ttl_ms",
            "state",
            "created_at",
            "expires_at",
            "finished_at",
        ]
        read_only_fields = fields


class EventSerializer(serializers.Serializer):
    command_id = serializers.UUIDField()
    state = serializers.ChoiceField(choices=[Command.State.SUCCEEDED, Command.State.FAILED])
