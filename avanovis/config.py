"""Thread-safe XDG configuration and transcription history persistence."""

from __future__ import annotations

import copy
import json
import os
import stat
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import MODEL_CLEANUP_GEMINI_DEFAULT

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    # Speech-to-text (Gemini)
    "gemini_api_key": "",
    "stt_language_mode": "auto",  # "auto" | "fa_en" | "fa" | "en"
    "stt_live_mode": "VERBATIM",  # "VERBATIM" | "SMART"
    "stt_file_mode": "verbatim",  # "verbatim" | "smart"
    "stt_file_diarization": False,
    "stt_custom_vocabulary": [],
    # System-wide behavior
    "mic_device": "",  # PipeWire node.name or "" for system default
    "global_shortcut": "<Super><Alt>r",
    "global_shortcut_enabled": True,
    "auto_paste": True,
    "paste_mode": "ctrl_v",  # "ctrl_v" | "ctrl_shift_v"
    "restore_clipboard": False,
    "copy_to_clipboard": True,
    "auto_clean_on_dictation": True,
    "show_floating_pill": True,
    "overlay_pinned": True,
    "overlay_x": -1,
    "overlay_y": -1,
    "minimize_to_tray": True,
    "autostart": False,
    "portal_restore_token": "",
    "notify_on_complete": True,
    # Independent text cleanup engine
    "cleanup_fix_english": True,
    "cleanup_clean_text": True,
    "cleanup_provider": "gemini",  # "gemini" | "openai_compat"
    "cleanup_gemini_api_key": "",  # Empty means reuse gemini_api_key
    "cleanup_gemini_model": MODEL_CLEANUP_GEMINI_DEFAULT,
    "cleanup_gemini_thinking": "low",  # "default"|"minimal"|"low"|"medium"|"high"|"xhigh"
    "cleanup_openai_base_url": "http://localhost:20128/v1",
    "cleanup_openai_api_key": "",
    "cleanup_openai_model": "",
    "cleanup_openai_reasoning": "default",  # "default"|"minimal"|"low"|"medium"|"high"|"xhigh"
    "cleanup_openai_preset": "9router",
    # UI preferences
    "theme": "system",  # "system" | "dark" | "light"
    "max_history_items": 200,
    "window_width": 1120,
    "window_height": 760,
}

LANGUAGE_MODE_CODES: dict[str, list[str]] = {
    "auto": [],
    "fa_en": ["fa-IR", "en-US"],
    "fa": ["fa-IR"],
    "en": ["en-US"],
}

OPENAI_PRESETS: dict[str, dict[str, str]] = {
    "9router": {
        "label": "9Router (محلی)",
        "base_url": "http://localhost:20128/v1",
        "hint": "سرور محلی 9Router",
    },
    "ollama": {
        "label": "Ollama (محلی)",
        "base_url": "http://localhost:11434/v1",
        "hint": "کلید API برای Ollama معمولاً خالی گذاشته می‌شود",
    },
    "lmstudio": {
        "label": "LM Studio (محلی)",
        "base_url": "http://localhost:1234/v1",
        "hint": "سرور محلی LM Studio",
    },
    "openrouter": {
        "label": "OpenRouter (ابری)",
        "base_url": "https://openrouter.ai/api/v1",
        "hint": "کلید OpenRouter (sk-or-...)",
    },
    "openai": {
        "label": "OpenAI (ابری)",
        "base_url": "https://api.openai.com/v1",
        "hint": "کلید OpenAI (sk-...)",
    },
    "custom": {
        "label": "سفارشی (Custom)",
        "base_url": "",
        "hint": "هر آدرس Base URL سازگار با OpenAI",
    },
}

SUGGESTED_TECH_VOCAB: list[str] = [
    "API",
    "Docker",
    "Kubernetes",
    "Git",
    "GitHub",
    "GitHub Actions",
    "Python",
    "JavaScript",
    "TypeScript",
    "React",
    "Next.js",
    "Node.js",
    "Linux",
    "Ubuntu",
    "Wayland",
    "PostgreSQL",
    "Redis",
    "JSON",
    "REST",
    "GraphQL",
    "WebSocket",
    "CI/CD",
    "Gemini",
    "OpenAI",
    "OpenRouter",
    "Ollama",
    "9Router",
    "CLI",
    "SDK",
    "LLM",
]


def get_config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        path = Path(base) / "Avanovis"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        path = Path(base) / "avanovis"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "Avanovis"
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / "avanovis"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _atomic_write_json(path: Path, payload: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _normalize_vocab(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        term = str(item).strip()
        if term and term not in seen:
            seen.add(term)
            cleaned.append(term)
        if len(cleaned) >= 1000:
            break
    return cleaned


class ConfigStore:
    """Thread-safe configuration manager with 0600 file permissions for API keys."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (get_config_dir() / "config.json")
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            merged = copy.deepcopy(DEFAULT_CONFIG)
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        for key, default_val in DEFAULT_CONFIG.items():
                            if key in raw and raw[key] is not None:
                                if isinstance(default_val, bool):
                                    merged[key] = bool(raw[key])
                                elif isinstance(default_val, int):
                                    try:
                                        merged[key] = int(raw[key])
                                    except (TypeError, ValueError):
                                        merged[key] = default_val
                                elif key == "stt_custom_vocabulary":
                                    merged[key] = _normalize_vocab(raw[key])
                                elif isinstance(default_val, str):
                                    merged[key] = str(raw[key])
                                else:
                                    merged[key] = raw[key]
                    # Tighten permissions if file was created loosely
                    try:
                        mode = stat.S_IMODE(self.path.stat().st_mode)
                        if mode & 0o077:
                            os.chmod(self.path, 0o600)
                    except OSError:
                        pass
                except (OSError, json.JSONDecodeError):
                    pass
            self._data = merged
            return copy.deepcopy(self._data)

    def get_all(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for key, value in patch.items():
                if key not in DEFAULT_CONFIG:
                    continue
                default_val = DEFAULT_CONFIG[key]
                if isinstance(default_val, bool):
                    self._data[key] = bool(value)
                elif isinstance(default_val, int):
                    try:
                        val = int(value)
                        self._data[key] = val if key in ("overlay_x", "overlay_y") else max(1, val)
                    except (TypeError, ValueError):
                        pass
                elif key == "stt_custom_vocabulary":
                    self._data[key] = _normalize_vocab(value)
                elif isinstance(default_val, str):
                    self._data[key] = "" if value is None else str(value).strip() if "key" in key or "url" in key or "model" in key else str(value)
                else:
                    self._data[key] = value
            _atomic_write_json(self.path, self._data, mode=0o600)
            return copy.deepcopy(self._data)

    def effective_cleanup_gemini_key(self) -> str:
        with self._lock:
            return (
                str(self._data.get("cleanup_gemini_api_key") or "").strip()
                or str(self._data.get("gemini_api_key") or "").strip()
            )

    def language_codes(self) -> list[str]:
        mode = self.get("stt_language_mode", "auto")
        return list(LANGUAGE_MODE_CODES.get(mode, []))


class HistoryStore:
    """Thread-safe transcription history store preserving both raw and cleaned variants."""

    def __init__(self, path: Path | None = None, max_items: int = 200) -> None:
        self.path = path or (get_data_dir() / "history.json")
        self.max_items = max(10, int(max_items))
        self._lock = threading.RLock()
        self._items: list[dict[str, Any]] = []
        self.load()

    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        self._items = [x for x in raw if isinstance(x, dict) and x.get("id")]
                except (OSError, json.JSONDecodeError):
                    self._items = []
            else:
                self._items = []
            return copy.deepcopy(self._items)

    def _save_locked(self) -> None:
        if len(self._items) > self.max_items:
            self._items = self._items[: self.max_items]
        _atomic_write_json(self.path, self._items, mode=0o600)

    def list_items(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._items)

    def get_item(self, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    return copy.deepcopy(item)
            return None

    def add_item(
        self,
        *,
        raw_text: str,
        cleaned_text: str = "",
        active_variant: str = "raw",
        source: str = "live",
        filename: str = "",
        duration_sec: float = 0.0,
        cleanup_flags: dict[str, bool] | None = None,
        cleanup_meta: dict[str, Any] | None = None,
        segments: list[dict[str, Any]] | None = None,
        model: str = "",
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "created_at": int(time.time()),
            "source": source,
            "filename": filename,
            "duration_sec": round(max(0.0, float(duration_sec)), 2),
            "model": model,
            "raw_text": raw_text,
            "cleaned_text": cleaned_text,
            "active_variant": active_variant if (active_variant == "cleaned" and cleaned_text) else "raw",
            "cleanup_flags": dict(cleanup_flags or {"fix_english": False, "clean_text": False}),
            "cleanup_meta": dict(cleanup_meta or {}),
            "segments": list(segments or []),
        }
        with self._lock:
            self._items.insert(0, entry)
            self._save_locked()
            return copy.deepcopy(entry)

    def update_item(self, item_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "raw_text",
            "cleaned_text",
            "active_variant",
            "cleanup_flags",
            "cleanup_meta",
            "segments",
        }
        with self._lock:
            for item in self._items:
                if item.get("id") == item_id:
                    for k, v in patch.items():
                        if k in allowed:
                            item[k] = v
                    if item.get("active_variant") == "cleaned" and not item.get("cleaned_text"):
                        item["active_variant"] = "raw"
                    self._save_locked()
                    return copy.deepcopy(item)
            return None

    def delete_item(self, item_id: str) -> bool:
        with self._lock:
            before = len(self._items)
            self._items = [x for x in self._items if x.get("id") != item_id]
            if len(self._items) != before:
                self._save_locked()
                return True
            return False

    def clear(self) -> None:
        with self._lock:
            self._items = []
            self._save_locked()
