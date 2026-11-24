import jwt
import pytest

from core import config
from live import tokens


@pytest.fixture(autouse=True)
def livekit_env(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.setenv("LIVEKIT_API_KEY", "devkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 40)
    monkeypatch.delenv("APP_ENV", raising=False)


def read(token):
    return jwt.decode(token, "s" * 40, algorithms=["HS256"], options={"verify_aud": False})


def test_the_token_names_the_person_the_room_and_the_issuer():
    claims = read(tokens.mint("student", "student:7", "class-3", name="Diya"))
    assert claims["sub"] == "student:7" and claims["iss"] == "devkey" and claims["name"] == "Diya"
    assert claims["video"]["room"] == "class-3" and claims["video"]["roomJoin"] is True


def test_a_students_device_can_only_send_a_microphone():
    video = read(tokens.mint("student", "student:7", "class-3"))["video"]
    assert video["canPublish"] is True and video["canPublishSources"] == ["microphone"]
    assert not video.get("canSubscribe", True), "students must not be able to listen to each other"
    assert not video.get("roomAdmin")


def test_the_board_can_listen_but_not_speak():
    video = read(tokens.mint("board", "board:3", "class-3"))["video"]
    assert video["canSubscribe"] is True and not video.get("canPublish", False) and not video.get("roomAdmin")


def test_the_teacher_can_manage_the_room_but_not_publish_audio():
    video = read(tokens.mint("teacher", "teacher:asha", "class-3"))["video"]
    assert video["roomAdmin"] is True and video["canSubscribe"] is True and not video.get("canPublish", False)


def test_the_tutor_can_hear_speak_and_manage():
    video = read(tokens.mint("tutor", "tutor", "class-3"))["video"]
    assert video["canPublish"] is True and video["canSubscribe"] is True and video["roomAdmin"] is True


def test_a_token_only_works_in_its_own_room():
    assert read(tokens.mint("student", "student:7", "class-3"))["video"]["room"] != "class-4"


def test_tokens_expire_quickly_for_students_and_later_for_the_board():
    student, board = read(tokens.mint("student", "s", "r")), read(tokens.mint("board", "b", "r"))
    assert student["exp"] - student["nbf"] <= 3 * 3600 < board["exp"] - board["nbf"] <= 12 * 3600


def test_an_unknown_role_is_refused():
    with pytest.raises(ValueError):
        tokens.mint("admin", "x", "r")


def test_the_room_name_is_made_from_the_class():
    assert tokens.room_name(12) == "class-12"


def test_missing_settings_are_a_clear_error(monkeypatch):
    monkeypatch.delenv("LIVEKIT_API_SECRET")
    with pytest.raises(RuntimeError, match="LIVEKIT_API_SECRET"):
        config.livekit()


def test_production_refuses_the_development_key(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(RuntimeError, match="Production"):
        config.livekit()
    monkeypatch.setenv("LIVEKIT_API_KEY", "APIreal123")
    assert config.livekit()[1] == "APIreal123"
