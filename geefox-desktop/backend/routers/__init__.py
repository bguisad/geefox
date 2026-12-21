"""Modular FastAPI sub-routers for GeeFox Desktop."""

from backend.routers.data import build_data_router
from backend.routers.proxies import build_proxies_router
from backend.routers.rules import build_rules_router
from backend.routers.runtimes import build_runtimes_router
from backend.routers.schedules import build_schedules_router
from backend.routers.tasks import build_tasks_router

__all__ = [
    "build_data_router",
    "build_proxies_router",
    "build_rules_router",
    "build_runtimes_router",
    "build_schedules_router",
    "build_tasks_router",
]
