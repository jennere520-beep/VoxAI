"""Public V4 application-launcher API with Windows-safe SQLite lifetimes."""
from __future__ import annotations

import sqlite3

from core.app_launcher_impl import *  # noqa: F401,F403
from core.app_launcher_impl import AppCatalog as _AppCatalog


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


class AppCatalog(_AppCatalog):
    """Close every short-lived catalog connection after its transaction."""

    def _connect(self):
        connection = sqlite3.connect(
            str(self.db_path), timeout=5.0, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        return connection
