"""接触表:把讲义稿标了「文字少,建议看图」的截图拼成几张总览图,每格标上时间和文件名。

为什么要拼:
- Codex 一次最多附 20 张图,DeepSeek 接口(flash)按张收图,原来写总结时这两家一张截图都看不到;
  拼成 2×2 的总览图后,十几张总览就能盖住一节课里所有该看图的画面。
- Claude Code / DeepSeek Harness 能自己打开截图,但逐张打开很慢;先看总览,只有要看清细节时再开原图。
每格左上角写 `[MM:SS] t01234s.jpg`,模型照抄文件名当出处,和讲义稿对得上。
思路借鉴 claude-youtube-summary-skill(MIT,github.com/frack318-png/claude-youtube-summary-skill)。
"""
import json
import os

from PIL import Image, ImageDraw, ImageFont, ImageStat

SUBDIR = "接触表"            # 画面/<视频>/接触表/sheet01.jpg
COLS, ROWS = 2, 2            # 每张 4 格:格子 800×450,课件上的小字还看得清
TILE_W, TILE_H = 800, 450
LABEL_H = 34
MAX_SHEETS = 12              # 最多 48 格;Codex 一次最多附 20 张图,留出余量
LOW_TEXT = 60                # 和讲义稿「⚠️文字少,建议看图」同一个门槛(工具/build_bundle.py)


def mmss(t):
    t = int(t)
    return f"{t // 60:02d}:{t % 60:02d}"


def blank(path):
    """几乎纯色的帧(黑屏、切换时的纯色底):拼进去只占格子"""
    try:
        with Image.open(path) as im:
            g = im.convert("L")
            g.thumbnail((160, 90))
            return ImageStat.Stat(g).stddev[0] < 6
    except (OSError, ValueError):
        return False


def pick(fdir):
    """该看图的帧:OCR 文字少于 LOW_TEXT 的(图表、照片、代码截图、OCR 读不出的画面);太多时均匀抽"""
    try:
        frames = json.load(open(os.path.join(fdir, "ocr.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return []
    got = [f for f in frames if f.get("chars", 0) < LOW_TEXT and os.path.isfile(os.path.join(fdir, f["file"]))
           and not blank(os.path.join(fdir, f["file"]))]
    got.sort(key=lambda f: f.get("t", 0))
    cap = MAX_SHEETS * COLS * ROWS
    if len(got) > cap:
        step = len(got) / cap
        got = [got[int(i * step)] for i in range(cap)]
    return got


def _font(size):
    try:
        return ImageFont.load_default(size=size)       # Pillow ≥ 10.1 自带可缩放字体,不依赖系统字体(标签只有数字和字母)
    except TypeError:
        return ImageFont.load_default()


def _sheet(frames, fdir, out):
    sheet = Image.new("RGB", (COLS * TILE_W, ROWS * (TILE_H + LABEL_H)), "white")
    draw, font = ImageDraw.Draw(sheet), _font(24)
    for i, f in enumerate(frames):
        x, y = (i % COLS) * TILE_W, (i // COLS) * (TILE_H + LABEL_H)
        try:
            with Image.open(os.path.join(fdir, f["file"])) as im:
                im = im.convert("RGB")
                im.thumbnail((TILE_W - 4, TILE_H))
                sheet.paste(im, (x + (TILE_W - im.width) // 2, y + LABEL_H + (TILE_H - im.height) // 2))
        except (OSError, ValueError):          # 坏图:这一格留白,标签照写
            draw.text((x + 10, y + LABEL_H + 10), "(image unreadable)", fill=(120, 120, 120), font=font)
        draw.rectangle([x, y, x + TILE_W - 1, y + LABEL_H - 1], fill=(30, 30, 30))
        draw.text((x + 10, y + 4), f"[{mmss(f.get('t', 0))}] {f['file']}", fill="white", font=font)
        draw.rectangle([x, y, x + TILE_W - 1, y + LABEL_H + TILE_H - 1], outline=(160, 160, 160))
    sheet.save(out, "JPEG", quality=85)


def build(fdir, log=lambda s: None):
    """拼好的接触表路径列表(按时间顺序);没有该看图的帧时返回 []。ocr.json 没变就用上次拼好的。
    拼不出来不影响写总结:记一句日志,当作没有接触表"""
    try:
        return _build(fdir, log)
    except Exception as e:        # noqa: BLE001  接触表只是锦上添花
        log(f"⚠️ 截图总览没拼成({e}),写总结时不附总览")
        return []


def _build(fdir, log):
    if not fdir or not os.path.isdir(fdir):
        return []
    frames = pick(fdir)
    if not frames:
        return []
    d = os.path.join(fdir, SUBDIR)
    per = COLS * ROWS
    groups = [frames[i:i + per] for i in range(0, len(frames), per)]
    paths = [os.path.join(d, f"sheet{i + 1:02d}.jpg") for i in range(len(groups))]
    stamp = os.path.join(d, "frames.json")
    want = [f["file"] for f in frames]
    try:
        same = json.load(open(stamp, encoding="utf-8")) == want and all(os.path.isfile(p) for p in paths)
    except (OSError, ValueError):
        same = False
    if not same:
        os.makedirs(d, exist_ok=True)
        for old in os.listdir(d):
            if old.startswith("sheet") and old.endswith(".jpg"):
                os.remove(os.path.join(d, old))
        for g, p in zip(groups, paths):
            _sheet(g, fdir, p)
        json.dump(want, open(stamp, "w", encoding="utf-8"))
        log(f"== 接触表:{len(frames)} 张该看图的截图拼成 {len(paths)} 张总览图")
    return paths


def note(lang="zh"):
    """告诉模型接触表怎么读(接在「怎么看图」后面)"""
    if lang == "en":
        return ("Overview sheets: the frames marked as low-text are tiled into `接触表/sheetNN.jpg`, four per sheet; each tile's "
                "dark label shows `[MM:SS] t01234s.jpg`. Cite the file name from the label. ")
    return ("**接触表**:讲义稿标了文字少、建议看图的截图拼成了总览图 `接触表/sheetNN.jpg`,每张 4 格,每格上方黑条写着 "
            "`[MM:SS] t01234s.jpg`;引用时照抄黑条上的文件名。")
