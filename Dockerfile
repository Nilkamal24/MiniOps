# Single-stage slim image is used because all runtime dependencies
# (including psycopg[binary]) install from prebuilt wheels with no compiler toolchain.
FROM python:3.12-slim

# Prevent Python from writing .pyc files and buffer stdout/stderr so logs appear immediately.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Set the application working directory inside the container.
WORKDIR /app

# Create a dedicated non-root user and group to limit container privileges.
RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --home-dir /app --no-create-home appuser

# Copy dependency list first so Docker caches the pip install layer across code edits.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Copy only the runtime application packages with non-root ownership.
# Secrets (.env), tests, docs, and git metadata are also excluded via .dockerignore.
COPY --chown=appuser:appgroup app ./app
COPY --chown=appuser:appgroup worker ./worker

# Drop root privileges before running the API or worker process.
USER appuser

# Document the port FastAPI/Uvicorn listens on (worker does not expose a port).
EXPOSE 8000

# Default command starts the FastAPI server; compose.yaml overrides this for the worker.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
