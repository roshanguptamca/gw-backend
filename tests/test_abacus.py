from django.contrib.auth import get_user_model
from django.urls import reverse

import pytest
from rest_framework.test import APIClient

LESSONS = {
    "lower-beads": 3,
    "upper-bead": 5,
    "combine-beads": 8,
    "clear-the-frame": 0,
    "tens-and-ones": 42,
    "add-without-exchange": 31 + 2,
    "exchange-five": 4 + 2,
    "exchange-ten": 19 + 1,
    "borrow-ten": 63 - 8,
    "add-hundreds": 268 + 47,
    "equal-groups": 16 * 4,
    "split-groups": 84 // 4,
    "partial-products": 24 * 16,
    "partial-quotients": 288 // 12,
    "mixed-operations": (24 * 12) - 19,
    "mental-frame": 128 + 47 - 39,
}


@pytest.fixture
def family():
    user_model = get_user_model()
    user = user_model.objects.create_user(username="abacus-family", email="abacus-family@example.com")
    client = APIClient()
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_course_requires_an_account():
    client = APIClient()
    assert client.get(reverse("abacus-course")).status_code == 403
    answer_url = reverse("abacus-answer", args=["lower-beads"])
    assert client.post(answer_url, {"answer": 3}, format="json").status_code == 403


@pytest.mark.django_db
def test_catalog_is_complete_and_bilingual(family):
    response = family.get(reverse("abacus-course"))
    assert response.status_code == 200
    course = response.json()
    assert course["completed"] == []
    assert [level["id"] for level in course["levels"]] == ["first-steps", "beginner", "intermediate", "advanced"]
    lessons = [lesson for level in course["levels"] for lesson in level["lessons"]]
    assert len(lessons) == len(LESSONS)
    assert set(LESSONS) == {lesson["id"] for lesson in lessons}
    for lesson in lessons:
        assert set(lesson) == {"id", "title", "instruction", "question", "example"}
        for field in ("title", "instruction", "question", "example"):
            assert set(lesson[field]) == {"en", "nl"}
            assert all(lesson[field].values())


@pytest.mark.django_db
@pytest.mark.parametrize(("lesson", "expected"), LESSONS.items())
def test_every_lesson_records_only_correct_answers_and_is_idempotent(family, lesson, expected):
    url = reverse("abacus-answer", args=[lesson])
    assert family.post(url, {"answer": expected + 1}, format="json").json() == {"correct": False}
    assert family.get(reverse("abacus-course")).json()["completed"] == []
    for _ in range(2):
        assert family.post(url, {"answer": expected}, format="json").json() == {"correct": True}
    assert family.get(reverse("abacus-course")).json()["completed"] == [lesson]


@pytest.mark.django_db
def test_progress_is_private_and_invalid_answers_are_rejected(family):
    lesson_url = reverse("abacus-answer", args=["lower-beads"])
    for value in (None, -1, 10000, "invalid", 3.5):
        assert family.post(lesson_url, {"answer": value}, format="json").status_code == 400
    assert family.post(reverse("abacus-answer", args=["missing"]), {"answer": 3}, format="json").status_code == 404
    assert family.post(lesson_url, {"answer": 3}, format="json").json() == {"correct": True}
    other = get_user_model().objects.create_user(username="another-family", email="another-family@example.com")
    family.force_login(other)
    assert family.get(reverse("abacus-course")).json()["completed"] == []
