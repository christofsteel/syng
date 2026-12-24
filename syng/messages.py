"""Shared messages between client and server."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import override

from syng.entry import Entry
from syng.room import PublicConfig
from syng.validated_dataclass import ValidatedDataClass


@dataclass
class Message(ABC, ValidatedDataClass):
    """Baseclass for Messages."""

    @abstractmethod
    def message_name(self) -> str:
        """Name of the message."""


@dataclass
class AppendMessage(Message):
    """Message to append an Entry to the Queue."""

    ident: str
    source: str
    performer: str
    uid: str | None = field(default=None)
    duration: int | str = field(default=180)
    artist: str | None = field(default=None)
    title: str | None = field(default=None)
    album: str = field(default="Unknown")
    collab_mode: str | None = field(default=None)

    @override
    def message_name(self) -> str:
        return "append"


@dataclass
class StateMessage(Message):
    """Message containing the current (public) state of a room."""

    queue: list[Entry]
    waiting_room: list[Entry]
    recent: list[Entry]
    config: PublicConfig
    locked: bool
    playing: bool

    @override
    def message_name(self) -> str:
        return "state"
