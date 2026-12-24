"""Module for a typed extension to SocketIO server and client."""

from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any, Concatenate

import socketio

from syng.messages import Message


def with_message[S, T, M: Message, **P](
    message_type: type[M],
) -> Callable[
    [Callable[Concatenate[S, str, M, P], Awaitable[T]]],
    Callable[Concatenate[S, str, dict[str, Any], P], Awaitable[T]],  # pyright: ignore[reportExplicitAny]
]:
    """Deserialise socketio data to a given message type.

    Arguments:
        message_type: Message type to deserialize

    Returns:
        Decorator to apply deserialization
    """

    def wrapper(
        func: Callable[Concatenate[S, str, M, P], Awaitable[T]],
    ) -> Callable[Concatenate[S, str, dict[str, Any], P], Awaitable[T]]:  # pyright: ignore[reportExplicitAny]
        async def inner(
            self: S,
            sid: str,
            data: dict[str, Any],  # pyright: ignore[reportExplicitAny]
            /,
            *args: P.args,
            **kwargs: P.kwargs,
        ) -> T:
            return await func(self, sid, message_type.deserialize(data), *args, **kwargs)

        return inner

    return wrapper


class TypedAsyncServer(socketio.AsyncServer):
    """Typeaware SocketIO Server.

    Instead of emiting messages as dicts, each message type is properly defined.
    """

    async def emit_message(self, message: Message, room: str) -> None:
        """Sends a message to a client.

        Arguments:
            message: The message to send
            room: The room to send the message to
        """
        await self.emit(message.message_name(), asdict(message), room=room)
