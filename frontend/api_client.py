"""HTTP client for the project's own FastAPI backend."""
import os

import httpx


def api_url() -> str:
    return os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")


def get_json(path: str, params: dict | None = None):
    response = httpx.get(api_url() + path, params=params, timeout=8.0)
    response.raise_for_status()
    return response.json()


def send_json(method: str, path: str, body: dict):
    response = httpx.request(method, api_url() + path, json=body, timeout=8.0)
    response.raise_for_status()
    return response.json()
