from __future__ import annotations

import argparse
import asyncio
import hashlib
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .auth import SESSION_COOKIE, SESSION_TTL, AuthStore
from .config import (
    APP_ROOT,
    OUTPUT_DIR,
    RECOMMENDED_IMAGE_SUFFIX,
    RECOMMENDED_VIDEO_SUFFIX,
    load_settings,
    SECRET_KEYS,
    public_settings,
)
from .db import Database
from .engine import TaskManager, load_accounts, safe_name
from .library import STATUSES
from .products import MAX_IMAGE_BYTES
from .user_settings import SettingsStore

STATIC_DIR = Path(__file__).resolve().parent / "static"
database = Database()
user_settings = SettingsStore(database)
manager: TaskManager | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global manager
    manager = TaskManager(database)
    warm = asyncio.create_task(warm_posters())
    try:
        yield
    finally:
        warm.cancel()
        await manager.stop_all()


# No public API docs: the dashboard may be exposed through a Cloudflare tunnel.
app = FastAPI(title="AutoCreateVideo", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
auth = AuthStore(database)

# Reachable without a session: the login page, its assets and the login call itself.
PUBLIC_PATHS = {"/login", "/login.html", "/login.js", "/style.css", "/api/auth/login", "/favicon.ico"}


def client_ip(request: Request) -> str:
    # Behind cloudflared the real visitor IP is only in CF-Connecting-IP.
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")


def is_https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",                     # no embedding in other sites (clickjacking)
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def _host_of(value: str) -> str:
    return value.split("://", 1)[-1].split("/", 1)[0].strip().lower()


def is_cross_site(request: Request) -> bool:
    """A state-changing request sent by another website's page (CSRF)."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        return True
    origin = request.headers.get("origin")
    # Same-origin pages send Origin = scheme://<the Host they called>, also behind cloudflared.
    return bool(origin) and origin != "null" and _host_of(origin) != _host_of(request.headers.get("host", ""))


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if request.method not in SAFE_METHODS and is_cross_site(request):
        response = JSONResponse({"detail": "Yêu cầu từ trang web khác bị chặn"}, status_code=403)
    elif path in PUBLIC_PATHS:
        response = await call_next(request)
    else:
        user = auth.user_for(request.cookies.get(SESSION_COOKIE))
        if user is None:
            if path.startswith("/api/") or path.startswith("/files/"):
                response = JSONResponse({"detail": "Chưa đăng nhập"}, status_code=401)
            else:
                response = RedirectResponse("/login", status_code=303)
        else:
            request.state.user = user
            response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if not path.startswith(("/api/", "/files/")):
        # Pages / CSS / JS: always revalidate (ETag makes it cheap) so a UI update is
        # picked up without a hard refresh.
        response.headers["Cache-Control"] = "no-cache"
    return response


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


@app.get("/login")
async def login_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "login.html", headers={"Cache-Control": "no-store"})


@app.post("/api/auth/login")
async def login(body: LoginRequest, request: Request) -> JSONResponse:
    ip = client_ip(request)
    if auth.is_locked(ip):
        raise HTTPException(429, "Sai quá nhiều lần. Vui lòng thử lại sau 15 phút.")
    token = auth.login(body.username, body.password, ip, request.headers.get("user-agent", ""))
    if token is None:
        raise HTTPException(401, "Sai tên đăng nhập hoặc mật khẩu")
    response = JSONResponse({"ok": True})
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL, httponly=True,
                        samesite="lax", secure=is_https(request), path="/")
    return response


@app.post("/api/auth/logout")
async def logout(request: Request) -> JSONResponse:
    auth.logout(request.cookies.get(SESSION_COOKIE))
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@app.get("/api/auth/me")
async def me(request: Request) -> dict[str, Any]:
    return {"username": request.state.user["username"]}


@app.post("/api/auth/password")
async def change_password(body: PasswordChange, request: Request) -> dict[str, Any]:
    try:
        auth.change_password(request.state.user["id"], body.current_password, body.new_password,
                             request.cookies.get(SESSION_COOKIE))
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}

def username(request: Request) -> str | None:
    user = getattr(request.state, "user", None)
    return user["username"] if user else None


def settings_for(request: Request) -> dict[str, Any]:
    """The signed-in user's settings (each user has their own; shared ones come from settings.json)."""
    return user_settings.get(username(request))


@app.get("/api/settings")
async def get_settings(request: Request) -> dict[str, Any]:
    return public_settings(settings_for(request))


@app.get("/api/settings/templates")
async def settings_templates() -> dict[str, str]:
    return {"image_suffix": RECOMMENDED_IMAGE_SUFFIX, "video_suffix": RECOMMENDED_VIDEO_SUFFIX}


@app.put("/api/settings")
async def put_settings(body: dict[str, Any], request: Request) -> dict[str, Any]:
    current = settings_for(request)
    for name in SECRET_KEYS:
        # An empty key field means "keep the saved key".
        if not body.get(name):
            body[name] = current.get(name, "")
        if body.get(f"{name}_clear"):
            body[name] = ""
    return public_settings(user_settings.save(username(request), {**current, **body}))


# ---- products: name / notes / photo list in the database, photo files in products/<slug>/
MAX_UPLOAD_FILES = 30


class ProductCreate(BaseModel):
    name: str
    display_name: str = ""
    notes: str = ""


class ProductUpdate(BaseModel):
    display_name: str | None = None
    notes: str | None = None


def product_call(fn, *args):
    """Runs a ProductStore call, turning its errors into HTTP answers."""
    try:
        return fn(*args)
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy sản phẩm hoặc ảnh") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/products")
async def products() -> dict[str, Any]:
    root = manager.products.root()
    return {"dir": str(root), "exists": root.is_dir(), "products": manager.products.list()}


@app.post("/api/products", status_code=201)
async def create_product(body: ProductCreate, request: Request) -> dict[str, Any]:
    return product_call(manager.products.create, body.name, body.display_name, body.notes, username(request))


@app.patch("/api/products/{name}")
async def update_product(name: str, body: ProductUpdate) -> dict[str, Any]:
    return product_call(manager.products.update, name, body.display_name, body.notes)


@app.get("/api/products/{name}/thumb")
async def product_thumb(name: str) -> FileResponse:
    images = product_call(manager.products.image_paths, name)
    if not images:
        raise HTTPException(404)
    return FileResponse(images[0])


@app.get("/api/products/{name}/images")
async def product_images(name: str) -> dict[str, Any]:
    return product_call(manager.products.get, name)


@app.get("/api/products/{name}/images/{filename}")
async def product_image_file(name: str, filename: str) -> FileResponse:
    return FileResponse(product_call(manager.products.image_file, name, filename))


@app.post("/api/products/{name}/images")
async def upload_product_images(name: str, request: Request, files: list[UploadFile] = File(...)) -> dict[str, Any]:
    product_call(manager.products.folder, name)
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(400, f"Tối đa {MAX_UPLOAD_FILES} ảnh mỗi lần")
    saved, rejected = [], []
    for upload in files:
        original = Path(upload.filename or "image").name
        try:
            saved.append(manager.products.add_image(name, await upload.read(MAX_IMAGE_BYTES + 1),
                                                    original, username(request)))
        except ValueError as exc:
            rejected.append(f"{original}: {exc}")
    return {"saved": saved, "rejected": rejected}


@app.post("/api/products/{name}/images/{filename}/main")
async def set_main_image(name: str, filename: str) -> dict[str, Any]:
    """The main photo is always sent first to VideoScript and Muse; only one per product."""
    return product_call(manager.products.set_main, name, filename)


@app.delete("/api/products/{name}/images/{filename}")
async def delete_product_image(name: str, filename: str) -> dict[str, Any]:
    return product_call(manager.products.delete_image, name, filename)


@app.get("/api/accounts")
async def accounts() -> dict[str, Any]:
    settings = load_settings()
    items = load_accounts(Path(settings["muse_accounts_dir"]))
    usage = manager.pool.usage()
    for item in items:
        item["busy"] = usage.get(item["id"], 0)
        item.pop("state_dir", None)
    return {"accounts": items, "usable": sum(a["usable"] for a in items),
            "max_chats": settings["account_max_chats"]}


@app.get("/api/videoscript/options")
async def videoscript_options() -> dict[str, Any]:
    base = load_settings()["videoscript_url"].rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            backgrounds = (await client.get(f"{base}/api/backgrounds")).json()
            shapes = (await client.get(f"{base}/api/bag-shapes")).json()
        return {"online": True, "backgrounds": backgrounds, "bag_shapes": shapes}
    except Exception as exc:
        return {"online": False, "error": str(exc), "backgrounds": [], "bag_shapes": []}


# ---- tasks: every "Bắt đầu" is a task; tasks run side by side and stay in the history
class StartRequest(BaseModel):
    mode: str = "manual"  # "manual" | "random"
    products: list[str] = []
    count: int = 1


def task_call(fn, *args):
    try:
        return fn(*args)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy task") from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/tasks")
async def list_tasks(limit: int = 30, offset: int = 0, detail: str = "") -> dict[str, Any]:
    """History (newest first) plus the full state of the tasks listed in `detail`
    (comma separated ids: the ones expanded in the dashboard)."""
    data = manager.list_tasks(max(1, min(limit, 200)), max(0, offset))
    details = {}
    for task_id in [t for t in detail.split(",") if t][:20]:
        try:
            details[task_id] = manager.get_task_slim(task_id)
        except KeyError:
            pass
    data["details"] = details
    return data


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str) -> dict[str, Any]:
    return task_call(manager.get_task_slim, task_id)


@app.get("/api/tasks/{task_id}/variants/{variant_id}")
async def get_task_variant(task_id: str, variant_id: str) -> dict[str, Any]:
    """Prompts, last Muse reply and log of one video (left out of the task refresh)."""
    return task_call(manager.get_variant, task_id, variant_id)


@app.post("/api/tasks", status_code=201)
async def create_task(body: StartRequest, request: Request) -> dict[str, Any]:
    settings = settings_for(request)
    if body.mode == "random":
        names = manager.random_products(body.count)
    else:
        names = list(dict.fromkeys(body.products))
    task = task_call(manager.create, settings, names, username(request))
    return task_call(manager.get_task_slim, task["run"]["id"])


@app.post("/api/tasks/{task_id}/retry")
async def retry_task(task_id: str, request: Request) -> dict[str, Any]:
    task_call(manager.retry, task_id, settings_for(request))
    return task_call(manager.get_task_slim, task_id)


@app.post("/api/tasks/{task_id}/stop")
async def stop_task(task_id: str) -> dict[str, Any]:
    try:
        await manager.stop(task_id)
        return manager.get_task_slim(task_id)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy task") from exc


@app.delete("/api/tasks/{task_id}")
async def delete_task(task_id: str) -> dict[str, Any]:
    task_call(manager.delete, task_id)
    return {"ok": True}


@app.get("/api/tasks/{task_id}/download")
async def download_videos(task_id: str, product: str | None = None) -> FileResponse:
    """All finished videos of a task (or one of its products) as one zip."""
    run = task_call(manager.get_task, task_id)["run"]
    entries: list[tuple[Path, str]] = []
    for item in run["products"]:
        if product and item["name"] != product:
            continue
        for variant in item["variants"]:
            for index, url in enumerate(variant.get("videos") or ([variant["video"]] if variant.get("video") else [])):
                path = OUTPUT_DIR / url.removeprefix("/files/")
                if path.is_file():
                    suffix = f"_{index + 1}" if index else ""
                    entries.append((path, f"{safe_name(item['name'])}_v{variant['index']}{suffix}.mp4"))
    if not entries:
        raise HTTPException(404, "Chưa có video nào hoàn tất")
    name = f"videos_{run['id']}" + (f"_{safe_name(product)}" if product else "") + ".zip"
    target = Path(tempfile.gettempdir()) / f"autovideo_{uuid.uuid4().hex}.zip"
    # Videos are already compressed: store them without recompressing.
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
        for path, arcname in entries:
            archive.write(path, arcname)
    return FileResponse(target, media_type="application/zip", filename=name,
                        background=BackgroundTask(target.unlink, missing_ok=True))


# ---- video posters: a small JPEG instead of loading every video just to show its first frame
# (each card used to fetch part of a ~16 MB file; through the tunnel / on HTTP/1.1 those
# downloads held the browser's connections and other requests had to wait for them).
POSTER_DIR = APP_ROOT / "cache" / "posters"
_poster_lock = asyncio.Semaphore(2)


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in (Path.home() / "anaconda3" / "Scripts" / "ffmpeg.exe",
                      Path.home() / "anaconda3" / "Library" / "bin" / "ffmpeg.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


FFMPEG = find_ffmpeg()


def _make_poster(video: Path, target: Path) -> bool:
    temp = target.with_name(target.stem + ".part.jpg")
    try:
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-ss", "0.5", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=360:-1", "-q:v", "5", str(temp)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    if temp.is_file() and temp.stat().st_size:
        temp.replace(target)
        return True
    temp.unlink(missing_ok=True)
    return False


async def poster_for(video: Path) -> Path | None:
    stat = video.stat()
    key = hashlib.sha1(f"{video}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()
    poster = POSTER_DIR / f"{key}.jpg"
    if not poster.is_file():
        if not FFMPEG:
            return None
        async with _poster_lock:
            if not poster.is_file():
                POSTER_DIR.mkdir(parents=True, exist_ok=True)
                if not await asyncio.to_thread(_make_poster, video, poster):
                    return None
    return poster


async def warm_posters() -> None:
    """Make missing posters in the background, so the library opens with them ready."""
    await asyncio.sleep(5)
    while True:
        for item in manager.library.list():
            path = manager.library.file_path(item)
            if item["file_exists"] and path.suffix.lower() == ".mp4":
                try:
                    await poster_for(path.resolve())
                except Exception:
                    pass
        await asyncio.sleep(600)  # new videos are covered on the next pass or on first view


@app.get("/api/poster")
async def video_poster(file: str) -> FileResponse:
    """First frame of an output video (`file` = its /files/... url), cached on disk."""
    root = OUTPUT_DIR.resolve()
    video = (OUTPUT_DIR / file.removeprefix("/files/")).resolve()
    if not video.is_relative_to(root) or video.suffix.lower() != ".mp4" or not video.is_file():
        raise HTTPException(404)
    poster = await poster_for(video)
    if poster is None:
        raise HTTPException(404, "Không tạo được ảnh bìa")
    return FileResponse(poster, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=2592000"})


# ---- video library
class LibraryUpdate(BaseModel):
    status: str | None = None
    error_reason: str | None = None
    caption: str | None = None
    hashtags: list[str] | None = None


@app.get("/api/library")
async def library_list() -> dict[str, Any]:
    return {"items": manager.library.list(), "statuses": STATUSES}


@app.patch("/api/library/{item_id}")
async def library_update(item_id: str, body: LibraryUpdate, request: Request) -> dict[str, Any]:
    try:
        return manager.library.update(item_id, user=username(request) or "",
                                      **body.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy video") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/library/errors")
async def library_error_log(date: str | None = None) -> dict[str, Any]:
    """Error log of one day (default: the latest day that has one)."""
    days = manager.library.error_log_days()
    day = date or (days[0] if days else "")
    try:
        text = manager.library.error_log(day) if day else ""
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"days": days, "date": day, "text": text}


class RegenerateRequest(BaseModel):
    engine: str = "muse"        # "muse" | "dola"
    redo_images: bool = False   # image-first videos only: make the scene images again (Muse)


@app.post("/api/library/{item_id}/regenerate", status_code=201)
async def library_regenerate(item_id: str, body: RegenerateRequest, request: Request) -> dict[str, Any]:
    """Remake one video as a new task (the original stays in the library)."""
    try:
        item = manager.library.get(item_id)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy video") from exc
    task = task_call(manager.regenerate, item, body.engine, body.redo_images, settings_for(request), username(request))
    return task_call(manager.get_task_slim, task["run"]["id"])


@app.get("/api/dola/status")
async def dola_status(request: Request) -> dict[str, Any]:
    """Whether dola-render-gateway answers, and how many of its accounts can render now."""
    settings = settings_for(request)
    base = settings["dola_url"].rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            health = (await client.get(f"{base}/health")).json()
    except Exception as exc:
        return {"online": False, "error": str(exc)[:200], "key_set": bool(settings.get("dola_api_key"))}
    accounts = health.get("accounts") or []
    ready = [a for a in accounts if not a.get("rate_limited") and not a.get("quota_blocked")]
    return {"online": True, "accounts": len(accounts), "ready": len(ready),
            "pending": health.get("pending_tasks"), "key_set": bool(settings.get("dola_api_key"))}


@app.get("/api/library/{item_id}/file")
async def library_file(item_id: str) -> FileResponse:
    try:
        item = manager.library.get(item_id)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy video") from exc
    path = manager.library.file_path(item)
    if not path.is_file():
        raise HTTPException(404, "File video không còn trên ổ đĩa")
    manager.library.record_download(item_id)
    filename = f"{safe_name(item['product'])}_v{item.get('variant_index') or 1}_{item['date']}.mp4"
    return FileResponse(path, media_type="video/mp4", filename=filename)


@app.delete("/api/library/{item_id}")
async def library_remove(item_id: str) -> dict[str, Any]:
    """Removes the video from the library only; the file in output/ is kept."""
    try:
        manager.library.remove(item_id)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy video") from exc
    return {"ok": True}


class ApiGZip:
    """Gzip for API answers (JSON shrinks ~6-10x: matters through the tunnel / on phones);
    video, zip and image downloads are passed through untouched."""

    def __init__(self, app) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if (path.startswith("/api/") and not path.endswith(("/file", "/download", "/thumb"))
                and "/images/" not in path and path != "/api/poster"):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app.add_middleware(ApiGZip)

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/files", StaticFiles(directory=OUTPUT_DIR), name="files")
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="AutoCreateVideo dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()
    print(f"AutoCreateVideo: http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
