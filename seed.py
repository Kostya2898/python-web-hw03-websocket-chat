from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.models import User, UserRole
from app.security import hash_password

ACCOUNTS = [
    ("admin", "Адміністратор Олег", "admin12345", UserRole.admin),
    ("moder", "Модераторка Ірина", "moder12345", UserRole.moderator),
    ("olena", "Олена Коваль", "olena12345", UserRole.user),
    ("taras", "Тарас Мельник", "taras12345", UserRole.user),
]


def run():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        for username, display_name, password, role in ACCOUNTS:
            if db.scalar(select(User).where(User.username == username)):
                continue
            db.add(
                User(
                    username=username,
                    display_name=display_name,
                    hashed_password=hash_password(password),
                    role=role.value,
                )
            )
        db.commit()
    for username, _, password, role in ACCOUNTS:
        print(f"{role.value:<10} {username} / {password}")


if __name__ == "__main__":
    run()
