from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Self

from syng.entry import Entry
from syng.room import PublicConfig
from syng.song_queue import Queue


@dataclass
class Message(ABC):
    pass


@dataclass
class StateMessage(Message):
    queue: list[Entry]
    waiting_room: list[Entry]
    recent: list[Entry]
    config: PublicConfig
    locked: bool
    playing: bool
