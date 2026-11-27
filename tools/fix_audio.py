"""Убирает из озвучки кат-сцен длинные паузы и тишину по краям (нужен ffmpeg).

Gemini TTS иногда растягивает паузы: «Тот, кто в трюме» длилась 133 секунды вместо 20. Скрипт режет любую тишину
длиннее секунды до 0,7 секунды и обрезает начало и конец. Оригиналы сохраняются в assets/audio/cutscenes/_orig/.

  python tools/fix_audio.py                # все mp3 в assets/audio/cutscenes
  python tools/fix_audio.py cs_hold_reveal # только указанные
  python tools/fix_audio.py --dry-run      # только показать длительности
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "assets" / "audio" / "cutscenes"
FILTER = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.25:"
          "stop_periods=-1:stop_duration=1.0:stop_threshold=-45dB:stop_silence=0.7,"
          "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.4,areverse")


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


def fix(path: Path) -> tuple[float, float]:
    backup_dir = DIR / "_orig"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / path.name
    if not backup.exists():
        shutil.copy2(path, backup)
    before = duration(backup)
    tmp = path.with_suffix(".fixed.mp3")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(backup), "-af", FILTER, "-codec:a", "libmp3lame",
                    "-q:a", "3", str(tmp)], check=True)
    tmp.replace(path)
    return before, duration(path)


def main() -> int:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("Нужны ffmpeg и ffprobe"); return 1
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    files = [DIR / f"{a}.mp3" for a in args] if args else sorted(DIR.glob("*.mp3"))
    for f in files:
        if not f.exists():
            print(f"нет файла: {f.name}"); continue
        if dry:
            print(f"{f.name}: {duration(f):.1f} с"); continue
        before, after = fix(f)
        print(f"{f.name}: {before:.1f} с -> {after:.1f} с")
    return 0


if __name__ == "__main__":
    sys.exit(main())
