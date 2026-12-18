FROM python:3.11-slim
RUN useradd --uid 10002 --create-home console
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY .streamlit ./.streamlit
COPY shield_ui.py app.py style.css logo.svg pytest.ini ./
COPY tests ./tests
USER console
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=4)"
CMD ["streamlit", "run", "app.py"]
