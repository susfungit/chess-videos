"""Board and frame composition with Pillow.

Visual identity (per approved design): charcoal field, ivory/slate board,
right-hand rail with players, move list and material, reserved caption band.
Game lane uses neutral/blue cues; variations are amber "What if?"; threats
red; recommendations green. Never color alone: labels accompany color.
"""
from __future__ import annotations

import math
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import chess
from PIL import Image, ImageDraw, ImageFont

# ------------------------------------------------------------------ palette
BG = (22, 24, 29)
BOARD_LIGHT = (234, 224, 205)
BOARD_DARK = (110, 130, 160)
RAIL_BG = (30, 33, 40)
RAIL_EDGE = (48, 52, 62)
TEXT = (235, 232, 225)
TEXT_DIM = (150, 155, 165)
ACCENT_BLUE = (120, 170, 230)
AMBER = (235, 170, 60)
RED = (225, 90, 80)
GREEN = (110, 200, 120)
TRAIL = (130, 170, 220, 90)
CAPTION_BG = (10, 11, 14, 215)

# ------------------------------------------------------------------ layout (1920x1080)
BOARD_X, BOARD_Y, SQ = 72, 72, 110
BOARD_SIZE = SQ * 8
EVAL_X = BOARD_X + BOARD_SIZE + 26
RAIL_X, RAIL_W = 1046, 800
CAPTION_Y, CAPTION_H = 966, 92

_COLORS = {"red": RED, "green": GREEN, "amber": AMBER, "blue": ACCENT_BLUE}

ASSETS = Path(__file__).resolve().parents[3] / "assets"


@lru_cache(maxsize=8)
def _font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    if kind == "serif":
        f = ImageFont.truetype(str(ASSETS / "fonts" / "SourceSerif4.ttf"), size)
        try:
            f.set_variation_by_axes([size, 600])
        except Exception:
            pass
        return f
    weight = 600 if kind == "sans-bold" else 400
    f = ImageFont.truetype(str(ASSETS / "fonts" / "Inter.ttf"), size)
    try:
        f.set_variation_by_axes([14, weight])
    except Exception:
        pass
    return f


def ensure_piece_images(cache_dir: Path, size: int = SQ) -> dict[str, Image.Image]:
    """Rasterize the python-chess (Cburnett) piece set once per size."""
    import chess.svg

    cache_dir.mkdir(parents=True, exist_ok=True)
    images: dict[str, Image.Image] = {}
    for symbol in "PNBRQKpnbrqk":
        color = "w" if symbol.isupper() else "b"
        png = cache_dir / f"{color}{symbol.upper()}_{size}.png"
        if not png.exists():
            group = chess.svg.PIECES[symbol]
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 45 45" '
                   f'width="{size}" height="{size}">{group}</svg>')
            with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False) as f:
                f.write(svg)
                tmp = Path(f.name)
            try:
                res = subprocess.run(["rsvg-convert", "-o", str(png), str(tmp)],
                                     capture_output=True, text=True)
                if res.returncode != 0:
                    raise RuntimeError(f"rsvg-convert failed for {symbol}: {res.stderr}")
            finally:
                tmp.unlink(missing_ok=True)
        images[symbol] = Image.open(png).convert("RGBA")
    return images


def square_xy(square: int) -> tuple[int, int]:
    """Top-left pixel of a square, white at the bottom."""
    file_idx = chess.square_file(square)
    rank_idx = chess.square_rank(square)
    return BOARD_X + file_idx * SQ, BOARD_Y + (7 - rank_idx) * SQ


def ease(t: float) -> float:
    return t * t * (3 - 2 * t)  # smoothstep


class FrameComposer:
    def __init__(self, width: int, height: int, pieces: dict[str, Image.Image],
                 white_name: str, black_name: str, event_line: str):
        self.w, self.h = width, height
        self.pieces = pieces
        self.white_name, self.black_name = white_name, black_name
        self.event_line = event_line
        self._static = self._build_static()
        self._rail_cache: tuple | None = None
        self._rail_img: Image.Image | None = None

    # ---------------------------------------------------------- static layer
    def _build_static(self) -> Image.Image:
        img = Image.new("RGB", (self.w, self.h), BG)
        d = ImageDraw.Draw(img)
        # board frame
        d.rectangle([BOARD_X - 6, BOARD_Y - 6, BOARD_X + BOARD_SIZE + 6, BOARD_Y + BOARD_SIZE + 6],
                    outline=RAIL_EDGE, width=2)
        for sq in chess.SQUARES:
            x, y = square_xy(sq)
            light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            d.rectangle([x, y, x + SQ, y + SQ], fill=BOARD_LIGHT if light else BOARD_DARK)
        coord_font = _font("sans", 20)
        for i in range(8):
            file_ch = "abcdefgh"[i]
            rank_ch = str(8 - i)
            d.text((BOARD_X + i * SQ + SQ - 16, BOARD_Y + BOARD_SIZE - 24), file_ch,
                   font=coord_font, fill=(60, 64, 74) if i % 2 == 0 else (200, 195, 182))
            d.text((BOARD_X + 6, BOARD_Y + i * SQ + 6), rank_ch, font=coord_font,
                   fill=(200, 195, 182) if i % 2 == 0 else (60, 64, 74))
        # rail panel
        d.rounded_rectangle([RAIL_X, BOARD_Y - 6, RAIL_X + RAIL_W, BOARD_Y + BOARD_SIZE + 6],
                            radius=14, fill=RAIL_BG, outline=RAIL_EDGE, width=2)
        # brand mark
        brand_font = _font("sans-bold", 22)
        d.text((BOARD_X + 2, 30), "B E Y O N D   T H E   M O V E", font=brand_font,
               fill=(95, 100, 112))
        return img

    # ---------------------------------------------------------- rail layer
    def _rail(self, history: list[str], material: int, label: tuple[str, tuple] | None,
              hidden_from: int | None, eval_text: str | None, captured: dict[str, int]) -> Image.Image:
        key = (tuple(history), material, label, hidden_from, eval_text, tuple(sorted(captured.items())))
        if self._rail_cache == key and self._rail_img is not None:
            return self._rail_img
        img = Image.new("RGBA", (RAIL_W, BOARD_SIZE + 12), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        name_font = _font("sans-bold", 34)
        small = _font("sans", 24)
        mono = _font("sans", 27)
        mono_b = _font("sans-bold", 27)

        d.text((36, 28), self.white_name, font=name_font, fill=TEXT)
        d.text((36, 74), self.black_name, font=name_font, fill=TEXT_DIM)
        d.text((36, 122), self.event_line, font=small, fill=TEXT_DIM)
        d.ellipse([10, 40, 24, 54], fill=(240, 240, 240))
        d.ellipse([10, 86, 24, 100], fill=(25, 25, 25), outline=TEXT_DIM)

        # label chip
        if label is not None:
            text, color = label
            tw = d.textlength(text, font=small)
            d.rounded_rectangle([36, 162, 36 + tw + 28, 200], radius=8, outline=color, width=2)
            d.text((50, 168), text, font=small, fill=color)

        # material
        bal_text = "material even" if material == 0 else (
            f"{'White' if material > 0 else 'Black'} +{abs(material)}")
        d.text((36, 214), bal_text, font=small, fill=TEXT_DIM)
        x = 250
        for sym, cnt in sorted(captured.items()):
            for _ in range(cnt):
                tiny = self.pieces[sym].resize((34, 34))
                img.paste(tiny, (int(x), 208), tiny)
                x += 20
            x += 10

        if eval_text:
            ew = d.textlength(eval_text, font=mono_b)
            d.rounded_rectangle([RAIL_W - ew - 70, 162, RAIL_W - 24, 204], radius=8,
                                fill=(44, 48, 58))
            d.text((RAIL_W - ew - 48, 168), eval_text, font=mono_b, fill=ACCENT_BLUE)

        # move list: two columns of full moves, latest rows visible
        shown = history if hidden_from is None else history[:hidden_from]
        rows: list[tuple[str, str, str]] = []
        for i in range(0, len(shown), 2):
            num = f"{i // 2 + 1}."
            rows.append((num, shown[i], shown[i + 1] if i + 1 < len(shown) else ""))
        max_rows = 11  # rows 12-16 of the rail now belong to the evaluation graph
        visible = rows[-max_rows:]
        y = 268
        for num, wm, bm in visible:
            is_last_row = (num, wm, bm) == rows[-1] if rows else False
            d.text((36, y), num, font=mono, fill=TEXT_DIM)
            d.text((110, y), wm, font=mono_b if is_last_row and not bm else mono,
                   fill=TEXT if not (is_last_row and not bm) else ACCENT_BLUE)
            if bm:
                d.text((300, y), bm, font=mono_b if is_last_row else mono,
                       fill=ACCENT_BLUE if is_last_row else TEXT)
            y += 40
        self._rail_cache, self._rail_img = key, img
        return img

    # ---------------------------------------------------------- eval graph
    def draw_graph(self, layer: Image.Image, d: ImageDraw.ImageDraw,
                   points: list[float], upto: int, key_plies: set[int], full: bool) -> None:
        """White's winning chances per half-move, revealed up to `upto` plies
        (no future spoilers); `full` draws everything with swing emphasis."""
        gx, gy = RAIL_X + 36, BOARD_Y + 700
        gw, gh = RAIL_W - 72, 150
        d.rounded_rectangle([gx - 8, gy - 8, gx + gw + 8, gy + gh + 8], radius=8,
                            fill=(24, 27, 33, 255), outline=RAIL_EDGE + (255,), width=1)
        d.text((gx, gy - 4), "EVALUATION", font=_font("sans", 18), fill=TEXT_DIM)
        mid = gy + 14 + (gh - 28) / 2
        d.line([gx, mid, gx + gw, mid], fill=(58, 63, 74, 255), width=1)
        n_shown = len(points) if full else max(0, min(upto + 1, len(points)))
        if n_shown < 2:
            return
        step = gw / max(1, len(points) - 1)

        def xy(i: int) -> tuple[float, float]:
            wp = points[i]
            return gx + i * step, gy + 14 + (gh - 28) * (1 - wp / 100.0)

        coords = [xy(i) for i in range(n_shown)]
        for i in range(1, n_shown):
            swing = abs(points[i] - points[i - 1]) >= 15
            width = 5 if (full and swing) else 3
            color = (AMBER + (255,)) if (full and swing) else (ACCENT_BLUE + (255,))
            d.line([coords[i - 1], coords[i]], fill=color, width=width)
        if full:
            for k in key_plies:
                if 0 <= k + 1 < len(points):
                    x, y = xy(k + 1)
                    d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=AMBER + (255,))
        else:
            x, y = coords[-1]
            d.ellipse([x - 4, y - 4, x + 4, y + 4], fill=TEXT + (255,))

    # ---------------------------------------------------------- eval bar
    def draw_eval_bar(self, d: ImageDraw.ImageDraw, wp: float) -> None:
        x, w = EVAL_X - 8, 18
        top, h = BOARD_Y, BOARD_SIZE
        d.rectangle([x, top, x + w, top + h], fill=(32, 34, 40), outline=RAIL_EDGE, width=1)
        white_h = int(h * wp / 100.0)
        d.rectangle([x + 1, top + h - white_h, x + w - 1, top + h], fill=(235, 232, 225))
        d.line([x - 3, top + h / 2, x + w + 3, top + h / 2], fill=(110, 115, 126), width=1)

    # ---------------------------------------------------------- full frame
    def compose(
        self,
        piece_map: dict[int, str],                      # square -> piece symbol (static pieces)
        moving: list[tuple[str, float, float]],         # (symbol, x_px, y_px) drawn on top
        overlays: list[dict],
        trail: tuple[int, int] | None,
        history: list[str],
        material: int,
        captured: dict[str, int],
        caption: str | None,
        label: tuple[str, tuple] | None,
        hidden_from: int | None,
        card: dict | None,
        countdown: tuple[float, float] | None,          # (remaining, total)
        eval_text: str | None,
        variation_border: bool,
        eval_bar_wp: float | None = None,               # show bar at this win prob
        graph: dict | None = None,                      # {points, upto, key, full}
        fade: float = 1.0,                              # 0..1 scene fade-in
    ) -> Image.Image:
        frame = self._static.copy()
        layer = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)

        if trail is not None:
            for sq in trail:
                x, y = square_xy(sq)
                d.rectangle([x, y, x + SQ, y + SQ], fill=TRAIL)

        for ov in overlays:
            color = _COLORS.get(str(ov.get("color", "amber")), AMBER)
            if ov["type"] == "highlight":
                for name in str(ov.get("squares", "")).split():
                    try:
                        sq = chess.parse_square(name)
                    except ValueError:
                        continue
                    x, y = square_xy(sq)
                    d.rectangle([x + 3, y + 3, x + SQ - 3, y + SQ - 3],
                                outline=color + (230,), width=5)
            elif ov["type"] == "arrow":
                try:
                    f_sq = chess.parse_square(str(ov["from"]))
                    t_sq = chess.parse_square(str(ov["to"]))
                except (ValueError, KeyError):
                    continue
                self._arrow(d, f_sq, t_sq, color + (200,))

        # pieces
        for sq, sym in piece_map.items():
            x, y = square_xy(sq)
            layer.paste(self.pieces[sym], (x, y), self.pieces[sym])
        for sym, x, y in moving:
            layer.paste(self.pieces[sym], (int(x), int(y)), self.pieces[sym])

        if variation_border:
            d.rectangle([BOARD_X - 6, BOARD_Y - 6, BOARD_X + BOARD_SIZE + 6, BOARD_Y + BOARD_SIZE + 6],
                        outline=AMBER + (255,), width=5)

        rail = self._rail(history, material, label, hidden_from, eval_text, captured)
        layer.paste(rail, (RAIL_X, BOARD_Y - 6), rail)

        if eval_bar_wp is not None:
            self.draw_eval_bar(d, eval_bar_wp)
        if graph is not None:
            self.draw_graph(layer, d, graph["points"], graph["upto"],
                            graph.get("key", set()), graph.get("full", False))

        if countdown is not None:
            remaining, total = countdown
            cx, cy, r = RAIL_X + RAIL_W - 110, BOARD_Y + BOARD_SIZE - 110, 62
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=RAIL_EDGE, width=10)
            frac = max(0.0, min(1.0, remaining / total))
            d.arc([cx - r, cy - r, cx + r, cy + r], start=-90, end=-90 + 360 * frac,
                  fill=AMBER + (255,), width=10)
            num = str(int(math.ceil(remaining)))
            f = _font("sans-bold", 52)
            tw = d.textlength(num, font=f)
            d.text((cx - tw / 2, cy - 34), num, font=f, fill=TEXT)

        if caption:
            d.rectangle([0, CAPTION_Y, self.w, CAPTION_Y + CAPTION_H], fill=CAPTION_BG)
            cap_font = _font("sans", 34)
            lines = _wrap(caption, cap_font, d, self.w - 320)[:2]
            ty = CAPTION_Y + (CAPTION_H - 44 * len(lines)) // 2
            for line in lines:
                tw = d.textlength(line, font=cap_font)
                d.text(((self.w - tw) / 2, ty), line, font=cap_font, fill=TEXT)
                ty += 44

        if card is not None:
            d.rectangle([0, 0, self.w, self.h], fill=(10, 11, 14, 170))
            title_font = _font("serif", 76)
            sub_font = _font("sans", 38)
            title = str(card.get("title", ""))
            subtitle = str(card.get("subtitle", ""))
            tw = d.textlength(title, font=title_font)
            d.text(((self.w - tw) / 2, self.h / 2 - 110), title, font=title_font, fill=TEXT)
            for i, line in enumerate(_wrap(subtitle, sub_font, d, self.w - 500)[:3]):
                sw = d.textlength(line, font=sub_font)
                d.text(((self.w - sw) / 2, self.h / 2 + 10 + i * 52), line, font=sub_font,
                       fill=TEXT_DIM)

        frame.paste(layer, (0, 0), layer)
        if fade < 1.0:
            dark = Image.new("RGB", frame.size, BG)
            frame = Image.blend(dark, frame, max(0.0, min(1.0, fade)))
        return frame

    def _arrow(self, d: ImageDraw.ImageDraw, from_sq: int, to_sq: int, color: tuple) -> None:
        x1, y1 = square_xy(from_sq)
        x2, y2 = square_xy(to_sq)
        x1, y1, x2, y2 = x1 + SQ / 2, y1 + SQ / 2, x2 + SQ / 2, y2 + SQ / 2
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        head = 34
        x2s, y2s = x2 - ux * head, y2 - uy * head
        d.line([x1 + ux * 20, y1 + uy * 20, x2s, y2s], fill=color, width=16)
        px, py = -uy, ux
        d.polygon([(x2, y2), (x2s + px * 20, y2s + py * 20), (x2s - px * 20, y2s - py * 20)],
                  fill=color)


def _wrap(text: str, font: ImageFont.FreeTypeFont, d: ImageDraw.ImageDraw, max_width: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if d.textlength(trial, font=font) <= max_width:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]
