"""Domain routers used by the SoulBot API application factory."""

from .agents import create_agent_router
from .engine_actions import create_engine_actions_router
from .engine_view import create_engine_view_router
from .observability import create_observability_router
from .runtime_services import RuntimeServiceRoutes, create_runtime_service_routes
from .sessions import create_session_router
from .stores import StoreRouteLimits, StoreRoutes, create_store_routes
from .system import create_system_router

__all__ = [
    "RuntimeServiceRoutes",
    "StoreRouteLimits",
    "StoreRoutes",
    "create_agent_router",
    "create_engine_actions_router",
    "create_engine_view_router",
    "create_observability_router",
    "create_runtime_service_routes",
    "create_session_router",
    "create_store_routes",
    "create_system_router",
]
