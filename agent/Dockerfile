FROM python:3.11-slim
# Outils de diagnostic en lecture seule (ping, traceroute, dig)
RUN apt-get update \
 && apt-get install -y --no-install-recommends iputils-ping traceroute dnsutils \
 && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home shield
WORKDIR /app
COPY requirements-dev.txt requirements.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY shield ./shield
COPY tests ./tests
RUN mkdir -p /app/data && chown shield:shield /app/data
USER shield
EXPOSE 8000
CMD ["uvicorn", "shield.api:app", "--host", "0.0.0.0", "--port", "8000"]
