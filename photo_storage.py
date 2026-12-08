import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env", interpolate=False)


@lru_cache(maxsize=1)
def get_client():
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_SECRET_KEY", "").strip()

    if not url or not key:
        raise RuntimeError(
            "請在 .env 設定 SUPABASE_URL 和 SUPABASE_SECRET_KEY"
        )

    from supabase import create_client
    return create_client(url, key)


def get_bucket():
    name = os.environ.get("SUPABASE_BUCKET", "lostfound").strip()
    return get_client().storage.from_(name)


def use_local_storage():
    """未設定 Supabase 時改存本機 uploads 資料夾（方便本機直接試用）。"""
    return not (os.environ.get("SUPABASE_URL", "").strip()
                and os.environ.get("SUPABASE_SECRET_KEY", "").strip())


def _local_path(filename):
    folder = Path(os.environ.get("UPLOAD_DIR", str(BASE / "uploads"))).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    path = (folder / Path(filename).name).resolve()
    if path.parent != folder:
        raise ValueError("檔名無效")
    return path


def upload_photo_bytes(filename, data):
    if use_local_storage():
        _local_path(filename).write_bytes(data)
        return filename
    return get_bucket().upload(
        path=filename,
        file=data,
        file_options={
            "content-type": "image/jpeg",
            "upsert": "false",
        },
    )


def download_photo_bytes(filename):
    if use_local_storage():
        return _local_path(filename).read_bytes()
    return get_bucket().download(filename)


def delete_photo(filename):
    if use_local_storage():
        _local_path(filename).unlink(missing_ok=True)
        return None
    return get_bucket().remove([filename])

def photo_response(filename, blurred=False, mosaic=False):
    """blurred：前台模糊預覽；mosaic：證件／錢包改用粗馬賽克，避免看出姓名、證號。"""
    from io import BytesIO

    from flask import abort, send_file
    from PIL import Image, ImageFilter

    try:
        data = download_photo_bytes(filename)
    except Exception:
        abort(
            502,
            description="目前無法讀取雲端照片，請稍後再試",
        )

    if blurred:
        try:
            with Image.open(BytesIO(data)) as image:
                preview = image.convert("RGB")
                preview.thumbnail((400, 400))
                if mosaic:
                    small = preview.resize((max(1, preview.width // 24), max(1, preview.height // 24)),
                                           Image.BILINEAR)
                    preview = small.resize(preview.size, Image.NEAREST).filter(
                        ImageFilter.GaussianBlur(radius=4))
                else:
                    preview = preview.filter(
                        ImageFilter.GaussianBlur(radius=12)
                    )

                buffer = BytesIO()
                preview.save(buffer, "JPEG", quality=80)
                data = buffer.getvalue()

        except (
            OSError,
            ValueError,
            Image.DecompressionBombError,
        ):
            abort(502, description="雲端照片格式無法讀取")

    response = send_file(
        BytesIO(data),
        mimetype="image/jpeg",
        max_age=0,
        etag=False,
    )

    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"

    return response