# SHIELD Console (Streamlit)

Console de suivi des incidents et de validation humaine, sur http://localhost:8501.
Elle ne parle qu'à l'API de l'agent (`SHIELD_API_URL`, par défaut http://localhost:8000) :

| Écran | Route de l'API |
|---|---|
| Liste et indicateurs | `GET /incidents` (toutes les 2 s) |
| Détail : alerte, cause probable, étapes, appels d'outils | `GET /incidents/{id}` (toutes les 2 s) |
| Envoyer l'alerte | `POST /alertes` (enquête en tâche de fond, suivie en direct) |
| Valider et exécuter / Refuser | `POST /corrections/{id}/valider`, `POST /corrections/{id}/refuser` |
| Rapport d'incident en Markdown | `GET /incidents/{id}/rapport` |
| Rapport d'incident en PDF | `GET /incidents/{id}`, mis en page par la console |
| État de l'agent et moteur | `GET /sante` |

Fichiers : `app.py` (la page), `shield_ui.py` (client HTTP et mise en forme, sans
Streamlit), `rapport_pdf.py` (rapport PDF, avec fpdf2), `phrases.py` (l'incident raconté sans jargon), `tests/` (pytest), `.streamlit/config.toml` (thème sombre, sans télémétrie).

```bash
pip install -r requirements-dev.txt
pytest                  # 63 tests, sans réseau
streamlit run app.py
```
