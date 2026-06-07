#!/bin/sh
# Run migrations, then start the command (uvicorn by default). The
# FastAPI lifespan in api.py starts the Redis Streams consumer thread.
set -e

alembic upgrade head

exec "$@"
