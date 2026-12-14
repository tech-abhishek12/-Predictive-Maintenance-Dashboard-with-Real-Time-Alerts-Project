FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pdm ./pdm
COPY dashboard ./dashboard
COPY models ./models

# The user must own /app/models, because the trainer writes there.
RUN useradd --create-home app && chown -R app /app/models
USER app

# Each service in docker-compose.yml overrides this command.
CMD ["python", "-m", "pdm.web"]
