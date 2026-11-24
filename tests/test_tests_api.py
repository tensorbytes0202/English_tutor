"""The admin portal's tests: basic (from a lesson), scenario based and custom, and the students taking them."""
from datetime import datetime

import pytest

from test_admin_api import LESSON, make_class, make_student


QUESTIONS = [{"prompt": "What did you do yesterday?"}, {"prompt": "Where did you go?", "answer": "I went to the park."}]


def make_test(client, class_id, students=(), **changes):
    body = {"class_id": class_id, "title": "Past tense", "kind": "custom", "questions": QUESTIONS, "student_ids": list(students), **changes}
    return client.post("/api/admin/tests", json=body)


def test_a_custom_test_keeps_its_questions_and_expected_answers_in_order_and_its_students(client):
    c = make_class(client)
    a, b = make_student(client, c, "Diya"), make_student(client, c, "Kabir")
    test_id = make_test(client, c, [b]).json()["id"]
    got = client.get(f"/api/admin/tests/{test_id}").json()
    assert got["questions"] == [{"prompt": "What did you do yesterday?", "answer": ""}, {"prompt": "Where did you go?", "answer": "I went to the park."}]
    assert got["student_ids"] == [b] and got["class_name"] == "Class 6B"
    listed = client.get("/api/admin/tests").json()[0]
    assert (listed["questions"], listed["students"], listed["kind"]) == (2, 1, "custom") and a not in got["student_ids"]


def test_a_scenario_test_needs_a_scenario_and_a_basic_test_needs_a_known_lesson(client):
    c = make_class(client)
    assert make_test(client, c, kind="scenario").status_code == 422
    assert make_test(client, c, kind="scenario", scenario="You are at a restaurant.").status_code == 201
    assert make_test(client, c, kind="basic").status_code == 422
    assert make_test(client, c, kind="basic", lesson_id="nope").status_code == 422
    assert make_test(client, c, kind="basic", lesson_id=LESSON).status_code == 201


def test_lesson_questions_come_with_the_answer_each_one_expects(client):
    questions = client.get(f"/api/admin/lessons/{LESSON}/questions").json()["questions"]
    fix = next(q for q in questions if q["prompt"].startswith("Say this sentence correctly:"))
    assert len(questions) >= 4 and fix == {"prompt": "Say this sentence correctly: My brother go to school by bus.", "answer": "My brother goes to school by bus."}
    choice = next(q for q in questions if "Say the correct one:" in q["prompt"])
    assert choice["answer"] and choice["answer"] in choice["prompt"]  # the right option
    assert any(q["answer"] == "" for q in questions)  # an open question has no single right answer
    assert client.get("/api/admin/lessons/nope/questions").status_code == 404


@pytest.mark.parametrize("changes", [{"questions": []}, {"questions": [{"prompt": "  "}]}, {"title": " "}, {"questions": [{"prompt": "x" * 201}]},
                                     {"questions": ["Plain text is not a question"]}, {"kind": "quiz"}])
def test_an_invalid_test_is_rejected(client, changes):
    c = make_class(client)
    assert make_test(client, c, **changes).status_code == 422


def test_only_students_of_the_class_can_be_in_its_test(client):
    a, b = make_class(client, "Class 6B"), make_class(client, "Class 6A")
    outsider = make_student(client, b, "Kabir")
    assert make_test(client, a, [outsider]).status_code == 422
    test_id = make_test(client, a).json()["id"]
    assert client.post(f"/api/admin/tests/{test_id}/students", json={"student_ids": [outsider]}).status_code == 422


def test_students_can_be_added_to_and_removed_from_a_test(client):
    c = make_class(client)
    a, b = make_student(client, c, "Diya"), make_student(client, c, "Kabir")
    test_id = make_test(client, c, [a]).json()["id"]
    assert client.post(f"/api/admin/tests/{test_id}/students", json={"student_ids": [a, b]}).json() == {"students": 2}
    assert client.delete(f"/api/admin/tests/{test_id}/students/{a}").status_code == 204
    assert client.get(f"/api/admin/tests/{test_id}").json()["student_ids"] == [b]
    assert client.delete(f"/api/admin/tests/{test_id}/students/{a}").status_code == 404


def test_a_test_can_be_changed_and_deleted(client):
    c = make_class(client)
    test_id = make_test(client, c).json()["id"]
    body = {"class_id": c, "title": "Restaurant", "kind": "scenario", "scenario": "Order food.", "questions": [{"prompt": "What would you like?"}], "student_ids": []}
    assert client.put(f"/api/admin/tests/{test_id}", json=body).status_code == 200
    got = client.get(f"/api/admin/tests/{test_id}").json()
    assert (got["title"], got["kind"], got["questions"], got["scenario"]) == ("Restaurant", "scenario", [{"prompt": "What would you like?", "answer": ""}], "Order food.")
    assert client.delete(f"/api/admin/tests/{test_id}").status_code == 204
    assert client.get(f"/api/admin/tests/{test_id}").status_code == 404


def test_removing_a_student_takes_them_out_of_their_tests(client):
    c = make_class(client)
    a = make_student(client, c)
    make_test(client, c, [a])
    client.delete(f"/api/admin/students/{a}")
    assert client.get("/api/admin/tests").json()[0]["students"] == 0


def test_only_admins_manage_tests(anonymous):
    assert anonymous.get("/api/admin/tests").status_code == 401
    assert anonymous.post("/api/admin/tests", json={}).status_code == 401


def test_a_tests_results_carry_its_name_on_the_students_dashboard(client):
    from admin import db
    c = make_class(client)
    a = make_student(client, c)
    test_id = make_test(client, c, [a]).json()["id"]
    with db.connect() as conn:
        conn.execute("insert into assessments (student_id, lesson_id, correct, total, taken_at) values (?, ?, 1, 1, ?)",
                     (a, f"test-{test_id}", datetime.now().isoformat(timespec="seconds")))
    recent = client.get(f"/api/admin/students/{a}/dashboard").json()["recent"]
    assert recent[0]["title"] == "Test: Past tense"
