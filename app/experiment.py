"""Explicit alternative factory: uvicorn app.experiment:create_app --factory."""
from app.comparison import SqlMaintenance, SqlRentals, comparison_router
from app.config import Settings
from app.experiment_permissions import require_experiment_permissions
from app.main import create_app as normal_app


def create_app(settings=None):
    config = settings if settings is not None else Settings.from_env()
    require_experiment_permissions(config)
    app = normal_app(config)
    app.include_router(comparison_router('v0', SqlRentals(config), SqlMaintenance(config)))
    app.include_router(comparison_router('v1', app.state.rentals, app.state.maintenance))
    return app
