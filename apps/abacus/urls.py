from django.urls import path

from .views import AnswerView, CourseView

urlpatterns = [
    path("", CourseView.as_view(), name="abacus-course"),
    path("lessons/<slug:lesson>/answer/", AnswerView.as_view(), name="abacus-answer"),
]
