from fastapi import APIRouter, Response

from app.core import metrics

router = APIRouter(tags=["operations"])


# Not for the public internet: the reverse proxy must not forward it.
@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics() -> Response:
    body, content_type = metrics.render()
    return Response(body, media_type=content_type)
