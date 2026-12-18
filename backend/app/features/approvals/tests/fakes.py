"""A sessionmaker that loses commit responses, for the executor's recovery tests."""

from typing import Any, Literal

from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class LossySessionmaker(async_sessionmaker[AsyncSession]):
    """Lets the first `skip` commits through, then fails the next `times` commits.

    `after_commit` commits for real and then raises (the response was lost);
    `before_commit` raises without committing (the transaction is rolled back). The counters
    are shared by every session the maker opens.
    """

    def __init__(
        self,
        inner: async_sessionmaker[AsyncSession],
        *,
        mode: Literal["after_commit", "before_commit"],
        times: int = 1,
        skip: int = 0,
    ) -> None:
        super().__init__(**inner.kw)
        self._mode = mode
        self._skip = skip
        self._left = times

    def __call__(self, **local_kw: Any) -> AsyncSession:
        session = super().__call__(**local_kw)
        real_commit = session.commit

        async def commit() -> None:
            if self._skip > 0:
                self._skip -= 1
                await real_commit()
                return
            if self._left <= 0:
                await real_commit()
                return
            self._left -= 1
            if self._mode == "after_commit":
                await real_commit()
            raise OperationalError("COMMIT", None, ConnectionError("connection lost"))

        setattr(session, "commit", commit)  # noqa: B010 - replaces a method on the instance
        return session
