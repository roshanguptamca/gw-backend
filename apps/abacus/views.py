from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .course import ANSWERS, catalog
from .models import Completion


class AnswerSerializer(serializers.Serializer):
    answer = serializers.IntegerField(min_value=0, max_value=9999)


class CourseView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        completions = Completion.objects.filter(user=request.user).values_list("lesson", flat=True)
        return Response({"levels": catalog(), "completed": list(completions)})


class AnswerView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, lesson):
        if lesson not in ANSWERS:
            return Response(status=status.HTTP_404_NOT_FOUND)
        submitted = AnswerSerializer(data=request.data)
        submitted.is_valid(raise_exception=True)
        correct = submitted.validated_data["answer"] == ANSWERS[lesson]
        if correct:
            Completion.objects.get_or_create(user=request.user, lesson=lesson)
        return Response({"correct": correct})
