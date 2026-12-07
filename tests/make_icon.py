"""Generate crisp multi-size app.ico for Design Agent 5.0."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


def build_icon(out_path: Path):
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Rounded Apple-like squircle background
    draw.rounded_rectangle([12, 12, 244, 244], radius=58, fill=(0, 113, 227, 255))
    # Subtle layered design cards motif
    draw.rounded_rectangle([54, 62, 178, 186], radius=22, fill=(255, 255, 255, 90))
    draw.rounded_rectangle([78, 70, 202, 194], radius=22, fill=(255, 255, 255, 245))
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", 68)
    except Exception:
        font = ImageFont.load_default()
    draw.text((104, 92), "5", font=font, fill=(0, 113, 227, 255))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == "__main__":
    build_icon(Path(r"D:\DesignAgent5\assets\app.ico"))
    print("ICON_OK")
