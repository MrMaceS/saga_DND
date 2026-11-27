"""Делает облегчённые копии больших картинок: assets/<папка>/small/<имя>.webp.

Зачем: исходные портреты 1792×2400, а виды и кадры 2752×1536. Браузер декодирует картинку целиком в память
независимо от размера на экране: список из 11 героев по 56 px давал ~190 МБ растров, и слабые Android-телефоны
роняли вкладку (Chrome сам перезагружал страницу). Игра берёт `small/`, а оригиналы оставляет для Стола.

Запуск: `python tools/make_small_assets.py` (нужен Pillow; повторный запуск безопасен: готовое пропускается).
"""
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent / "assets"
JOBS = {                       # папка: (макс. ширина, макс. высота)
    "heroes": (192, 256),
    "enemies": (192, 256),
    "views": (1280, 720),
    "cutscenes/stills": (1280, 720),
}


def make(src: Path, dst: Path, box: tuple[int, int]) -> bool:
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return False
    with Image.open(src) as im:
        im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
        im.thumbnail(box, Image.LANCZOS)
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.save(dst, "WEBP", quality=80, method=6)
    return True


def main() -> None:
    made = total = 0
    for folder, box in JOBS.items():
        for src in sorted((ROOT / folder).glob("*.webp")):
            total += 1
            made += make(src, src.parent / "small" / src.name, box)
    print(f"Облегчённых копий: создано {made}, всего картинок {total}.")


if __name__ == "__main__":
    main()
