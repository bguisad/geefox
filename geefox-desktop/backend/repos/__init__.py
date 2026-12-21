"""Domain repository mixins composed by DesktopStore."""

from backend.repos.proxies import ProxiesStoreMixin
from backend.repos.records import RecordsStoreMixin
from backend.repos.rules import RulesStoreMixin
from backend.repos.runtimes import RuntimesStoreMixin
from backend.repos.schedules import SchedulesStoreMixin
from backend.repos.tasks import TasksStoreMixin

__all__ = [
    "ProxiesStoreMixin",
    "RecordsStoreMixin",
    "RulesStoreMixin",
    "RuntimesStoreMixin",
    "SchedulesStoreMixin",
    "TasksStoreMixin",
]
