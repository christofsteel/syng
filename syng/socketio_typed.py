from dataclasses import asdict

import socketio

from syng.messages import Message, StateMessage


class TypedAsyncServer(socketio.AsyncServer):
    async def emit_message(self, name: str, message: Message, room: str):
        await self.emit(name, asdict(message), room=room)

    async def emit_state(self, message: StateMessage, room: str):
        await self.emit_message("state", message, room)
