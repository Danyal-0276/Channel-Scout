"""Expose the single Database interface shared by the CLI, jobs, and maintenance scripts."""

from .connection import DatabaseSession
from .delivery import DeliveryQueries
from .drafts import DraftQueries
from .leads import LeadQueries


class Database(DatabaseSession, LeadQueries, DraftQueries, DeliveryQueries):
    """Use one connection for all query groups so locks and transactions share a session."""
