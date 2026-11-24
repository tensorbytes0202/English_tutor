"""Tokens that let a browser or the tutor join a LiveKit room, each with only the rights its role needs.

student  sends one microphone, cannot listen to anyone (children must not hear each other's mics)
board    the classroom display and speakers: listens (the tutor's voice), sends nothing
teacher  listens and manages the room (mute or remove anyone)
tutor    the AI: listens to every student, speaks, manages the room
"""
import os
from datetime import timedelta

from livekit import api

from core import config

ROLES = {
    "student": ({"can_publish": True, "can_subscribe": False, "can_publish_data": True, "can_publish_sources": ["microphone"]}, timedelta(hours=3)),
    "board": ({"can_publish": False, "can_subscribe": True, "can_publish_data": False}, timedelta(hours=12)),
    "teacher": ({"can_publish": False, "can_subscribe": True, "can_publish_data": True, "room_admin": True}, timedelta(hours=12)),
    "tutor": ({"can_publish": True, "can_subscribe": True, "can_publish_data": True, "can_publish_sources": ["microphone"], "room_admin": True}, timedelta(hours=12)),
}


def room_name(class_id):
    """LIVEKIT_ROOM_PREFIX keeps servers that share one LiveKit project (a laptop and the school server, say) out of each other's
    rooms: two tutors in one room would throw each other out."""
    return f"{os.getenv('LIVEKIT_ROOM_PREFIX', '')}class-{class_id}"


def mint(role, identity, room, name=""):
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    grants, lifetime = ROLES[role]
    _, key, secret = config.livekit()
    return (api.AccessToken(key, secret).with_identity(identity).with_name(name or identity).with_ttl(lifetime)
            .with_grants(api.VideoGrants(room_join=True, room=room, **grants)).to_jwt())
