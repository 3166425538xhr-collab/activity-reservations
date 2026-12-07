"""Small environment-based settings module."""
import os


def get_setting(name: str, default: str = "") -> str:
    return os.getenv(name, default)


DATABASE_URL = get_setting("DATABASE_URL", "sqlite:///./reservations.db")
APP_ENV = get_setting("APP_ENV", "development")
