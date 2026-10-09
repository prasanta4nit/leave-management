from collections.abc import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import Settings, get_settings


class Base(DeclarativeBase):
    pass


def _make_engine(settings: Settings):
    url = settings.resolved_database_url()
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    # Lambda containers are reused: keep a tiny pool and recycle before MySQL's wait_timeout.
    engine = create_engine(url, pool_pre_ping=True, pool_recycle=280, pool_size=2, max_overflow=3)
    if settings.db_iam_auth:
        # The token is only checked at login, so open connections outlive its 15 minutes; each new
        # connection gets a fresh one. RDS accepts IAM logins only over TLS.
        @event.listens_for(engine, "do_connect")
        def _iam_login(dialect, conn_rec, cargs, cparams):
            cparams["password"] = settings.db_auth_token()
            cparams["ssl"] = {"ca": settings.db_ssl_ca}

    return engine


engine = _make_engine(get_settings())
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
