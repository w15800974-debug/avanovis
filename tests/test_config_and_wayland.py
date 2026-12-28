"""Unit tests for config, history, audio helpers, and Wayland utilities."""

from __future__ import annotations

import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path

from avanovis.audio import detect_audio_mime, parse_pw_dump_sources, pcm_rms_level, pcm_to_wav_bytes
from avanovis.config import ConfigStore, HistoryStore
from avanovis.platform_win import MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, MOD_WIN, format_shortcut_display as format_shortcut_win, parse_shortcut_win
from avanovis.wayland import format_gsettings_array, format_shortcut_display, parse_gsettings_array


class TestConfigAndHistory(unittest.TestCase):
    def test_config_permissions_and_vocab_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            store = ConfigStore(path=cfg_path)
            store.update(
                {
                    "gemini_api_key": "secret-123",
                    "stt_custom_vocabulary": ["Docker", " Docker ", "", "API"],
                    "overlay_pinned": True,
                    "overlay_x": 140,
                    "overlay_y": 80,
                }
            )
            if os.name != "nt":
                mode = stat.S_IMODE(cfg_path.stat().st_mode)
                self.assertEqual(mode, 0o600)
            reloaded = ConfigStore(path=cfg_path)
            self.assertEqual(reloaded.get("gemini_api_key"), "secret-123")
            self.assertEqual(reloaded.get("stt_custom_vocabulary"), ["Docker", "API"])
            self.assertEqual(reloaded.get("overlay_pinned"), True)
            self.assertEqual(reloaded.get("overlay_x"), 140)
            self.assertEqual(reloaded.get("overlay_y"), 80)

    def test_history_preserves_raw_and_reverts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = HistoryStore(path=Path(td) / "history.json", max_items=10)
            entry = store.add_item(
                raw_text="امم داکر",
                cleaned_text="Docker",
                active_variant="cleaned",
                source="live",
                duration_sec=3.5,
            )
            self.assertEqual(entry["active_variant"], "cleaned")
            reverted = store.update_item(entry["id"], {"active_variant": "raw"})
            assert reverted is not None
            self.assertEqual(reverted["active_variant"], "raw")
            self.assertEqual(reverted["raw_text"], "امم داکر")
            self.assertEqual(reverted["cleaned_text"], "Docker")
            self.assertTrue(store.delete_item(entry["id"]))
            self.assertEqual(store.list_items(), [])


class TestAudioAndWayland(unittest.TestCase):
    def test_audio_helpers(self) -> None:
        self.assertEqual(detect_audio_mime("meeting.MP3"), "audio/mp3")
        self.assertEqual(detect_audio_mime("voice.m4a"), "audio/m4a")
        self.assertEqual(pcm_rms_level(b"\x00\x00" * 100), 0.0)
        loud = struct.pack("<100h", *([12000] * 100))
        self.assertGreater(pcm_rms_level(loud), 0.5)
        wav = pcm_to_wav_bytes(loud)
        self.assertTrue(wav.startswith(b"RIFF"))
        sources = parse_pw_dump_sources(
            '[{"type":"PipeWire:Interface:Node","info":{"props":{"media.class":"Audio/Source","node.name":"mic1","node.description":"میکروفون لپ‌تاپ"}}}]'
        )
        self.assertEqual(sources, [{"id": "mic1", "label": "میکروفون لپ‌تاپ"}])

    def test_gsettings_array_preserves_existing_bindings(self) -> None:
        raw = "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/parsover/']"
        parsed = parse_gsettings_array(raw)
        parsed.append("/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/avanovis/")
        formatted = format_gsettings_array(parsed)
        self.assertIn("parsover", formatted)
        self.assertIn("avanovis", formatted)
        self.assertEqual(parse_gsettings_array("@as []"), [])
        self.assertEqual(format_shortcut_display("<Super><Alt>r"), "Super + Alt + R")
        self.assertEqual(format_shortcut_display("<Control><Shift>space"), "Ctrl + Shift + Space")

    def test_windows_shortcut_parser(self) -> None:
        self.assertEqual(parse_shortcut_win("<Super><Alt>r"), (MOD_WIN | MOD_ALT | MOD_NOREPEAT, ord("R")))
        self.assertEqual(parse_shortcut_win("<Control><Shift>space"), (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0x20))
        self.assertIsNone(parse_shortcut_win("<Alt>"))
        self.assertEqual(format_shortcut_win("<Super><Alt>r"), "Win + Alt + R")


if __name__ == "__main__":
    unittest.main()
