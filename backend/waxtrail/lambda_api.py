"""The API function's entrypoint, run by `run.sh` as `python -m waxtrail.lambda_api`.

One FastAPI application carrying every domain's routers, served by uvicorn under the
Lambda Web Adapter, for the `lambda-api` zip module's API function.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from webbpulse import composition
from webbpulse.ratelimit import require_rate_limit_table

from waxtrail.settings import get_settings
from waxtrail.wiring import SERVICE_NAME_TEMPLATE, build_app

if TYPE_CHECKING:
    from fastapi import FastAPI

API: Final = composition.Domain(name="api", title="Waxtrail API", service_name_template=SERVICE_NAME_TEMPLATE)
"""The API function's descriptor: its service name for logs and traces, and no routers."""


def _build(_served: composition.Domain) -> FastAPI:
    """Build every registered domain on one application.

    Args:
        _served: The API descriptor, unused because every domain is served.

    Returns:
        The built FastAPI application.

    Raises:
        RateLimitTableUnavailableError: When the deployed function cannot use its `rate-limits` table.
    """
    require_rate_limit_table()
    return build_app()


build, main = composition.domain_entrypoint(API, build=_build, settings=get_settings)


if __name__ == "__main__":
    main()
