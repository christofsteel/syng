from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Self

from syng.entry import Entry
from syng.room import PublicConfig
from syng.song_queue import Queue


@dataclass
class Message(ABC, ValidatedDataClass):
    """Baseclass for Messages."""


@dataclass
class StateMessage(Message):
    """Message containing the current (public) state of a room."""

    queue: list[Entry]
    waiting_room: list[Entry]
    recent: list[Entry]
    config: PublicConfig
    locked: bool
    playing: bool
