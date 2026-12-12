from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import WebSocket

from .models import User, UserRole


@dataclass
class ChatUser:
    id: int
    username: str
    display_name: str
    role: UserRole

    @classmethod
    def from_model(cls, user: User) -> "ChatUser":
        return cls(user.id, user.username, user.display_name, UserRole(user.role))

    def public(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role.value,
        }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def chat_message(user: ChatUser, text: str) -> dict:
    return {"type": "message", "user": user.public(), "text": text, "time": now_iso()}


def system_message(text: str) -> dict:
    return {"type": "system", "text": text, "time": now_iso()}


def error_message(text: str) -> dict:
    return {"type": "error", "text": text, "time": now_iso()}


class ConnectionManager:
    def __init__(self) -> None:
        self.connections: dict[int, WebSocket] = {}
        self.users: dict[int, ChatUser] = {}

    async def connect(self, websocket: WebSocket, user: ChatUser) -> bool:
        previous = self.connections.get(user.id)
        self.connections[user.id] = websocket
        self.users[user.id] = user
        if previous is not None:
            await self._close(previous, 4001, "replaced")
            return False
        return True

    def disconnect(self, user_id: int, websocket: WebSocket) -> bool:
        if self.connections.get(user_id) is not websocket:
            return False
        self.connections.pop(user_id, None)
        self.users.pop(user_id, None)
        return True

    def find(self, username: str) -> ChatUser | None:
        username = username.lower()
        return next((u for u in self.users.values() if u.username.lower() == username), None)

    def online(self) -> list[dict]:
        return sorted((u.public() for u in self.users.values()), key=lambda u: u["display_name"].lower())

    async def send_to(self, user_id: int, payload: dict) -> None:
        websocket = self.connections.get(user_id)
        if websocket is None:
            return
        try:
            await websocket.send_json(payload)
        except Exception:
            self.disconnect(user_id, websocket)

    async def broadcast(self, payload: dict) -> None:
        for user_id, websocket in list(self.connections.items()):
            try:
                await websocket.send_json(payload)
            except Exception:
                self.disconnect(user_id, websocket)

    async def broadcast_users(self) -> None:
        await self.broadcast({"type": "users", "users": self.online()})

    async def close_user(self, user_id: int, code: int, reason: str) -> None:
        websocket = self.connections.pop(user_id, None)
        self.users.pop(user_id, None)
        if websocket is not None:
            await self._close(websocket, code, reason)

    @staticmethod
    async def _close(websocket: WebSocket, code: int, reason: str) -> None:
        try:
            await websocket.close(code=code, reason=reason)
        except Exception:
            pass
