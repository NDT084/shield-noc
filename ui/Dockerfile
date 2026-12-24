FROM python:3.11-slim
RUN useradd --uid 10002 --create-home console
# Police avec accents et flèches pour le rapport PDF
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
# Streamlit déclare la page en anglais : le navigateur la traduit, ce qui casse l'affichage
# (erreur « removeChild »). La page est en français et ne doit pas être traduite.
RUN page=$(python -c "import streamlit; print(streamlit.__path__[0])")/static/index.html \
    && sed -i 's/<html lang="en">/<html lang="fr" translate="no" class="notranslate">/' "$page" \
    && grep -q 'translate="no"' "$page"
COPY .streamlit ./.streamlit
COPY shield_ui.py phrases.py rapport_pdf.py app.py style.css logo.svg pytest.ini ./
COPY tests ./tests
USER console
EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=4)"
CMD ["streamlit", "run", "app.py"]
