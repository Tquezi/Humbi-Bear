"""
secrets_env.py
--------------
Der GitHub-Workflow uebergibt die Secrets einzeln als Umgebungsvariablen.
Optional (z. B. lokal) koennen sie gesammelt als JSON in SECRETS_JSON
stehen; diese Funktion macht daraus normale Umgebungsvariablen.
Bereits gesetzte Variablen werden nicht ueberschrieben.
"""

import json
import os


def load_secrets_env() -> None:
    raw = os.environ.get("SECRETS_JSON", "")
    if not raw:
        return
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return
    for key, value in data.items():
        if isinstance(value, str) and value and not os.environ.get(key):
            os.environ[key] = value
