"""Fetch public YouTube and Loom recordings from the grading workstation."""

import argparse
import asyncio
import hmac
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from aiohttp import web

from recording_link import LOOM_ID, YOUTUBE_ID

PORT = 8768


def fetch_video(video_id, folder, provider):
    address = (f"https://www.loom.com/share/{video_id}" if provider == "Loom"
               else f"https://www.youtube.com/watch?v={video_id}")
    run = subprocess.run([
        sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-plugin-dirs",
        "--no-remote-components", "--js-runtimes", "node", "--no-playlist",
        "--socket-timeout", "20", "--retries", "1", "--match-filters", "duration <= 900 & !is_live",
        "--max-filesize", "512M", "--quiet", "--no-warnings",
        "-f", "bv[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/(bv*[height<=1080]+ba)",
        "--merge-output-format", "mp4", "--remux-video", "mp4",
        "-o", "recording.%(ext)s", "--", address,
    ], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, text=True,
       encoding="utf-8", errors="replace", timeout=420,
       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if run.returncode:
        raise ValueError(f"The workstation could not download this {provider} recording. Check that the link opens without signing in.")
    recording = folder / "recording.mp4"
    if not recording.is_file():
        raise ValueError(f"Use an accessible {provider} recording under 15 minutes and 1 GB.")
    if recording.stat().st_size > 1024 ** 3:
        raise ValueError(f"The {provider} recording exceeds the 1 GB limit.")
    probe = subprocess.run([
        "ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
        "-of", "json", recording.name,
    ], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15,
       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    media = json.loads(probe.stdout)
    tracks = {stream["codec_type"] for stream in media["streams"]}
    if "video" not in tracks or (provider == "YouTube" and "audio" not in tracks):
        raise ValueError(f"{provider} did not provide the required recording tracks.")
    if not 0 < float(media["format"]["duration"]) <= 900:
        raise ValueError(f"Use a {provider} recording up to 15 minutes long.")
    return recording


async def maintain_tunnel(host, port):
    while True:
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "ssh", "-NT", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                "-R", f"127.0.0.1:{port}:127.0.0.1:{port}", host,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            await process.wait()
        except OSError:
            pass
        finally:
            if process is not None and process.returncode is None:
                process.terminate()
                await process.wait()
        await asyncio.sleep(5)


def create_app(token, ssh_host=None, port=PORT):
    lock = asyncio.Lock()

    async def get_recording(request, provider="YouTube"):
        supplied = request.headers.get("Authorization", "").encode("utf-8")
        if not hmac.compare_digest(supplied, b"Bearer " + token):
            raise web.HTTPUnauthorized()
        video_id = request.match_info["video_id"]
        identifier = LOOM_ID if provider == "Loom" else YOUTUBE_ID
        if not identifier.fullmatch(video_id):
            raise web.HTTPBadRequest(text=f"Use a link to one {provider} video.")
        async with lock:
            with tempfile.TemporaryDirectory(prefix="ensign-youtube-") as temporary:
                try:
                    recording = await asyncio.to_thread(fetch_video, video_id, Path(temporary), provider)
                except ValueError as error:
                    raise web.HTTPUnprocessableEntity(text=str(error)) from error
                except (subprocess.SubprocessError, OSError, KeyError) as error:
                    raise web.HTTPBadGateway(text=f"The workstation could not prepare the {provider} recording.") from error
                response = web.StreamResponse(headers={
                    "Content-Type": "video/mp4", "Content-Length": str(recording.stat().st_size),
                })
                await response.prepare(request)
                with recording.open("rb") as source:
                    while chunk := source.read(256 * 1024):
                        await response.write(chunk)
                await response.write_eof()
                return response

    async def tunnel(app):
        task = asyncio.create_task(maintain_tunnel(ssh_host, port))
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def get_loom(request):
        return await get_recording(request, "Loom")

    app = web.Application()
    app.router.add_get("/recordings/{video_id}", get_recording, allow_head=False)
    app.router.add_get("/loom/{video_id}", get_loom, allow_head=False)
    if ssh_host:
        app.cleanup_ctx.append(tunnel)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--ssh-host")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    secret = args.token_file.read_bytes().strip()
    if len(secret) < 32:
        parser.error("The worker token must be at least 32 bytes.")
    web.run_app(create_app(secret, args.ssh_host, args.port), host="127.0.0.1", port=args.port,
                access_log=None, print=None)
