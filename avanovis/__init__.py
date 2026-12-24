"""Avanovis (آوانویس) — Lightweight Persian/English Speech-to-Text desktop app for Ubuntu Wayland."""

APP_NAME = "آوانویس"
APP_NAME_EN = "Avanovis"
APP_ID = "io.github.avanovis.App"
APP_OBJECT_PATH = "/io/github/avanovis/App"
APP_VERSION = "1.0.1"

AUTHOR_NAME = "علی حاجیان (Ali Hajjian)"
AUTHOR_GITHUB_URL = "https://github.com/w15800974-debug"
REPO_URL = "https://github.com/w15800974-debug/avanovis"

MODEL_TRANSCRIBE_LIVE = "gemini-transcribe-live-1"
MODEL_TRANSCRIBE_FILE = "gemini-transcribe-1"
MODEL_CLEANUP_GEMINI_DEFAULT = "gemini-helium"

GEMINI_API_REVISION = "2026-05-20"
GEMINI_REST_BASE = "https://generativelanguage.googleapis.com"
GEMINI_WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
