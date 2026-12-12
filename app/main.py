import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import auth
from .connection_manager import ChatUser, ConnectionManager, chat_message, error_message, system_message
from .database import Base, engine
from .moderation import ModerationManager
from .security import get_current_user_from_token

STATIC_DIR = Path(__file__).parent / "static"
MAX_MESSAGE_LENGTH = 1000

manager = ConnectionManager()
moderation = ModerationManager(manager)


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    moderation.load_blacklist()
    yield


app = FastAPI(title="FastAPI Chat", lifespan=lifespan)
app.include_router(auth.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def parse_incoming(raw: str) -> str:
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.strip()
    if isinstance(data, dict):
        return str(data.get("text", "")).strip()
    return ""


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str | None = Query(None)):
    await websocket.accept()

    db_user = get_current_user_from_token(token)
    if db_user is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="invalid_token")
        return
    if db_user.is_banned or moderation.is_banned(db_user.username):
        await websocket.close(code=4003, reason="banned")
        return

    user = ChatUser.from_model(db_user)
    is_new = await manager.connect(websocket, user)
    await manager.send_to(user.id, {"type": "welcome", "user": user.public(), "users": manager.online()})
    if is_new:
        await manager.broadcast(system_message(f"{user.display_name} приєднується до чату"))
        await manager.broadcast_users()

    try:
        while True:
            text = parse_incoming(await websocket.receive_text())
            if not text:
                continue
            if len(text) > MAX_MESSAGE_LENGTH:
                await manager.send_to(user.id, error_message("Повідомлення задовге (максимум 1000 символів)"))
                continue

            current = manager.users.get(user.id, user)
            if text.startswith("/"):
                await moderation.handle_command(current, text)
                continue

            clean = await moderation.check_message(current, text)
            if clean is not None:
                await manager.broadcast(chat_message(current, clean))
    except WebSocketDisconnect:
        pass
    finally:
        if manager.disconnect(user.id, websocket):
            await manager.broadcast(system_message(f"{user.display_name} виходить з чату"))
            await manager.broadcast_users()
