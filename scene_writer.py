"""Scene sampling, contact sheets and deterministic narration timing."""
from dataclasses import replace
import base64
import io
import math
import re
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageStat

STYLES = {
    "智能匹配": "根据全片判断题材，录屏像朋友带着上手，讲清为什么这样做和做完有什么用，纪实按事件发展讲解，保持同一视角。",
    "纪录片解说": "克制的第三人称纪实。用主体的连续动作和环境变化推进叙事，保留悬念，不揣测动机。",
    "旅行风景": "用路线、远近和景色变化串起旅程。地名须有画面依据，避免堆砌形容词。",
    "软件操作教程": "像坐在新手旁边教他，先说要解决什么，再把几步串成一个小窍门。只在关键处点出控件名，遇到报错结合提示说明怎么处理。",
    "产品介绍": "从使用场景过渡到可见特征和操作结果，不虚构参数、功效或价格。",
    "科普解说": "以观察到的问题引出变化和结果，通俗准确，不推断未被证实的因果。",
    "自然口播": "像给朋友讲一件事，开头用具体问题或结果引起兴趣，后面顺着事情的发展聊下去。可以偶尔自问自答，避免句句都在提问或喊你看。",
    "短视频口播": "开头直入重点，语气轻快，动作之间自然承接，不使用夸张标题或空洞感叹。",
    "第一人称讲述": "使用自然的第一人称，按亲历视角讲述可见过程，不编造经历、感受或对白。",
    "自定义提示词": "",
}
DENSITY = {"精简": (0.52, "只讲关键变化和结果，留出较长的安静段落。"),
           "自然": (0.76, "按话题连贯口播，在演示、等待和段落转换时留白。"),
           "详细": (1.0, "在时长内保留操作细节和重要文字，不为填满时长添加内容。")}


def options(raw=None):
    raw = raw or {}
    style, density, mode = (raw.get("style", "智能匹配"), raw.get("density", "自然"),
                            raw.get("mode", "自动"))
    if style not in STYLES or density not in DENSITY or mode not in ("自动", "高清关键帧", "时间码拼图"):
        raise ValueError("请重新选择旁白风格、密度和分析方式。")
    custom = str(raw.get("custom", "")).strip() if style == "自定义提示词" else ""
    if style == "自定义提示词" and not 1 <= len(custom) <= 800:
        raise ValueError("请填写 1 至 800 字的自定义旁白要求。")
    return dict(style=style, density=density, mode=mode, custom=custom)


class Samples(list):
    def __init__(self):
        super().__init__()
        self.cuts = {}
        self.screen = False


def pick_frames(folder, duration, progress):
    frames = Samples()
    previous = kept = None
    screens = 0
    for i, path in enumerate(sorted(folder.glob("frame-*.jpg"))):
        t = i / 2
        if t >= duration:
            break
        if i % 10 == 0:
            progress("")
        with Image.open(path) as im:
            thumb = im.convert("RGB").resize((112, 64))
        def motion(other):
            return max(ImageStat.Stat(ImageChops.difference(thumb, other)).rms)
        cut = previous is not None and motion(previous) >= 48
        previous = thumb
        if frames:
            elapsed = t - frames[-1][0]
            if not cut and (elapsed < 1.5 or (elapsed < 4 and motion(kept) < 10)):
                continue
            if cut:
                frames.cuts[len(frames)] = t
        # Large flat backgrounds and sharp text edges suggest a screen recording.
        grey = thumb.convert("L")
        histogram = grey.histogram()
        uniform = sum(sorted(histogram, reverse=True)[:6]) / (112*64)
        edges = ImageChops.difference(grey.crop((0,0,111,64)), grey.crop((1,0,112,64)))
        if uniform > .38 and sum(edges.histogram()[30:]) > 65:
            screens += 1
        frames.append((t, path))
        kept = thumb
    frames.screen = screens >= max(1, len(frames)*.22)
    return frames


def stamp(seconds):
    ticks = round(seconds*10)
    return f"{ticks//600:02d}:{ticks//10%60:02d}.{ticks%10}"


def sheet(batch, start, offset):
    # Enlarge each tile for small batches and preserve the source aspect ratio.
    cols = 2 if len(batch) <= 4 else 3
    rows = math.ceil(len(batch)/cols)
    w, h = 1440//cols, 810//rows
    canvas = Image.new("RGB", (w*cols, h*rows), "#101014")
    draw = ImageDraw.Draw(canvas, "RGBA")
    font = ImageFont.load_default(size=21)
    for i, (t, path) in enumerate(batch):
        x, y = (i%cols)*w, (i//cols)*h
        with Image.open(path) as im:
            tile = ImageOps.contain(im.convert("RGB"), (w-2, h-2))
        canvas.paste(tile, (x+(w-tile.width)//2, y+(h-tile.height)//2))
        label = f"#{start+i}  {stamp(offset+t)}"
        box = draw.textbbox((x+8,y+5), label, font=font)
        draw.rectangle((x,y,box[2]+8,box[3]+6), fill=(0,0,0,205))
        draw.text((x+8,y+5), label, fill="white", font=font)
    stream = io.BytesIO()
    canvas.save(stream, "JPEG", quality=90)
    return stream.getvalue()


def picture(data):
    return {"type":"image_url", "image_url":{"url":"data:image/jpeg;base64," +
            base64.b64encode(data).decode("ascii")}}


def clean(text):
    text = re.sub(r"^\s*(?:#{1,6}\s+|[-*]\s+)", "", text.strip())
    text = re.sub(r"\*\*|__|"+chr(96)+"+", "", text)
    sentences = []
    for piece in re.split(r"[；;]+",text):
        piece = piece.strip().strip("。")
        if piece and (not sentences or piece != sentences[-1]):
            sentences.append(piece)
    return "。".join(sentences) + ("。" if text.endswith("。") and sentences else "")


def speech_speed(rate):
    return 3.5 * max(.5, min(1., 1 + int(rate.rstrip("%")) / 100))


def reading_window(cue, rate, density):
    """Keep an anchor at the observed event but release excess time after speech."""
    if density == "详细":
        return cue
    needed = max(2.4, len(cue.text) / speech_speed(rate) + .45)
    end = math.ceil((cue.start + needed) * 1000) / 1000
    if cue.end - end >= .7:
        return replace(cue, end=end)
    return cue


def adapt(lines, rate, limit_for, density="自然"):
    """Respect source gaps. Only join adjacent fragments with continuity evidence."""
    result = []
    for c in lines:
        text = clean(c.text)
        if not text:
            continue
        c = replace(c, text=text)
        if result and -.05 <= c.start-result[-1].end <= .18:
            prev = result[-1]
            if prev.text.rstrip("。，！？") == text.rstrip("。，！？"):
                result[-1] = replace(prev, end=c.end)
                continue
            if (min(c.end-c.start, prev.end-prev.start) < 2.2 and c.end-prev.start <= 7
                    and (prev.text.endswith(("，","、")) or re.match(r"^(随后|接着|继续|并|再|却|便|又|然后|同时)",text))):
                joined = prev.text.rstrip("。，、") + "，" + text
                if len(joined) <= limit_for([prev.start,c.end],rate)[0]:
                    result[-1] = replace(prev, end=c.end, text=joined)
                    continue
        result.append(c)

    def split(c):
        duration = c.end-c.start
        if (len(c.text) > 36 or (duration > 9 and re.search(r"[。！？].{3}", c.text))) and len(c.text)>=8:
            cuts = [m.end() for m in re.finditer(r"[，。！？、：]", c.text)
                    if 3 <= m.end() <= len(c.text)-3]
            for pos in sorted(cuts, key=lambda n: abs(n-len(c.text)/2)):
                left, right = c.text[:pos].strip(), c.text[pos:].strip()
                mid = round(c.start+duration*pos/len(c.text), 3)
                if min(mid-c.start,c.end-mid)<2.2:
                    continue
                if any(len(t)>n for t,n in zip((left,right),limit_for([c.start,mid,c.end],rate))):
                    continue
                return split(replace(c,end=mid,text=left))+split(replace(c,start=mid,text=right))
        return [c]
    return [reading_window(part, rate, density) for cue in result for part in split(cue)]
