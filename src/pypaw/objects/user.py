from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from pypaw.objects.base import PAWObject


@dataclass
class User(PAWObject):
    id: Optional[str] = None
    login_id: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    state: Optional[str] = None
    is_environment_admin: Optional[bool] = None
    last_login: Optional[str] = None

    ALIASES = {
        "login_id": ("loginId", "login", "userName"),
        "name": ("displayName", "name", "fullName"),
        "state": ("status", "state"),
        "is_environment_admin": ("isEnvironmentAdmin",),
        "last_login": ("lastLogin",),
    }


@dataclass
class Group(PAWObject):
    id: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None

    # the user admin API names groups by displayName (PAW 2.1.25)
    ALIASES = {
        "id": ("id", "groupId"),
        "name": ("displayName", "name", "groupName"),
    }
