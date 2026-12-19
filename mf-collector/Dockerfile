FROM mcr.microsoft.com/playwright/python:v1.66.1-noble

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir uv

COPY pyproject.toml ./
RUN uv pip install --system --no-cache .

COPY collector ./collector

EXPOSE 8001

CMD ["uvicorn", "collector.main:app", "--host", "0.0.0.0", "--port", "8001"]
