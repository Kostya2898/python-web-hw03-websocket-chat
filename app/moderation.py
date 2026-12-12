import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select

from .connection_manager import ChatUser, ConnectionManager, error_message, system_message
from .database import SessionLocal
from .models import ROLE_LEVELS, ModerationLog, User, UserRole

BANNED_WORDS_FILE = Path(__file__).parent / "banned_words.txt"
LOG_DIR = Path("logs")

DEFAULT_MUTE_MINUTES = 5
WARN_LIMIT = 3
WARN_MUTE_MINUTES = 15

COMMAND_ROLES = {
    "help": UserRole.user,
    "warn": UserRole.moderator,
    "mute": UserRole.moderator,
    "unmute": UserRole.moderator,
    "kick": UserRole.moderator,
    "log": UserRole.moderator,
    "ban": UserRole.admin,
    "unban": UserRole.admin,
    "role": UserRole.admin,
}

USAGE = {
    "help": "/help — список команд",
    "warn": "/warn <нік> [причина] — попередження, після 3-х автоматичний мут",
    "mute": "/mute <нік> [хвилини] [причина] — заборонити писати",
    "unmute": "/unmute <нік> — зняти мут",
    "kick": "/kick <нік> [причина] — вигнати з чату",
    "log": "/log — останні дії модерації",
    "ban": "/ban <нік> [причина] — заблокувати назавжди",
    "unban": "/unban <нік> — розблокувати",
    "role": "/role <нік> <user|moderator|admin> — змінити роль",
}

LOOKALIKES = str.maketrans("aeopcxiyk30", "аеорсхіукзо")

logger = logging.getLogger("moderation")


def setup_logging() -> None:
    if logger.handlers:
        return
    LOG_DIR.mkdir(exist_ok=True)
    handler = logging.FileHandler(LOG_DIR / "moderation.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s | %(message)s", "%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


class CommandError(Exception):
    pass


@dataclass
class Command:
    name: str
    target: str | None = None
    minutes: int | None = None
    argument: str | None = None
    reason: str = ""


def parse_command(text: str) -> Command:
    parts = text.strip()[1:].split()
    if not parts:
        raise CommandError("Порожня команда. Напишіть /help")

    name = parts[0].lower()
    if name not in COMMAND_ROLES:
        raise CommandError(f"Невідома команда /{name}. Напишіть /help")
    if name in ("help", "log"):
        return Command(name)

    args = parts[1:]
    if not args:
        raise CommandError(f"Використання: {USAGE[name]}")
    target = args[0].lstrip("@")
    rest = args[1:]

    if name == "mute":
        minutes = DEFAULT_MUTE_MINUTES
        if rest and rest[0].isdigit():
            minutes = int(rest[0])
            rest = rest[1:]
        if not 1 <= minutes <= 1440:
            raise CommandError("Тривалість муту — від 1 до 1440 хвилин")
        return Command(name, target, minutes=minutes, reason=" ".join(rest))

    if name == "role":
        roles = [role.value for role in UserRole]
        if not rest or rest[0].lower() not in roles:
            raise CommandError(f"Використання: {USAGE['role']}")
        return Command(name, target, argument=rest[0].lower())

    return Command(name, target, reason=" ".join(rest))


def load_banned_words() -> list[str]:
    if not BANNED_WORDS_FILE.exists():
        return []
    lines = BANNED_WORDS_FILE.read_text(encoding="utf-8").splitlines()
    return [line.strip().lower() for line in lines if line.strip()]


class ProfanityFilter:
    def __init__(self, words: list[str]) -> None:
        stems = sorted({word.translate(LOOKALIKES) for word in words}, key=len, reverse=True)
        self.pattern = None
        if stems:
            alternatives = "|".join(map(re.escape, stems))
            self.pattern = re.compile(rf"(?<!\w)(?:{alternatives})\w*")

    @staticmethod
    def normalize(text: str) -> str:
        lowered = "".join(ch.lower() if len(ch.lower()) == 1 else ch for ch in text)
        return lowered.translate(LOOKALIKES)

    def censor(self, text: str) -> tuple[str, int]:
        if self.pattern is None:
            return text, 0
        chars = list(text)
        found = 0
        for match in self.pattern.finditer(self.normalize(text)):
            found += 1
            for index in range(match.start(), match.end()):
                chars[index] = "*"
        return "".join(chars), found


class ModerationManager:
    def __init__(self, manager: ConnectionManager) -> None:
        self.manager = manager
        self.filter = ProfanityFilter(load_banned_words())
        self.blacklist: set[str] = set()
        self.muted: dict[str, datetime] = {}
        self.warnings: dict[str, int] = defaultdict(int)

    def load_blacklist(self) -> None:
        setup_logging()
        with SessionLocal() as db:
            names = db.scalars(select(User.username).where(User.is_banned.is_(True))).all()
        self.blacklist = {name.lower() for name in names}

    def is_banned(self, username: str) -> bool:
        return username.lower() in self.blacklist

    def mute_seconds_left(self, username: str) -> int:
        until = self.muted.get(username.lower())
        if until is None:
            return 0
        left = (until - datetime.now()).total_seconds()
        if left <= 0:
            self.muted.pop(username.lower(), None)
            return 0
        return int(left) + 1

    def log(self, actor: str, action: str, target: str | None = None, details: str | None = None) -> None:
        logger.info("%s | %s | %s | %s", actor, action, target or "-", details or "-")
        with SessionLocal() as db:
            db.add(ModerationLog(actor=actor, action=action, target=target, details=details))
            db.commit()

    async def check_message(self, user: ChatUser, text: str) -> str | None:
        seconds = self.mute_seconds_left(user.username)
        if seconds:
            minutes, rest = divmod(seconds, 60)
            await self.manager.send_to(
                user.id, error_message(f"У вас мут. Писати можна буде через {minutes} хв {rest} с")
            )
            return None

        clean, found = self.filter.censor(text)
        if found:
            self.log("system", "filter", user.username, f"приховано слів: {found}")
            await self.manager.send_to(
                user.id, system_message("Повідомлення містило заборонені слова, вони приховані")
            )
        return clean

    async def handle_command(self, actor: ChatUser, text: str) -> None:
        try:
            command = parse_command(text)
            required = COMMAND_ROLES[command.name]
            if ROLE_LEVELS[actor.role] < ROLE_LEVELS[required]:
                raise CommandError(f"Недостатньо прав для /{command.name}")
            handler = getattr(self, f"cmd_{command.name}")
            await handler(actor, command)
        except CommandError as error:
            await self.manager.send_to(actor.id, error_message(str(error)))

    def get_target(self, actor: ChatUser, username: str) -> User:
        with SessionLocal() as db:
            target = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
        if target is None:
            raise CommandError(f"Користувача {username} не знайдено")
        if target.id == actor.id:
            raise CommandError("Не можна застосувати команду до себе")
        if ROLE_LEVELS[UserRole(target.role)] >= ROLE_LEVELS[actor.role]:
            raise CommandError("Не можна модерувати користувача з такою ж або вищою роллю")
        return target

    @staticmethod
    def with_reason(text: str, reason: str) -> str:
        return f"{text}. Причина: {reason}" if reason else text

    async def cmd_help(self, actor: ChatUser, command: Command) -> None:
        level = ROLE_LEVELS[actor.role]
        lines = [USAGE[name] for name, role in COMMAND_ROLES.items() if ROLE_LEVELS[role] <= level]
        await self.manager.send_to(actor.id, system_message("Доступні команди:\n" + "\n".join(lines)))

    async def cmd_warn(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        key = target.username.lower()
        self.warnings[key] += 1
        count = self.warnings[key]
        self.log(actor.username, "warn", target.username, f"{count}/{WARN_LIMIT} {command.reason}".strip())
        await self.manager.broadcast(
            system_message(self.with_reason(f"{target.display_name} отримує попередження {count}/{WARN_LIMIT}", command.reason))
        )
        if count >= WARN_LIMIT:
            self.warnings[key] = 0
            self.muted[key] = datetime.now() + timedelta(minutes=WARN_MUTE_MINUTES)
            self.log("system", "mute", target.username, f"{WARN_MUTE_MINUTES} хв за {WARN_LIMIT} попередження")
            await self.manager.broadcast(
                system_message(f"{target.display_name} автоматично отримує мут на {WARN_MUTE_MINUTES} хв")
            )

    async def cmd_mute(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        self.muted[target.username.lower()] = datetime.now() + timedelta(minutes=command.minutes)
        self.log(actor.username, "mute", target.username, f"{command.minutes} хв {command.reason}".strip())
        await self.manager.broadcast(
            system_message(self.with_reason(f"{target.display_name} не може писати {command.minutes} хв", command.reason))
        )

    async def cmd_unmute(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        if self.muted.pop(target.username.lower(), None) is None:
            raise CommandError(f"У {target.username} немає муту")
        self.log(actor.username, "unmute", target.username)
        await self.manager.broadcast(system_message(f"З {target.display_name} знято мут"))

    async def cmd_kick(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        if target.id not in self.manager.connections:
            raise CommandError(f"{target.username} зараз не в чаті")
        self.log(actor.username, "kick", target.username, command.reason or None)
        await self.manager.close_user(target.id, 4000, "kicked")
        await self.manager.broadcast(
            system_message(self.with_reason(f"{target.display_name} вигнано з чату", command.reason))
        )
        await self.manager.broadcast_users()

    async def cmd_ban(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        with SessionLocal() as db:
            db.get(User, target.id).is_banned = True
            db.commit()
        self.blacklist.add(target.username.lower())
        self.log(actor.username, "ban", target.username, command.reason or None)
        await self.manager.close_user(target.id, 4003, "banned")
        await self.manager.broadcast(
            system_message(self.with_reason(f"{target.display_name} заблоковано", command.reason))
        )
        await self.manager.broadcast_users()

    async def cmd_unban(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        if target.username.lower() not in self.blacklist:
            raise CommandError(f"{target.username} не в чорному списку")
        with SessionLocal() as db:
            db.get(User, target.id).is_banned = False
            db.commit()
        self.blacklist.discard(target.username.lower())
        self.log(actor.username, "unban", target.username)
        await self.manager.broadcast(system_message(f"{target.display_name} розблоковано"))

    async def cmd_role(self, actor: ChatUser, command: Command) -> None:
        target = self.get_target(actor, command.target)
        new_role = UserRole(command.argument)
        with SessionLocal() as db:
            db.get(User, target.id).role = new_role.value
            db.commit()
        online = self.manager.users.get(target.id)
        if online is not None:
            online.role = new_role
        self.log(actor.username, "role", target.username, new_role.value)
        await self.manager.broadcast(system_message(f"{target.display_name} тепер має роль {new_role.value}"))
        await self.manager.broadcast_users()

    async def cmd_log(self, actor: ChatUser, command: Command) -> None:
        with SessionLocal() as db:
            entries = db.scalars(select(ModerationLog).order_by(ModerationLog.id.desc()).limit(10)).all()
        if not entries:
            await self.manager.send_to(actor.id, system_message("Журнал модерації порожній"))
            return
        lines = [
            f"{e.created_at:%d.%m %H:%M} {e.actor} → {e.action} {e.target or ''} {e.details or ''}".rstrip()
            for e in entries
        ]
        await self.manager.send_to(actor.id, system_message("Останні дії:\n" + "\n".join(lines)))
