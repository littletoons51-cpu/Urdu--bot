import asyncio, json, os, pathlib, random, subprocess, time

import requests
import edge_tts
from PIL import Image, ImageDraw
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

W, H = 1080, 1920
OUT = pathlib.Path("out")
OUT.mkdir(exist_ok=True)

TOPICS = [
    "sabr ki ahmiyat", "mehnat ka phal", "waqt ki qadar", "nakami se seekhna",
    "shukar guzari", "himmat na harna", "achi sohbat ka asar", "maaf kar dene ki taqat",
]
VOICE = os.getenv("TTS_VOICE", "ur-PK-AsadNeural")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
PRIVACY = os.getenv("PRIVACY", "public")

PROMPT = """Write a 45-second motivational YouTube Short in URDU SCRIPT (Urdu letters, not Roman) on: "{topic}".
Return ONLY JSON, no markdown:
{{"title": "short catchy Urdu title",
 "description": "2 lines Urdu description",
 "tags": ["urdu motivation", "..."],
 "scenes": [{{"narration": "1-2 Urdu sentences", "image_query": "English stock-photo search, 2-4 words"}}]}}
Use 6 to 8 scenes. Hook in the first scene."""


def _retry(fn, tries=4):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            print(f"retry {i + 1}/{tries}: {e}")
            time.sleep(2 ** (i + 1))
    return None


def _clean_json(text):
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(text)


def script_gemini(topic):
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={key}"
    body = {"contents": [{"parts": [{"text": PROMPT.format(topic=topic)}]}],
            "generationConfig": {"responseMimeType": "application/json"}}
    r = requests.post(url, json=body, timeout=90)
    r.raise_for_status()
    return _clean_json(r.json()["candidates"][0]["content"]["parts"][0]["text"])


def script_claude(topic):
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        return None
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": CLAUDE_MODEL, "max_tokens": 2000,
              "messages": [{"role": "user", "content": PROMPT.format(topic=topic)}]},
        timeout=90,
    )
    r.raise_for_status()
    return _clean_json(r.json()["content"][0]["text"])


def make_script(topic):
    for fn in (script_gemini, script_claude):
        data = _retry(lambda: fn(topic))
        if data and data.get("scenes"):
            return data
    raise SystemExit("Script generation failed (set GEMINI_API_KEY or ANTHROPIC_API_KEY)")


def gradient(path):
    a = tuple(random.randint(10, 90) for _ in range(3))
    b = tuple(random.randint(90, 200) for _ in range(3))
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)))
    img.save(path)


def get_image(query, path):
    key = os.getenv("PEXELS_API_KEY")
    if key:
        try:
            r = requests.get("https://api.pexels.com/v1/search",
                             headers={"Authorization": key},
                             params={"query": query, "orientation": "portrait", "per_page": 5},
                             timeout=30)
            photos = r.json().get("photos", [])
            if photos:
                url = random.choice(photos)["src"]["large2x"]
                pathlib.Path(path).write_bytes(requests.get(url, timeout=60).content)
                return
        except Exception as e:
            print("pexels failed:", e)
    gradient(path)


async def _tts(text, path):
    await edge_tts.Communicate(text, VOICE).save(str(path))


def duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.strip())


def build_video(scenes, out_path):
    clips = []
    for i, sc in enumerate(scenes):
        img, mp3, clip = OUT / f"s{i}.jpg", OUT / f"s{i}.mp3", OUT / f"c{i}.mp4"
        get_image(sc.get("image_query", "nature"), img)
        asyncio.run(_tts(sc["narration"], mp3))
        dur = duration(mp3) + 0.3
        subprocess.run([
            "ffmpeg", "-y", "-loop", "1", "-i", str(img), "-i", str(mp3),
            "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-r", "30",
            "-c:a", "aac", "-ar", "44100", "-b:a", "128k", "-t", f"{dur:.2f}", str(clip)],
            check=True, capture_output=True)
        clips.append(clip)
    lst = OUT / "list.txt"
    lst.write_text("".join(f"file '{c.name}'\n" for c in clips))
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", str(out_path)], check=True, capture_output=True)


def youtube():
    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = Credentials.from_authorized_user_file("token.json", scopes)
    if not creds.valid:
        creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def upload(path, meta):
    title = (meta["title"][:90] + " #Shorts")[:100]
    body = {
        "snippet": {"title": title,
                    "description": meta.get("description", "") + "\n\n#Shorts #UrduMotivation",
                    "tags": meta.get("tags", []), "categoryId": "22"},
        "status": {"privacyStatus": PRIVACY, "selfDeclaredMadeForKids": False},
    }
    req = youtube().videos().insert(part="snippet,status", body=body,
                                    media_body=MediaFileUpload(str(path), resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    print("Uploaded: https://youtube.com/watch?v=" + resp["id"])


if __name__ == "__main__":
    topic = os.getenv("TOPIC") or random.choice(TOPICS)
    print("Topic:", topic)
    meta = make_script(topic)
    video = OUT / "final.mp4"
    build_video(meta["scenes"], video)
    upload(video, meta)
