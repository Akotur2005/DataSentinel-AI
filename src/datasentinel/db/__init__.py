"""Plug-and-play data source connectors and local audit store."""

from datasentinel.db.audit import get_recent_query_logs, log_query_event
from datasentinel.db.manager import ConnectionManager, get_connection_manager
from datasentinel.db.semi_structured import test_semi_structured_connection
from datasentinel.db.structured import test_structured_connection

__all__ = [
    "ConnectionManager",
    "get_connection_manager",
    "get_recent_query_logs",
    "log_query_event",
    "test_semi_structured_connection",
    "test_structured_connection",
]
