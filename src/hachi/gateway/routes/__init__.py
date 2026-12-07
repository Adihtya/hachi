"""The gateway's API areas: one module per area, each building its ``APIRouter``.

``create_gateway_app`` calls each module's ``build_<area>_router`` and includes the result.
"""
