"""Module for the Server.

The server listens for incoming connections from playback clients and web
clients via the socket.io protocol.

It manages multiple independent rooms, each with its own queue and configuration.
If configured, the server can be in private mode, where only playback clients with
a valid registration key can connect.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import os
import random
import string
import subprocess
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import asdict
from json.decoder import JSONDecodeError
from typing import Any, Concatenate, cast, final

import socketio
from aiohttp import web
from glin_profanity import Filter
from socketio.exceptions import ConnectionRefusedError

from syng import SYNG_PROTOCOL_VERSION, SYNG_VERSION, __version__, jsonencoder
from syng.entry import Entry
from syng.log import logger
from syng.result import Result
from syng.room import Room, RoomConfig
from syng.song_queue import Queue

DEFAULT_CONFIG = {
    "preview_duration": 3,
    "waiting_room_policy": None,
    "max_songs_per_person": 1,
    "allow_collab_mode": True,
    "last_song": None,
}


def with_room[T, **P](
    handler: Callable[Concatenate[Server, Room, str, P], Awaitable[T]],
) -> Callable[Concatenate[Server, str, P], Awaitable[T]]:
    """Inject the state in the call of a handler function.

    The state will be the first argument of the given handler function.

    Args:
        handler: Handler, where the state is injected.

    Returns:
        The decorated handler.

    """

    async def wrapper(self: Server, sid: str, /, *args: P.args, **kwargs: P.kwargs) -> T:
        async with self.sio.session(sid) as session:
            room_code: str = session["room"]
        room = self.rooms[room_code]
        return await handler(self, room, sid, *args, **kwargs)

    return wrapper


def admin[T, **P](
    handler: Callable[Concatenate[Server, str, P], Awaitable[T]],
) -> Callable[Concatenate[Server, str, P], Awaitable[T]]:
    """Only allow admin connections for the handler.

    If not on an admin connection, an error is send back.

    Args:
        handler: The handler to decorate

    Returns:
        The decorated handler

    """

    async def wrapper(self: Server, sid: str, /, *args: P.args, **kwargs: P.kwargs) -> Any:
        async with self.sio.session(sid) as session:
            room = session["room"]
            if room not in self.rooms or not await self.is_admin(self.rooms[room], sid):
                await self.sio.emit("err", {"type": "NO_ADMIN"}, sid)
                return
        return await handler(self, sid, *args, **kwargs)

    return wrapper


def playback[T, **P](
    handler: Callable[Concatenate[Server, str, P], Awaitable[T]],
) -> Callable[Concatenate[Server, str, P], Awaitable[T]]:
    """Only allow playback connections for the handler.

    If the client is not a playback client, the handler is not called.

    Args:
        handler: The handler to decorate

    Returns:
        The decorated handler

    """

    async def wrapper(self: Server, sid: str, /, *args: Any, **kwargs: Any) -> Any:
        async with self.sio.session(sid) as session:
            room = session["room"]
        state = self.rooms[room]
        if sid != state.sid:
            return
        return await handler(self, sid, *args, **kwargs)

    return wrapper


# @dataclass
# class Client:
#    """Client object, containing the information the server needs to know about the client.
#
#    In case a new playback client connects to a room, these values can be
#    overwritten.
#
#    Attributes:
#        sources: A dictionary mapping the name of the used sources to their
#            instances.
#        sources_prio: A list defining the order of the search results.
#        config: Various configuration options for the client:
#            * `secret` (`str`): The secret for the room. Used to log in as an admin on the
#                webclient or reconnect a playbackclient
#            * `preview_duration` (`Optional[int]`): The duration in seconds the
#                playback client shows a preview for the next song. This is accounted for
#                in the calculation of the ETA for songs later in the queue.
#            * `last_song` (`Optional[float]`): A timestamp, defining the end of the queue.
#            * `waiting_room_policy` (Optional[str]): One of:
#                - `forced`, if a performer is already in the queue, they are put in the
#                        waiting room.
#                - `optional`, if a performer is already in the queue, they have the option
#                            to be put in the waiting room.
#                - `None`, performers are always added to the queue.
#            * `max_songs_per_person`, defines the maximum songs a performer can have in the
#                queue at any given time. If None, this feature is deactivated.
#            * `allow_collab_mode` (`bool`): True if users can tag their entries with
#                collaboration requests.
#
#    """
#
#    config: dict[str, Any]
#
#
# @dataclass
# class State:
#    """Representation of the state of a room/session.
#
#    Attributes:
#        queue: A queue of :py:class:`syng.entry.Entry` objects. New songs
#            are appended to this, and if a playback client requests a song, it is
#            taken from the top.
#        waiting_room: Contains the Entries, that are hold back, until a
#            specific song is finished.
#        recent: A list of already played songs in order.
#        sid: The socket.io session id of the (unique) playback client. Once
#            a new playback client connects to a room (with the correct secret),
#            this will be swapped with the new sid.
#        client: The config for the playback client
#        last_seen: Timestamp of the last connected client. Used to determine
#            if a room is still in use.
#        locked: If the queue is currently locked.
#        playing: Indicates, if the Playback client is currently playing
#
#    """
#
#    queue: Queue
#    waiting_room: list[Entry]
#    recent: list[Entry]
#    sid: str
#    client: Client
#    last_seen: datetime.datetime = field(init=False, default_factory=datetime.datetime.now)
#    locked: bool
#    playing: bool


@final
class Server:
    """Server class, handling the rooms, their queues and connections."""

    def __init__(self, root_folder: str, registration_keyfile: str | None, private: bool) -> None:
        """Initialize the internal SocketIO server.

        Args:
            root_folder: the root folder of the web client
            registration_keyfile: the file containing the registration keys
            private: if the server is private

        """
        self.sio = socketio.AsyncServer(
            cors_allowed_origins="*", logger=True, engineio_logger=False, json=jsonencoder
        )
        self.app = web.Application()
        self._initialize_app(root_folder, registration_keyfile, private)
        self.runner = web.AppRunner(self.app)

        self.admin_app = web.Application()
        self.admin_runner = web.AppRunner(self.admin_app)

        self.rooms: dict[str, Room] = {}
        self.sio.attach(self.app)
        self.register_handlers()

    def _initialize_app(
        self, root_folder: str, registration_keyfile: str | None, private: bool
    ) -> None:
        if registration_keyfile:
            self.app["registration-keyfile"] = registration_keyfile
        self.app["root_folder"] = root_folder
        _ = self.app.add_routes([web.static("/assets/", os.path.join(root_folder, "assets/"))])
        _ = self.app.router.add_route("*", "/", self.root_handler)
        _ = self.app.router.add_route("*", "/{room}", self.root_handler)
        _ = self.app.router.add_route("*", "/{room}/", self.root_handler)
        try:
            git_proc = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"], stdout=subprocess.PIPE
            )
            git_sha = git_proc.stdout.decode("utf8").strip()
        except FileNotFoundError:
            git_sha = ""

        if not git_sha:
            git_sha = "unknown"

        self.app["commit"] = git_sha
        self.app["type"] = "private" if private else "public"

        self.app.cleanup_ctx.append(self.background_tasks)

    def _initialize_admin_app(self) -> None:
        _ = self.admin_app.router.add_route("*", "/", self.admin_handler)

    def register_handlers(self) -> None:
        """Register each message to their accompaning handler."""
        self.sio.on("lock_queue", self.handle_lock_queue)
        self.sio.on("get-state", self.handle_get_state)
        self.sio.on("waiting-room-append", self.handle_waiting_room_append)
        self.sio.on("show-config", self.handle_show_config)
        self.sio.on("update-config", self.handle_update_config)
        self.sio.on("append", self.handle_append)
        self.sio.on("meta-info", self.handle_meta_info)
        self.sio.on("get-first", self.handle_get_first)
        self.sio.on("waiting-room-to-queue", self.handle_waiting_room_to_queue)
        self.sio.on("queue-to-waiting-room", self.handle_queue_to_waiting_room)
        self.sio.on("pop-then-get-next", self.handle_pop_then_get_next)
        self.sio.on("remove-room", self.handle_remove_room)
        self.sio.on("skip-current", self.handle_skip_current)
        self.sio.on("move-to", self.handle_move_to)
        self.sio.on("move-up", self.handle_move_up)
        self.sio.on("skip", self.handle_skip)
        self.sio.on("disconnect", self.handle_disconnect)
        self.sio.on("connect", self.handle_connect)
        self.sio.on("search", self.handle_search)
        self.sio.on("search-results", self.handle_search_results)
        self.sio.on("import-queue", self.handle_import_queue)
        self.sio.on("client-msg", self.handle_client_msg)
        self.sio.on("media-control", self.handle_media_control)
        self.sio.on("set-playing", self.handle_set_playing)

    async def is_admin(self, room: Room, sid: str) -> bool:
        """Check if a given sid is an admin in a room.

        Args:
            room: The room to check.
            sid: The session id to check

        Returns:
            True if the sid is an admin in the room, False otherwise

        """
        if room.sid == sid:
            return True
        async with self.sio.session(sid) as session:
            return "admin" in session and session["admin"]

    async def root_handler(self, request: web.Request) -> web.StreamResponse:
        """Handle the index and favicon requests.

        If the path of the request ends with "/favicon.ico" return the favicon,
        if it ends with ".version", it shows information on the server version,
        otherwise the index.html. This way the javascript can read the room code
        from the url.

        Args:
            request: Webrequest from aiohttp

        Returns:
            Either the favicon or the index.html

        """
        if request.path.endswith("/favicon.ico"):
            return web.FileResponse(os.path.join(self.app["root_folder"], "favicon.ico"))
        if request.path.endswith(".version"):
            return web.json_response(
                data={"version": __version__, "commit": self.app.get("commit")}
            )
        return web.FileResponse(os.path.join(self.app["root_folder"], "index.html"))

    def get_number_connections(self) -> int:
        """Get the number of connections to the server.

        Returns:
            The number of connections

        """
        num = 0
        for namespace in self.sio.manager.get_namespaces():
            for room in self.sio.manager.rooms[namespace]:
                for _participant in self.sio.manager.get_participants(namespace, room):
                    num += 1
        return num

    def get_connections(self) -> dict[str, dict[str, list[tuple[str, str]]]]:
        """Get all connections to the server.

        Returns:
            A dictionary mapping namespaces to rooms and participants.

        """
        connections: dict[str, dict[str, list[tuple[str, str]]]] = {}
        for namespace in self.sio.manager.get_namespaces():
            connections[namespace] = {}
            for room in self.sio.manager.rooms[namespace]:
                connections[namespace][room] = []
                for participant in self.sio.manager.get_participants(namespace, room):
                    connections[namespace][room].append(participant)
        return connections

    async def get_clients(self, room: str) -> list[dict[str, Any]]:
        """Get all clients in a room.

        Args:
            room: The room to get the number of clients for

        Returns:
            A list of dicts with keys "sid", "type" and "admin", representing all clients in a room

        """
        clients: list[dict[str, Any]] = []
        for sid, _client_id in self.sio.manager.get_participants("/", room):
            client: dict[str, Any] = {}
            client["sid"] = sid
            if sid == self.rooms[room].sid:
                client["type"] = "playback"
            else:
                client["type"] = "web"
            client["admin"] = await self.is_admin(self.rooms[room], sid)
            clients.append(client)
        return clients

    async def admin_handler(self, _request: web.Request) -> web.Response:
        """Handle requests to the internal admin endpoint for the server.

        Args:
            _request: Unused

        Returns:
            A JSON-String with metadata of the currently connected clients and existing rooms.

        """
        rooms = [
            {
                "room": room_code,
                "sid": room.sid,
                "last_seen": room.last_seen.isoformat(),
                "queue": room.queue.to_list(),
                "waiting_room": room.waiting_room,
                "clients": await self.get_clients(room_code),
            }
            for room_code, room in self.rooms.items()
        ]
        info_dict = {
            "version": __version__,
            "hash": self.app.get("commit"),
            "protocol_version": SYNG_PROTOCOL_VERSION,
            "num_connections": self.get_number_connections(),
            "connections": self.get_connections(),
            "rooms": rooms,
        }
        return web.json_response(info_dict, dumps=jsonencoder.dumps)

    async def broadcast_state(self, room: Room) -> None:
        """Send the state of a room to all participants in a room.

        Args:
            room: The room to broadcast in

        """
        async with self.sio.session(room.sid) as session:
            room_code = cast(str, session["room"])

        await self.send_state(room, room_code)

    async def log_to_playback(self, room: Room, msg: str, level: str = "info") -> None:
        """Log a message to the playback client.

        This is used to inform the playback client of errors or other messages.

        Args:
            room: The room
            msg: The message to send
            level: loglevel

        """
        await self.sio.emit("msg", {"msg": msg, "type": level}, room=room.sid)

    async def send_message(self, msg: str, sid: str) -> None:
        """Send a message to some client.

        Args:
            msg: The message to send
            sid: The recepient of the message

        """
        await self.sio.emit("msg", {"msg": msg}, room=sid)

    async def send_state(self, room: Room, sid: str) -> None:
        """Send the current state (queue and recent-list) to sid.

        This sends a "state" message. This can be received either by the playback
        client, a web client or the whole room.

        If it is send to a playback client, it will be handled by the
        :py:func:`syng.client.handle_state` function.

        Args:
            room: The room of the state to send
            sid: The recepient of the "state" message

        """
        safe_config = {
            k: v for k, v in asdict(room.room_config).items() if k not in ["secret", "key"]
        }

        await self.sio.emit(
            "state",
            {
                "queue": room.queue,
                "recent": room.recent,
                "waiting_room": room.waiting_room,
                "config": safe_config,
                "locked": room.locked,
                "playing": room.playing,
            },
            room=sid,
        )

    @with_room
    async def handle_get_state(self, room: Room, sid: str) -> None:
        """Handle the "get-state" message.

        Sends the current state to whoever requests it. This failes if the sender
        is not part of any room.

        Args:
            room: The room with the state
            sid: The initial sender, and therefore recepient of the "state" message

        """
        await self.send_state(room, sid)

    @with_room
    async def handle_waiting_room_append(
        self, room: Room, sid: str, data: dict[str, Any]
    ) -> str | None:
        """Append a song to the waiting room.

        This should be called from a web client. Appends the entry, that is encoded
        within the data to the waiting room of the room the client is currently
        connected to.

        Args:
            room: The room to append to.
            sid: The session id of the client sending this request
            data: A dictionary encoding the entry, that should be added to the
                waiting room.

        Returns:
            The uuid of the added entry or None if the entry could not be added

        """
        if not room.room_config.allow_collab_mode:
            data["collab_mode"] = None

        if data.get("collab_mode") not in ["solo", "group", "duet"]:
            data["collab_mode"] = None

        entry = Entry(
            ident=data["ident"],
            source=data["source"],
            duration=data.get("duration", 180),
            title=data.get("title"),
            artist=data.get("artist"),
            album=data.get("album", "Unknown"),
            performer=data["performer"],
            collab_mode=data.get("collab_mode"),
            incomplete_data=True,
        )

        if (
            "uid" not in data
            or room.room_config.max_songs_per_person == 0
            or (
                (
                    data["uid"] is not None
                    and len(list(room.queue.find_by_uid(data["uid"])))
                    < room.room_config.max_songs_per_person
                )
                or (
                    data["uid"] is None
                    and len(list(room.queue.find_all_by_name(data["performer"])))
                    < room.room_config.max_songs_per_person
                )
            )
        ):
            await self.append_to_queue(room, entry, sid)
            return None

        entry.uid = data["uid"]

        room.waiting_room.append(entry)
        await self.broadcast_state(room)
        await self.sio.emit(
            "get-meta-info",
            entry,
            room=room.sid,
        )
        return str(entry.uuid)

    async def append_to_queue(self, room: Room, entry: Entry, report_to: str | None = None) -> None:
        """Append a song to the queue for a given session.

        Checks, if the computed start time is before the configured end time of the
        event, and reports an error, if the end time is exceeded.

        Args:
            room: The room with the queue.
            entry: The entry that contains the song.
            report_to: If an error occurs, who to report to.

        """
        first_song = room.queue.try_peek()
        if first_song is None or first_song.started_at is None:
            start_time = datetime.datetime.now().timestamp()
        else:
            start_time = first_song.started_at

        start_time = room.queue.fold(
            lambda item, time: time + item.duration + room.room_config.preview_duration + 1,
            start_time,
        )

        if (
            (report_to is None or not await self.is_admin(room, report_to))
            and room.room_config.last_song is not None
            and room.room_config.last_song.timestamp() < start_time
        ):
            if report_to is not None:
                await self.sio.emit(
                    "err",
                    {
                        "type": "QUEUE_FULL",
                        "end_time": room.room_config.last_song,
                    },
                    room=report_to,
                )
            return

        room.queue.append(entry)
        await self.broadcast_state(room)

        await self.sio.emit(
            "get-meta-info",
            entry,
            room=room.sid,
        )

    @admin
    @with_room
    async def handle_media_control(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Forward media control messages to Playback client.

        Control command is stored in data['command']. Possible values are:

            - play
            - pause

        Args:
            room: The room of the playback client
            sid: The session id of the client sending this request
            data: A dict with a string value of 'command'

        """
        if "command" not in data:
            await self.send_message("'command' not in data", sid)
            return
        if data["command"] not in ["play", "pause"]:
            await self.send_message("command not play or pause", sid)
            return

        await self.sio.emit("media-control", {"command": data["command"]}, room=room.sid)

    @playback
    @with_room
    async def handle_set_playing(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Handle the "set_playing" message.

        Set the playing state to the contents of data['playing'].

        Args:
            room: The room to change the state
            sid: The session id of the client sending this request.
            data: A dictionary with a `playing` key.

        """
        if "playing" not in data or type(data["playing"]) is not bool:
            await self.log_to_playback(room, "Incomplete set-playing message", level="error")
            return

        room.playing = data["playing"]
        await self.broadcast_state(room)

    @admin
    @with_room
    async def handle_lock_queue(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Locks or unlocks the queue.

        When the queue is locked, no entries can be added.
        A truthy value of data['locked'] locks the queue, a falsey value unlocks it.

        Args:
            room: The room to lock the queue in
            sid: The session id of the client sending this request
            data: A dict with a boolean enty of 'locked'.

        """
        if "locked" not in data:
            await self.log_to_playback(room, "Incompatible call to lock queue", "warning")
            return

        if data["locked"]:
            room.locked = True
        elif not data["locked"]:
            room.locked = False
        await self.broadcast_state(room)

    @admin
    @with_room
    async def handle_show_config(self, room: Room, sid: str) -> None:
        """Send the public config to webclient.

        This will only be send if the client is on an admin connection.

        Args:
            room: The room to return the config for
            sid: The session id of the client sending this request

        """
        await self.sio.emit(
            "config",
            asdict(room.room_config),
            sid,
        )

    @admin
    @with_room
    async def handle_update_config(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Forward an updated config from an authorized webclient to the playback client.

        This is currently untrested and should be used with caution.

        Args:
            room: The room to update the config of
            sid: The session id of the client sending this request
            data: A dictionary encoding the new configuration

        """
        try:
            config = jsonencoder.loads(data["config"])
            await self.sio.emit(
                "update_config",
                DEFAULT_CONFIG | config,
                room.sid,
            )
            room.room_config = RoomConfig.from_data(DEFAULT_CONFIG | config)
        except JSONDecodeError:
            await self.sio.emit("err", {"type": "JSON_MALFORMED"}, room=sid)

    @with_room
    async def handle_append(self, room: Room, sid: str, data: dict[str, Any]) -> str | None:
        """Handle the "append" message.

        This should be called from a web client. Appends the entry, that is encoded
        within the data to the room the client is currently connected to. An entry
        constructed this way, will be given a UUID, to differentiate it from other
        entries for the same song. Additionally an id of the web client is saved
        for that entry.

        Appending is denied if:
            - The queue is locked
            - The entry would exceed the `last_song` time
            - The performers name contains profanity
            - The performers name is too long (>50 chars)
            - The number of songs for that performer exceeds the maximum number of songs in queue.

        If the appending happens on an admin connection, the first two do not apply.
        If the entry is denied, the user is informed by an "err" message.

        Otherwise the song is added to the queue. And all connected clients (web
        and playback client) are informed of the new state with a "state" message.

        Since some properties of a song can only be accessed on the playback
        client, a "get-meta-info" message is send to the playback client. This is
        handled there with the :py:func:`syng.client.handle_get_meta_info`
        function.

        Args:
            room: The room to append the song to
            sid: The session id of the client sending this request
            data: A dictionary encoding the entry, that should be added to the
                queue.

        Returns:
            The uuid of the added entry or None if the entry could not be added

        """
        if room.locked and not await self.is_admin(room, sid):
            await self.sio.emit(
                "err",
                {"type": "QUEUE_LOCKED"},
                room=sid,
            )
            return None

        if len(data["performer"]) > 50:
            await self.sio.emit("err", {"type": "NAME_LENGTH", "name": data["performer"]}, room=sid)
            return None

        if Filter().is_profane(data["performer"]):
            await self.sio.emit("err", {"type": "PROFANITY", "name": data["performer"]}, room=sid)
            return None

        if not room.room_config.allow_collab_mode:
            data["collab_mode"] = None

        if data.get("collab_mode") not in ["solo", "group", "duet"]:
            data["collab_mode"] = None

        entry = Entry(
            ident=data["ident"],
            source=data["source"],
            duration=data.get("duration", 180),
            title=data.get("title"),
            artist=data.get("artist"),
            album=data.get("album", "Unknown"),
            performer=data["performer"],
            collab_mode=data.get("collab_mode"),
            incomplete_data=True,
        )

        if room.room_config.max_songs_per_person > 0:
            songs_in_queue = list(room.queue.find_all_by_name(entry.performer))

            if len(songs_in_queue) >= room.room_config.max_songs_per_person:
                old_entries = [
                    {
                        "artist": old_entry.artist,
                        "title": old_entry.title,
                        "performer": old_entry.performer,
                    }
                    for old_entry in songs_in_queue
                ]
                await self.sio.emit(
                    "ask_for_waitingroom",
                    {
                        "current_entry": entry,
                        "old_entries": old_entries,
                    },
                    room=sid,
                )
                return None

        logger.debug(f"Appending {entry} to queue in room {room.sid}")
        entry.uid = data.get("uid")

        await self.append_to_queue(room, entry, sid)
        return str(entry.uuid)

    @playback
    @with_room
    async def handle_meta_info(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Handle the "meta-info" message.

        Updated a :py:class:syng.entry.Entry`, that is encoded in the data
        parameter, in the queue, that belongs to the room the requesting client
        belongs to, with new meta data, that is send from the playback client.

        Afterwards send the updated queue to all members of the room.

        Args:
            room: The room to update the metainfo in
            sid: The session id of the client sending this request.
            data: A dictionary encoding the entry to update (already with the
                new metadata)

        """
        room.queue.update(
            data["uuid"],
            lambda item: item.update(**data["meta"], incomplete_data=False),
        )

        entry = room.queue.find_by_uuid(data["uuid"])
        if entry is not None:
            if not data.get("valid", False):
                await self.log_to_playback(
                    room, f"Entry {entry.ident} is not valid.", level="error"
                )
                await room.queue.remove(entry)
        else:
            for entry in room.waiting_room:
                if entry.uuid == data["uuid"] or str(entry.uuid) == data["uuid"]:
                    entry.update(**data["meta"], incomplete_data=False)

        await self.broadcast_state(room)

    @playback
    @with_room
    async def handle_get_first(self, room: Room, sid: str) -> None:
        """Handle the "get-first" message.

        This message is send by the playback client, once it has connected. It
        should only be send for the initial song. Each subsequent song should be
        requestet with a "pop-then-get-next" message (See
        :py:func:`handle_pop_then_get_next`).

        If no songs are in the queue for this room, this function waits until one
        is available, then notes its starting time and sends it back to the
        playback client in a "play" message. This will be handled by the
        :py:func:`syng.client.handle_play` function.

        Args:
            room: The room of the queue
            sid: The session id of the requesting client

        """
        current = await room.queue.peek()
        current.started_at = datetime.datetime.now().timestamp()

        await self.sio.emit("play", current, room=sid)

    @admin
    @with_room
    async def handle_queue_to_waiting_room(
        self, room: Room, sid: str, data: dict[str, Any]
    ) -> None:
        """Handle the "queue-to-waiting" message.

        If on an admin-connection, removes a song from the queue and appends it to
        the waiting room. If the performer has only equal or less entry in the queue than the
        allowed songs in the queue, this function returns without modifying the data.

        Args:
            room: The room for the change
            sid: The session id of the requesting client
            data: dictionary containing at least the uuid of the entry.

        """
        entry = room.queue.find_by_uuid(data["uuid"])
        if entry is not None:
            performer_entries = list(room.queue.find_all_by_name(entry.performer))
            if (
                room.room_config.max_songs_per_person == 0
                or room.room_config.max_songs_per_person >= len(performer_entries)
            ):
                await self.log_to_playback(
                    room,
                    f"Not adding {entry} to waiting room. Performer has only "
                    f"{len(performer_entries)} entries in the queue",
                    level="warning",
                )
                return
            await room.queue.remove(entry)
            room.waiting_room.append(entry)
            await self.broadcast_state(room)

    @admin
    @with_room
    async def handle_waiting_room_to_queue(
        self, room: Room, sid: str, data: dict[str, Any]
    ) -> None:
        """Handle the "waiting-room-to-queue" message.

        If on an admin-connection, removes a song from the waiting room and appends it to
        the queue.

        Args:
            room: The room of the change
            sid: The session id of the requesting client
            data: Dictionary containing at least the uuid of the entry.

        """
        entry = next(
            (wr_entry for wr_entry in room.waiting_room if str(wr_entry.uuid) == data["uuid"]),
            None,
        )
        if entry is not None:
            room.waiting_room.remove(entry)
            await self.append_to_queue(room, entry, sid)

    async def add_songs_from_waiting_room(self, room: Room) -> None:
        """Add all songs from the waiting room, that should be added to the queue.

        If max_songs_per_person is not set, this exits immediatly.

        A song should be added if there are less than the maximum amount of songs for that performer
        in the queue.

        This should be called every time a song leaves the queue.

        Args:
            room: The room holding the queue.

        """
        if room.room_config.max_songs_per_person == 0:
            return

        wrs_to_remove = []
        for wr_entry in room.waiting_room:
            songs_in_queue = list(room.queue.find_all_by_name(wr_entry.performer))
            if len(songs_in_queue) < room.room_config.max_songs_per_person:
                await self.append_to_queue(room, wr_entry)
                wrs_to_remove.append(wr_entry)

        for wr_entry in wrs_to_remove:
            room.waiting_room.remove(wr_entry)

    async def discard_first(self, room: Room) -> Entry:
        """Get the first element of the queue and handle resulting triggers.

        This function is used to get the first element of the queue, and handle
        the resulting triggers. This includes adding songs from the waiting room,
        and updating the state of the room.

        This function waits until at least one element is in the queue.

        Args:
            room: The room to get the first element from.

        Returns:
            First element of the queue.

        """
        old_entry = await room.queue.popleft()

        await self.add_songs_from_waiting_room(room)

        room.recent.append(old_entry)
        room.last_seen = datetime.datetime.now()

        return old_entry

    @playback
    @with_room
    async def handle_pop_then_get_next(self, room: Room, sid: str) -> None:
        """Handle the "pop-then-get-next" message.

        This function acts similar to the :py:func:`handle_get_first` function. The
        main difference is, that prior to sending a song to the playback client,
        the first element of the queue is discarded.

        Afterwards it follows the same steps as the handler for the "play" message,
        get the first element of the queue, annotate it with the current time,
        update everyones state and send the entry it to the playback client in a
        "play" message. This will be handled by the
        :py:func:`syng.client.handle_play` function.

        Args:
            room: The room to get the next song from.
            sid: The session id of the requesting playback client

        """
        await self.discard_first(room)
        await self.broadcast_state(room)

        current = await room.queue.peek()
        current.started_at = datetime.datetime.now().timestamp()
        await self.broadcast_state(room)

        await self.sio.emit("play", current, room=sid)

    def check_registration(self, key: str) -> bool:
        """Check if a given key is in the registration keyfile.

        This is used to authenticate a client, if the server is in private mode.

        Args:
            key: The key to check

        Returns:
            True if the key is in the registration keyfile, False otherwise

        """
        with open(self.app["registration-keyfile"], encoding="utf8") as f:
            raw_keys = f.readlines()
            keys = [key[:64] for key in raw_keys]

            return key in keys

    async def check_client_version(self, client_version: tuple[int, int, int], sid: str) -> bool:
        """Check if a given version is compatible with the server.

        If versions mismatch, but protocols are compatible, sends a warning to the client.

        Args:
            client_version: The version to check
            sid: session, to send the result of the check

        Returns:
            True if the version is compatible

        Raises:
            ConnectionRefusedError: if the protocol versions mismatch.

        """
        if client_version < SYNG_PROTOCOL_VERSION:
            await self.sio.emit(
                "msg",
                {"type": "error", "msg": "Client is incompatible and outdated. Please update."},
                room=sid,
            )
            await self.sio.emit(
                "client-registered",
                {"success": False, "room": None, "reason": "PROTOCOL_VERSION"},
                room=sid,
            )
            raise ConnectionRefusedError("Client is incompatible and outdated. Please update.")

        if client_version > SYNG_VERSION:
            await self.sio.emit(
                "msg",
                {"type": "warning", "msg": "Server is outdated. Please update."},
                room=sid,
            )

        if client_version < SYNG_VERSION:
            await self.sio.emit(
                "msg",
                {"type": "warning", "msg": "Client is compatible but outdated. Please update."},
                room=sid,
            )
        return True

    @admin
    @with_room
    async def handle_import_queue(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Handle the "import-queue" message.

        This will add entries to the queue and waiting room from the client.

        The data dictionary should have the following keys:
            - `queue`, a list of entries to import into the queue
            - `waiting_room`, a list of entries to import into the waiting room

        Args:
            room: The room to import the queue in
            sid: The session id of the client sending this request
            data: A dictionary with the keys described above

        """
        queue_entries = [Entry(**entry) for entry in data.get("queue", [])]
        waiting_room_entries = [Entry(**entry) for entry in data.get("waiting_room", [])]
        recent_entries = [Entry(**entry) for entry in data.get("recent", [])]

        room.queue.extend(queue_entries)
        room.waiting_room.extend(waiting_room_entries)
        room.recent.extend(recent_entries)

        await self.broadcast_state(room)

    @admin
    async def handle_remove_room(self, sid: str) -> None:
        """Handle the "remove-room" message.

        This will remove the room from the server, delete all associated data and disconnect all
        connected clients.
        This is only available on an admin connection.

        Args:
            sid: The session id of the client sending this request

        """
        async with self.sio.session(sid) as session:
            room = cast(str, session["room"])
        if room not in self.rooms:
            await self.sio.emit(
                "msg",
                {"type": "error", "msg": f"Room {room} does not exist."},
                room=sid,
            )
            return

        await self.sio.emit("room-removed", {"room": room}, room=sid)
        for client, _ in self.sio.manager.get_participants("/", room):
            await self.sio.leave_room(client, room)
            await self.sio.disconnect(client)
        del self.rooms[room]
        logger.info("Removed room %s", room)

    async def handle_connect(
        self, sid: str, environ: dict[str, Any], auth: None | dict[str, Any] = None
    ) -> None:
        """Handle the "connect" message.

        This is called, when a client connects to the server. It will register the
        client and send the initial state of the room to the client.

        Args:
            sid: The session id of the requesting client.
            environ: Unused
            auth: Authentication of the client (admin, playback, webclient)

        Raises:
            ConnectionRefusedError: If no auth is provided

        """
        logger.debug("Client %s connected", sid)
        if auth is None or "type" not in auth:
            raise ConnectionRefusedError("No authentication data provided. Please register first.")

        match auth["type"]:
            case "playback":
                await self.register_playback_client(sid, auth)
            case "web":
                await self.register_web_client(sid, auth)

    async def register_web_client(self, sid: str, auth: dict[str, Any]) -> None:
        """Register a connection as a webclient.

        This adds the connection to a room. If ``secret`` is part of the auth, and it matches the
        secert of the room, the connection is marked as an admin connection.

        Args:
            sid: The sid, that tries to register
            auth: A dictionary, that can contain a secret and should contain a room

        Raises:
            ConnectionRefusedError: If the room does not exist.

        """
        if auth["room"] in self.rooms:
            logger.info("Client %s registered for room %s", sid, auth["room"])
            async with self.sio.session(sid) as session:
                session["room"] = auth["room"]
                await self.sio.enter_room(sid, session["room"])
            state = self.rooms[session["room"]]
            await self.send_state(state, sid)
            is_admin: bool = False
            if "secret" in auth:
                is_admin = auth.get("secret") == state.room_config.secret
                async with self.sio.session(sid) as session:
                    session["admin"] = is_admin
            await self.sio.emit("admin", is_admin, room=sid)
        else:
            logger.warning(
                "Client %s tried to register for non-existing room %s", sid, auth["room"]
            )
            raise ConnectionRefusedError(
                f"Room {auth['room']} does not exist. Please register first."
            )

    async def register_playback_client(self, sid: str, data: dict[str, Any]) -> None:
        """Register a new playback client and create a new room if necessary.

        The data dictionary should have the following keys:
            - `room` (Optional), the requested room
            - `config`, an dictionary of initial configurations
            - `queue`, a list of initial entries for the queue. The entries are
                        encoded as a dictionary.
            - `recent`, a list of initial entries for the recent list. The entries
                        are encoded as a dictionary.
            - `secret`, the secret of the room
            - `version`, the version of the client as a triple of integers
            - `key`, a registration key given out by the server administrator

        This will register a new playback client to a specific room. If there
        already exists a playback client registered for this room, this
        playback client will be replaced if and only if, the new playback
        client has the same secret.

        If the server is private, abort, if the given key is not in the
        registration keyfile.

        If no room is provided, a fresh room id is generated.

        If the client provides a new room, or a new room id was generated, the
        server will create a new :py:class:`Room` object and associate it with
        the room id. The state will be initialized with a queue and recent
        list, an initial config as well as no sources (yet).

        In any case, the client will be notified of the success or failure, along
        with its assigned room key via a "client-registered" message. This will be
        handled by the :py:func:`syng.client.handle_client_registered` function.

        If it was successfully registerd, the client will be added to its assigend
        or requested room.

        Afterwards all clients in the room will be send the current state.

        Args:
            sid: The session id of the requesting playback client.
            data: A dictionary with the keys described above

        Raises:
            ConnectionRefusedError: If the server is marked as private and a wrong key is submitted,
                or if the client tries to connect to an existing room, but does not provide the
                correct secret.

        """
        if "version" not in data:
            await self.sio.emit(
                "client-registered",
                {"success": False, "room": None, "reason": "NO_VERSION"},
                room=sid,
            )
            return

        client_version = tuple(data["version"])
        if not await self.check_client_version(client_version, sid):
            return

        def gen_id(length: int = 4) -> str:
            client_id = "".join([random.choice(string.ascii_letters) for _ in range(length)])
            if client_id in self.rooms:
                client_id = gen_id(length + 1)
            return client_id

        if "key" in data["config"]:
            data["config"]["key"] = hashlib.sha256(data["config"]["key"].encode()).hexdigest()

        if self.app["type"] == "private" and (
            "key" not in data["config"] or not self.check_registration(data["config"]["key"])
        ):
            await self.sio.emit(
                "client-registered",
                {
                    "success": False,
                    "room": None,
                    "reason": "PRIVATE",
                },
                room=sid,
            )
            raise ConnectionRefusedError(
                "Private server, registration key not provided or invalid."
            )

        room: str = (
            data["config"]["room"]
            if "room" in data["config"] and data["config"]["room"]
            else gen_id()
        )
        async with self.sio.session(sid) as session:
            session["room"] = room

        if room in self.rooms:
            old_room: Room = self.rooms[room]
            if data["config"]["secret"] == old_room.room_config.secret:
                logger.info("Got new playback client connection for %s", room)
                old_room.sid = sid
                old_room.room_config = RoomConfig.from_data(DEFAULT_CONFIG | data["config"])

                await self.sio.enter_room(sid, room)
                await self.send_state(self.rooms[room], sid)
            else:
                logger.warning("Got wrong secret for %s", room)
                raise ConnectionRefusedError(f"Wrong secret for room {room}.")
        else:
            logger.info("Registered new playback client %s", room)
            initial_entries = [Entry(**entry) for entry in data["queue"]]
            initial_waiting_room = [Entry(**entry) for entry in data["waiting_room"]]
            initial_recent = [Entry(**entry) for entry in data["recent"]]

            self.rooms[room] = Room(
                queue=Queue(initial_entries),
                waiting_room=initial_waiting_room,
                recent=initial_recent,
                sid=sid,
                room_config=RoomConfig.from_data(DEFAULT_CONFIG | data["config"]),
                locked=data["config"].get("initial_queue_state", "Unlocked") == "Locked",
                playing=False,
            )

            await self.sio.enter_room(sid, room)
            await self.send_state(self.rooms[room], sid)

    @admin
    @with_room
    async def handle_skip_current(self, room: Room, sid: str) -> None:
        """Handle a "skip-current" message.

        If this comes from an admin connection, forward the "skip-current" message
        to the playback client. This will be handled by the
        :py:func:`syng.client.handle_skip_current` function.

        Args:
            room: The room to skip the song in.
            sid: The session id of the client, requesting.

        """
        old_entry = await self.discard_first(room)
        await self.sio.emit("skip-current", old_entry, room=room.sid)
        await self.broadcast_state(room)

    @admin
    @with_room
    async def handle_move_to(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Handle the "move-to" message.

        If on an admin connection, moves the entry specified in the data to the
        position specified in the data.

        Args:
            room: The room.
            sid: The session id of the client requesting.
            data: A dictionary with at least an "uuid" and a "target" entry

        """
        await room.queue.move_to(data["uuid"], data["target"])
        await self.broadcast_state(room)

    @admin
    @with_room
    async def handle_move_up(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Handle the "move-up" message.

        If on an admin connection, moves up the entry specified in the data by one
        place in the queue.

        Args:
            room: The room to make the change in.
            sid: The session id of the client requesting.
            data: A dictionary with at least an "uuid" entry
        """
        await room.queue.move_up(data["uuid"])
        await self.broadcast_state(room)

    @admin
    @with_room
    async def handle_skip(self, room: Room, sid: str, data: dict[str, Any]) -> None:
        """Handle the "skip" message.

        If on an admin connection, removes the entry specified by data["uuid"]
        from the queue or the waiting room. Triggers the waiting room.

        Args:
            room: The room with the skip.
            sid: The session id of the client requesting.
            data: A dictionary with at least an "uuid" entry.

        """
        entry = room.queue.find_by_uuid(data["uuid"])
        if entry is not None:
            logger.info("Skipping %s", entry)

            await self.add_songs_from_waiting_room(room)

            await room.queue.remove(entry)

        first_entry_index = None
        for idx, wr_entry in enumerate(room.waiting_room):
            if wr_entry.uuid == data["uuid"]:
                first_entry_index = idx
                break

        if first_entry_index is not None:
            logger.info(
                "Deleting %s from waiting room",
                room.waiting_room[first_entry_index],
            )
            del room.waiting_room[first_entry_index]
        await self.broadcast_state(room)

    async def handle_disconnect(self, sid: str) -> None:
        """Handle the "disconnect" message.

        This message is send automatically, when a client disconnets.

        Remove the client from its room.

        Args:
            sid: The session id of the client disconnecting

        """
        async with self.sio.session(sid) as session:
            room = session.get("room")
        if room is not None:
            await self.sio.leave_room(sid, room)

    @with_room
    async def handle_search(self, room: Room, sid: str, data: dict[str, Any]) -> str:
        """Handle the "search" message.

        Forwards the search to the playback client.

        To track searches between web client and playback client, a search id is created.

        The result will be send with a "search-results" message to the (web)
        client.

        Args:
            room: The room with the playback client.
            sid: The session id of the client requesting.
            data: A dictionary with at least a "query" entry.

        Returns:
            The search id

        """
        query = data["query"]
        search_id = uuid.uuid4()

        await self.sio.emit(
            "search", {"query": query, "sid": sid, "search_id": search_id}, room=room.sid
        )
        return str(search_id)

    @playback
    async def handle_search_results(self, sid: str, data: dict[str, Any]) -> None:
        """Handle the "search-results" message.

        This message is send by the playback client, once it has received search
        results. The results are send to the web client.

        The data dictionary should have the following keys:
            - `sid`, the session id of the web client (str)
            - `results`, a list of search results (list[dict[str, Any]])
            - `search_id`, the search id (str) (Optional)

        Args:
            sid: The session id of the playback client
            data: A dictionary with the keys described above

        """
        web_sid = data["sid"]
        search_id = data.get("search_id")

        results = [Result.from_dict(result) for result in data["results"]]

        await self.send_search_results(web_sid, results, search_id)

    @playback
    async def handle_client_msg(self, sid: str, data: dict[str, Any]) -> None:
        """Handle the ``client-msg`` message.

        This is used to send a message from the playback client to one or all web clients.
        The data dictionary should have the following keys:
            - `target_sid`, the target of the message
            - `type`, the loglevel of the message as an integer
            - `msg`, the content of the message

        Args:
            sid: The session id of the playback client
            data: A dictionary with the keys described above

        """
        logger.debug(msg=f"Client-msg: {sid}, {data}")
        if "target_sid" in data:
            await self.send_message(data.get("msg", ""), data["target_sid"])
        else:
            logger.log(level=data.get("type", 1), msg=f"Client-msg: {sid}, {data.get('msg')}")

    async def send_search_results(
        self, sid: str, results: list[Result], search_id: uuid.UUID | None
    ) -> None:
        """Send search results to a client.

        Args:
            sid: The session id of the client to send the results to.
            search_id: The id, that was generated for this search
            results: The search results to send.

        """
        await self.sio.emit(
            "search-results",
            {"results": results, "search_id": search_id},
            room=sid,
        )

    async def cleanup(self) -> None:
        """Clean up the unused playback clients.

        This runs every hour, and removes every client, that did not requested a song for four
        hours.
        """
        logger.info("Start Cleanup")
        to_remove: list[str] = []
        for sid, state in self.rooms.items():
            logger.debug("Client %s, last seen: %s", sid, str(state.last_seen))
            if state.last_seen + datetime.timedelta(hours=4) < datetime.datetime.now():
                logger.info("No activity for 4 hours, removing %s", sid)
                to_remove.append(sid)
        for sid in to_remove:
            await self.sio.disconnect(sid)
            del self.rooms[sid]

        # The internal loop counter does not use a regular timestamp, so we need to convert between
        # regular datetime and the async loop time
        now = datetime.datetime.now()

        next_run = now + datetime.timedelta(hours=1)
        offset = next_run.timestamp() - now.timestamp()
        loop_next = asyncio.get_event_loop().time() + offset

        logger.info("End cleanup, next cleanup at %s", str(next_run))
        asyncio.get_event_loop().call_at(loop_next, lambda: asyncio.create_task(self.cleanup()))

    async def background_tasks(
        self,
        iapp: web.Application,
    ) -> AsyncGenerator[None, None]:
        """Create all the background tasks.

        For now, this is only the cleanup task.

        Args:
            iapp: The web application

        Yields:
            Nothing. This is only implemented to wait

        """
        iapp["repeated_cleanup"] = asyncio.create_task(self.cleanup())

        yield

        iapp["repeated_cleanup"].cancel()
        await iapp["repeated_cleanup"]

    async def run_apps(self, host: str, port: int, admin_port: int | None) -> None:
        """Run the main and admin apps.

        This is used to run the main app and the admin app in parallel.

        Args:
            host: The host to bind to
            port: The port to bind to
            admin_port: The port for the admin interface, or None if not used

        """
        if admin_port:
            logger.info("Starting admin interface on port %d", admin_port)
            print(f"==== Admin Interface on {host}:{admin_port} ====")
            await self.admin_runner.setup()
            admin_site = web.TCPSite(self.admin_runner, host, admin_port)
            await admin_site.start()
        logger.info(
            "Starting main server on port %d (version: %s, commit: %s)",
            port,
            __version__,
            self.app.get("commit"),
        )
        print(f"==== Server on {host}:{port} ====")
        await self.runner.setup()
        site = web.TCPSite(self.runner, host, port)
        await site.start()

        while True:
            await asyncio.sleep(3600)

    def run(
        self,
        host: str,
        port: int,
        admin_port: int | None,
    ) -> None:
        """Run the server.

        Args:
            host: the host to bind to
            port: the port to bind to
            admin_port: the port for the admin interface
        """
        try:
            asyncio.run(
                self.run_apps(
                    host,
                    port,
                    admin_port,
                )
            )
        except KeyboardInterrupt:
            pass
        finally:
            logger.info("Shutting down server...")
            asyncio.run(self.runner.cleanup())
            asyncio.run(self.admin_runner.cleanup())
            logger.info("Server shut down.")


def run_server(
    log_level: str,
    host: str,
    port: int,
    admin_port: int | None,
    root_folder: str,
    registration_keyfile: str | None,
    private: bool,
) -> None:
    """Create and run the server.

    Args:
        log_level: loglevel (see `logging` Module)
        host: the host to bind to
        port: the port to bind to
        admin_port: the port for the admin interface
        root_folder: the root folder of the web client
        registration_keyfile: the file containing the registration keys
        private: if the server is private

    """
    loglevel = getattr(logging, log_level.upper(), logging.WARNING)
    logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    logger.setLevel(loglevel)
    server = Server(root_folder, registration_keyfile, private)
    server.run(host, port, admin_port)
