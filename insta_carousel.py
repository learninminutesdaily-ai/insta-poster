"""Post one Part_N group of images per run as an Instagram carousel.

Setup:    pip install requests pillow
Preview:  python insta_carousel.py --dry-run
Post:     python insta_carousel.py
"""
import csv
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import requests
from PIL import Image, ImageOps

# Keys come from GitHub Secrets; images live in the "images" folder of the repo
IMAGE_FOLDER = Path(__file__).with_name("images")
IG_USER_ID = os.environ.get("IG_USER_ID")
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN")
CAPTION = "Part {part}\n\n#yourhashtags"
# -----------------------------------

# Tokens starting with "IG" use Instagram's host; Facebook-style tokens (EAA...) use Facebook's
API = ("https://graph.instagram.com/v25.0" if (ACCESS_TOKEN or "").startswith("IG")
       else "https://graph.facebook.com/v25.0")
STATE = Path(__file__).with_name("posted.json")
NAME = re.compile(r"Part_(\d+)_-_Image_(\d+)_.*\.png$", re.IGNORECASE)


def find_parts():
    parts = {}
    for f in Path(IMAGE_FOLDER).iterdir():
        m = NAME.match(f.name)
        if m:
            parts.setdefault(int(m[1]), []).append((int(m[2]), f))
    # numeric sort, so Image_10 comes after Image_9
    return {p: [f for _, f in sorted(v)] for p, v in sorted(parts.items())}


def git(*args):
    return subprocess.run(["git", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def publish_jpegs(files):
    """Make 1080x1350 JPEGs, push them to the public repo, return their URLs."""
    out = Path(__file__).with_name("ready")
    out.mkdir(exist_ok=True)
    names = []
    for f in files:
        img = Image.open(f).convert("RGBA")
        flat = Image.new("RGBA", img.size, "white")
        flat.alpha_composite(img)
        name = f.stem + ".jpg"
        ImageOps.pad(flat.convert("RGB"), (1080, 1350), color="white").save(
            out / name, quality=92)
        names.append(name)

    git("config", "user.name", "github-actions")
    git("config", "user.email", "github-actions@users.noreply.github.com")
    git("add", "ready")
    if git("status", "--porcelain", "ready"):
        git("commit", "-m", "Add JPEGs for posting")
        git("push")
    sha = git("rev-parse", "HEAD")
    repo = os.environ["GITHUB_REPOSITORY"]
    return [f"https://raw.githubusercontent.com/{repo}/{sha}/ready/{n}" for n in names]


def load_captions():
    """Read captions.csv (columns: part, title, description, keywords, hashtags)."""
    path = Path(__file__).with_name("captions.csv")
    rows = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                if row.get("part", "").isdigit():
                    rows[int(row["part"])] = row
    return rows


def build_caption(part, rows):
    row = rows.get(part)
    if not row:
        return CAPTION.format(part=part)
    tags = " ".join(t if t.startswith("#") else "#" + t
                    for t in row.get("hashtags", "").replace(",", " ").split())
    blocks = [row.get("title", ""), row.get("description", ""),
              row.get("keywords", ""), tags]
    return "\n\n".join(b for b in blocks if b)[:2200]


def call(method, endpoint, **params):
    params["access_token"] = ACCESS_TOKEN
    kwargs = {"params": params} if method == "GET" else {"data": params}
    r = requests.request(method, f"{API}/{endpoint}", timeout=60, **kwargs)
    if not r.ok:
        raise RuntimeError(f"Instagram error: {r.text}")
    return r.json()


def wait_until_ready(container_id):
    for _ in range(30):
        status = call("GET", container_id, fields="status_code")["status_code"]
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Container {container_id}: {status}")
        time.sleep(10)
    raise RuntimeError("Timed out waiting for Instagram to process the images")


def main():
    dry_run = "--dry-run" in sys.argv
    posted = json.loads(STATE.read_text()) if STATE.exists() else []
    pending = [(p, f) for p, f in find_parts().items() if p not in posted]
    if not pending:
        print("Nothing left to post.")
        return

    part, files = pending[0]
    if not 2 <= len(files) <= 10:
        raise SystemExit(f"Part {part} has {len(files)} images; a carousel needs 2 to 10.")

    rows = load_captions()
    print(f"captions.csv: {len(rows)} row(s) found, for Part(s) {sorted(rows)}")
    if part not in rows:
        raise SystemExit(f"No row for Part {part} in captions.csv (is the file in the "
                         "repository next to insta_carousel.py, saved as CSV, with a "
                         "'part' column?). Nothing was posted.")
    caption = build_caption(part, rows)
    print(f"Part {part}:", *[f.name for f in files], sep="\n  ")
    print("\nCaption:\n" + caption + "\n")
    if dry_run:
        return

    children = []
    for url in publish_jpegs(files):
        item = call("POST", f"{IG_USER_ID}/media",
                    image_url=url, is_carousel_item="true")["id"]
        wait_until_ready(item)
        children.append(item)

    carousel = call("POST", f"{IG_USER_ID}/media", media_type="CAROUSEL",
                    children=",".join(children),
                    caption=caption)["id"]
    wait_until_ready(carousel)
    call("POST", f"{IG_USER_ID}/media_publish", creation_id=carousel)

    STATE.write_text(json.dumps(posted + [part]))
    print(f"Posted Part {part}.")


if __name__ == "__main__":
    main()
