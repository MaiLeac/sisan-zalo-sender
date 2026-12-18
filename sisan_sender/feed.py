"""Read-only Sisan WEB_FEED adapter. No folder scan or old rooms.tsv fallback."""
import csv
import hashlib
import io
import json
import re
import shutil
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp

import requests
from PIL import Image

from settings import DATA, OPTIONS, validate

FEED = "https://docs.google.com/spreadsheets/d/{}/gviz/tq?tqx=out:csv&sheet=WEB_FEED"
ID = re.compile(r"[\w-]{15,120}", re.ASCII)
FIELDS = {
    "QUẬN", "ĐỊA CHỈ", "PHÒNG", "GIÁ THUÊ", "ĐẶC ĐIỂM PHÒNG", "PHÍ DỊCH VỤ",
    "Tình Trạng", "Media Folder ID", "Media Status", "Media Image IDs",
}


def require(ok, error):
    if not ok:
        raise ValueError(error)


def canonical(r):
    return (
        "❗ Chú ý: Ảnh trên ☝ Thông tin dưới 👇\n\n"
        f"📍 Quận: {r['QUẬN']}\n🏠 Địa chỉ: {r['ĐỊA CHỈ']}\n🚪 Số phòng: {r['PHÒNG']}\n"
        f"💰 Giá thuê: {r['GIÁ THUÊ']}đ/tháng\n🪟 Đặc điểm: {r['ĐẶC ĐIỂM PHÒNG']}\n"
        f"💡 Phí dịch vụ: {r['PHÍ DỊCH VỤ']}"
    )


def fingerprint(item):
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def parse(data):
    rows = csv.reader(io.StringIO(data.lstrip("\ufeff")))
    cols = [v.strip() for v in next(rows, [])]
    require(all(cols.count(k) == 1 for k in FIELDS), "FEED_SCHEMA")
    rooms, excluded, seen = {}, Counter(), set()
    for line in rows:
        if not any(line):
            continue
        require(len(line) == len(cols), "FEED_WIDTH")
        row = {k: unicodedata.normalize("NFC", v.strip()) for k, v in zip(cols, line)}
        if row["Tình Trạng"].casefold() != "trống":
            excluded["not_vacant"] += 1
            continue
        key = fingerprint([row[k].casefold() for k in ("ĐỊA CHỈ", "PHÒNG")])
        require(key not in seen, "DUPLICATE_ROOM")
        seen.add(key)
        ids = [v.strip() for v in row["Media Image IDs"].split(",")]
        folder = row["Media Folder ID"]
        if (
            not row["Media Status"].startswith("Đã link")
            or "blocked" in row["Media Status"].lower()
            or not ID.fullmatch(folder)
            or len(ids) < 2
            or len(set(ids)) != len(ids)
            or not all(ID.fullmatch(i) for i in ids)
        ):
            excluded["unverified_album"] += 1
            continue
        price = row["GIÁ THUÊ"]
        if not all(row[k] for k in FIELDS) or not re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+|[1-9]\d{4,8}", price):
            excluded["invalid_details"] += 1
            continue
        rooms[key] = dict(
            key=key,
            room=row["PHÒNG"],
            address=row["ĐỊA CHỈ"],
            district=row["QUẬN"],
            price=int(price.replace(".", "")),
            caption=canonical(row),
            folder=folder,
            ids=ids,
            videos=[v.strip() for v in row.get("Media Video IDs", "").split(",") if v.strip()],
        )
    require(rooms, "EMPTY_FEED")
    return rooms, dict(excluded)


def fetch():
    validate(OPTIONS)
    result = requests.get(FEED.format(OPTIONS["sheet_id"]), timeout=(8, 25))
    result.raise_for_status()
    return parse(result.content.decode("utf-8-sig"))


def routes():
    validate(OPTIONS)
    return OPTIONS["routes"]


def plan(rooms, mapping):
    groups = set()
    for route in mapping:
        group = route["group"]
        require(group and group not in groups, "DUPLICATE_ROUTE")
        groups.add(group)
        require(route.get("district") or route.get("max_price") or route.get("label") == "CTV", "UNKNOWN_ROUTE")
        for r in rooms.values():
            if route.get("district") and route["district"] != r["district"]:
                continue
            if route.get("max_price") and r["price"] > route["max_price"]:
                continue
            yield group, r


def download(index_id, directory):
    index, file_id = index_id
    require(ID.fullmatch(file_id), "BAD_MEDIA_ID")
    path = directory / f"{index:03d}.part"
    digest = hashlib.sha256()
    with requests.get(
        "https://drive.usercontent.google.com/download",
        params={"id": file_id, "export": "download"},
        stream=True,
        timeout=(8, 30),
    ) as resp:
        if resp.status_code in {429, 500, 502, 503, 504}:
            raise requests.exceptions.ConnectionError(f"DRIVE_HTTP_{resp.status_code}")
        resp.raise_for_status()
        ct = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ct == "text/html":
            raise requests.exceptions.ConnectionError("DRIVE_RATE_LIMIT")
        require(ct in {"image/jpeg", "image/png"}, "NOT_IMAGE")
        with path.open("xb") as f:
            for chunk in resp.iter_content(65536):
                require(f.tell() + len(chunk) <= 25 * 1024 * 1024, "OVERSIZE")
                f.write(chunk)
                digest.update(chunk)
    with Image.open(path) as im:
        require(im.format in {"JPEG", "PNG"} and im.width * im.height < 50000000, "INVALID_IMAGE")
        ext = ".jpg" if im.format == "JPEG" else ".png"
        im.verify()
    with Image.open(path) as im:
        im.load()
    return str(path.rename(path.with_suffix(ext))), digest.hexdigest()


@contextmanager
def photos(room):
    staging = DATA / "staging"
    staging.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = Path(mkdtemp(prefix="room_", dir=staging))
    try:
        ids = room["ids"]
        require(len(set(ids)) == len(ids) >= 2, "INVALID_ALBUM")
        with ThreadPoolExecutor(max_workers=3) as pool:
            files = list(pool.map(lambda pair: download(pair, tmp), enumerate(ids, 1)))
        seen, unique_files, unique_ids = set(), [], []
        for fid, (path, digest) in zip(ids, files):
            if digest in seen:
                Path(path).unlink(missing_ok=True)
                continue
            seen.add(digest)
            unique_files.append((path, digest))
            unique_ids.append(fid)
        require(len(unique_files) >= 2, "DUPLICATE_PHOTO")
        room["ids"] = unique_ids
        yield unique_files
    finally:
        # Retain the files if Zalo may still be reading them after an interruption.
        if (not room.get("staging") or room.get("album")) and tmp.exists():
            shutil.rmtree(tmp)


if __name__ == "__main__":
    rooms, skipped = fetch()
    jobs = list(plan(rooms, routes()))
    images = sum(len(r["ids"]) for _, r in jobs)
    print(
        json.dumps(
            dict(
                rooms=len(rooms),
                excluded=skipped,
                groups=Counter(g for g, _ in jobs),
                deliveries=len(jobs),
                images=images,
            ),
            ensure_ascii=False,
        )
    )
