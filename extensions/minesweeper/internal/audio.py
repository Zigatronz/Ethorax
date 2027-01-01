from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from PySide6.QtCore import QUrl
from PySide6.QtMultimedia import QSoundEffect

from core.logger import logger

SOUND_FILENAMES: Dict[str, str] = {
    "tick": "tick.wav",
    "win": "win.wav",
    "lose": "lose.wav",
    "click": "click.wav",
    "flag": "flag.wav",
    "chord": "chord.wav",
    "highscore": "highscore.wav",
}


class AudioManager:
    def __init__(self, audio_dir: Path, volume_percent: int = 70) -> None:
        self._audio_dir: Path = audio_dir
        self._volume: float = max(0.0, min(1.0, volume_percent / 100.0))
        self._effects: Dict[str, QSoundEffect] = {}
        self._load_effects()

    def _load_effects(self) -> None:
        if not self._audio_dir.exists():
            logger.debug(f"Minesweeper audio directory does not exist yet: {self._audio_dir}")
            return

        for cue_name, filename in SOUND_FILENAMES.items():
            wav_path = self._audio_dir / filename
            if not wav_path.is_file():
                continue

            effect = QSoundEffect()
            effect.setSource(QUrl.fromLocalFile(str(wav_path.resolve())))
            effect.setVolume(self._volume)
            self._effects[cue_name] = effect

    def set_volume_percent(self, volume_percent: int) -> None:
        clamped = max(0, min(100, volume_percent))
        self._volume = clamped / 100.0
        for effect in self._effects.values():
            effect.setVolume(self._volume)

    def get_volume_percent(self) -> int:
        return int(round(self._volume * 100.0))

    def play(self, cue_name: str) -> None:
        if self._volume <= 0.0:
            return
        effect: Optional[QSoundEffect] = self._effects.get(cue_name)
        if effect is None:
            return
        if effect.status() == QSoundEffect.Status.Error:
            return
        effect.stop()
        effect.play()

    def shutdown(self) -> None:
        for effect in self._effects.values():
            effect.stop()
        self._effects.clear()