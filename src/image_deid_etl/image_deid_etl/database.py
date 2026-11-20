import logging
from contextlib import contextmanager
from functools import lru_cache
from typing import Iterable, List

from sqlalchemy import text
from sqlalchemy.engine import Engine, create_engine
from sqlalchemy.exc import ArgumentError, OperationalError, ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql.schema import Column, MetaData, Table
from sqlalchemy.types import CHAR

from image_deid_etl.config import require
from image_deid_etl.exceptions import DatabaseError, redact

logger = logging.getLogger(__name__)

TABLE = "processed_uuids"


@lru_cache(maxsize=None)
def get_engine() -> Engine:
    """Build the engine on first use so commands that never touch the database need no DATABASE_URL."""
    url = require("DATABASE_URL")
    try:
        # https://docs.sqlalchemy.org/en/14/core/engines.html
        return create_engine(url)
    except ArgumentError:  # Deliberately not echoed: the URL contains the password.
        raise DatabaseError(
            "DATABASE_URL is not a valid database URL.",
            "Expected dialect://user:password@host:port/dbname, e.g. postgresql://user:pw@database:5432/image-deid-etl "
            "(special characters in the password must be percent-encoded).",
        ) from None
    except ImportError as error:
        raise DatabaseError(
            f"The database driver for DATABASE_URL is not installed ({error}).",
            "Use the container (./scripts/console), which ships psycopg2, or `pip install psycopg2`.",
        ) from error


@contextmanager
def _translate_errors(action: str):
    """Turn raw SQLAlchemy/driver errors into DatabaseError with a next step."""
    try:
        yield
    except (OperationalError, ProgrammingError) as error:
        detail = redact(str(error.orig).strip().splitlines()[0]) if error.orig else "unknown error"
        if TABLE in detail and ("does not exist" in detail or "no such table" in detail):
            raise DatabaseError(
                f"The {TABLE} table does not exist ({action}).",
                "Create it with `image-deid-etl initdb` (./scripts/update does this).",
            ) from error
        raise DatabaseError(
            f"Cannot reach the database while {action}: {detail}",
            "Check DATABASE_URL, that the database is running (`docker compose ps`), and your VPN/SSH tunnel if it is RDS.",
        ) from error
    except SQLAlchemyError as error:
        raise DatabaseError(
            f"Database error while {action}: {redact(str(error).splitlines()[0])}",
            "Check the database logs; if the UUIDs came from a file, confirm they are valid Orthanc IDs (<= 45 characters).",
        ) from error


def create_schema() -> None:
    """Create the database schema."""
    metadata_obj = MetaData()

    Table(
        TABLE,
        metadata_obj,
        # Orthanc uses the term "UUID" when referring to a study, but this is
        # misleading. Orthanc actually derives identifiers from an SHA-1 hash.
        # https://github.com/jodogne/OrthancMirror/blob/305b1798a9c90adc128fcbcdd6a357fa9a547498/OrthancFramework/Sources/Toolbox.cpp#L750-L775
        Column("uuid", CHAR(45), primary_key=True),
    )

    with _translate_errors("creating the schema"):
        metadata_obj.create_all(get_engine())


def check_database() -> None:
    """Fail fast, before any download, if the database is unreachable or not initialised."""
    with _translate_errors("checking the database"), Session(get_engine()) as session:
        session.execute(text(f"SELECT 1 FROM {TABLE} LIMIT 1"))


def import_uuids_from_set(uuids: Iterable[str]) -> int:
    """Mark UUIDs as processed. Blanks, duplicates and already-processed UUIDs are skipped; returns the number added."""
    wanted = {u.strip() for u in uuids if u and u.strip()}
    if not wanted:
        return 0
    # Filtering first means one already-processed UUID no longer makes the whole batch fail.
    new = wanted - set(get_all_processed_uuids())
    if not new:
        return 0
    with _translate_errors("marking UUIDs as processed"), Session(get_engine()) as session:
        session.execute(
            text(f"INSERT INTO {TABLE} (uuid) VALUES (:uuid)"),
            [{"uuid": uuid} for uuid in sorted(new)],
        )
        session.commit()
    return len(new)


def get_all_processed_uuids() -> List[str]:
    """Get a list of all processed UUIDs."""
    with _translate_errors("reading processed UUIDs"), Session(get_engine()) as session:
        result = session.execute(text(f"SELECT uuid FROM {TABLE}"))
        # Postgres pads CHAR(45) with trailing spaces and Orthanc IDs are 44 characters, so strip
        # or no stored UUID would ever equal the ones Orthanc reports.
        return [uuid.strip() for uuid in result.scalars().all()]
