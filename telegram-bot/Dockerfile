FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1
RUN useradd --uid 10003 --create-home bot
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY shield_bot.py bot.py comprendre.py pytest.ini ./
COPY tests ./tests
USER bot
CMD ["python", "bot.py"]
