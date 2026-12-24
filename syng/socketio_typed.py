"""Module for a typed extension to SocketIO server and client."""

from dataclasses import asdict

import socketio

from syng.messages import Message, StateMessage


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
