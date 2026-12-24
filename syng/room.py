"""Module for handling a single room."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Self

from syng.entry import Entry
from syng.safeload import validate_get, validate_get_or_None, validate_get_or_raise
from syng.song_queue import Queue


@dataclass
class PublicConfig:
    """Public information about the configuration for a room."""

    preview_duration: int
    last_song: datetime | None
    waiting_room_policy: str | None
    max_songs_per_person: int
    allow_collab_mode: bool


@dataclass
class RoomConfig:
    """Configuration object, containing the information the server needs to know about the room.

    In case a new playback client connects to a room, these values can be
    overwritten.

    Attributes:
        sources: A dictionary mapping the name of the used sources to their
            instances.
        sources_prio: A list defining the order of the search results.
        config: Various configuration options for the client:
            * `secret` (`str`): The secret for the room. Used to log in as an admin on the
                webclient or reconnect a playbackclient
            * `preview_duration` (`Optional[int]`): The duration in seconds the
                playback client shows a preview for the next song. This is accounted for
                in the calculation of the ETA for songs later in the queue.
            * `last_song` (`Optional[datetime]`): A timestamp, defining the end of the queue.
            * `waiting_room_policy` (Optional[str]): One of:
                - `forced`, if a performer is already in the queue, they are put in the
                        waiting room.
                - `optional`, if a performer is already in the queue, they have the option
                            to be put in the waiting room.
                - `None`, performers are always added to the queue.
            * `max_songs_per_person`, defines the maximum songs a performer can have in the
                queue at any given time. If None, this feature is deactivated.
            * `allow_collab_mode` (`bool`): True if users can tag their entries with
                collaboration requests.

    """

    secret: str
    preview_duration: int
    last_song: datetime | None
    waiting_room_policy: str | None
    max_songs_per_person: int
    allow_collab_mode: bool

    def public_config(self) -> PublicConfig:
        """Generate a room config without private fields.

        Returns:
            PublicConfig
        """
        return PublicConfig(
            preview_duration=self.preview_duration,
            last_song=self.last_song,
            waiting_room_policy=self.waiting_room_policy,
            max_songs_per_person=self.max_songs_per_person,
            allow_collab_mode=self.allow_collab_mode,
        )

    @classmethod
    def from_data(cls, data: dict[str, str | int | bool]) -> Self:
        """Create a configuration from a dictionary.

        The dictionary must at least have a "secret". The fields are (runtime) typechecked.
        If the dictionary has data of the wrong type, a fallback value will be set.

        Defaults:
            preview_duration: 3
            last_song: None
            waiting_room_policy: None
            max_songs_per_person: 0
            allow_collab_mode: True

        Arguments:
            data: Input dictionary

        Returns:
            A RoomConfig with the fields set according to the dictionary.
        """
        secret = validate_get_or_raise(data, "secret", str)
        preview_duration = validate_get(data, "preview_duration", 3, int)
        last_song_float = validate_get_or_None(data, "last_song", str)
        last_song = datetime.fromisoformat(last_song_float) if last_song_float is not None else None

        max_songs_per_person = validate_get(data, "max_songs_per_person", 0, int)
        waiting_room_policy = validate_get_or_None(data, "waiting_room_policy", str)
        allow_collab_mode = validate_get(data, "allow_collab_mode", True, bool)

        return cls(
            secret,
            preview_duration,
            last_song,
            waiting_room_policy,
            max_songs_per_person,
            allow_collab_mode,
        )


@dataclass
class Room:
    """Representation of a single room.

    Participants are managed by the SocketIO-Server. This Object contains the configuration and the
    current state of a room.

    Attributes:
        queue: The Songqueue
        waiting_room: The waiting room
        recent: Previously played songs
        playback_sid: The sid of the playback client
        room_config: The configuration of the room
        locked: Marks if the room is currently locked
        playing: Marks if a song is currently playing
        last_seen: Timestamp of the last activity in the room
    """

    queue: Queue
    waiting_room: list[Entry]
    recent: list[Entry]
    sid: str
    room_config: RoomConfig
    locked: bool
    playing: bool
    last_seen: datetime = field(init=False, default_factory=datetime.now)
