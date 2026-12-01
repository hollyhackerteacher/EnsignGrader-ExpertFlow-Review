"""Resolve and download public recordings without forwarding credentials."""

import asyncio
import ipaddress
import json
import os
import re
import socket
from collections import deque
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, TCPConnector
from aiohttp.abc import AbstractResolver
from yarl import URL

VIDEO_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv"}
PUBLIC_IPV6 = ipaddress.ip_network("2000::/3")
SIX_TO_FOUR = ipaddress.ip_network("2002::/16")
PAGE_LIMIT = 2 * 1024 ** 2
HTML_TYPES = {"text/html", "application/xhtml+xml"}
VIDEO_TYPES = {"video/mp4", "video/quicktime", "video/webm", "video/x-matroska"}
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
LOOM_ID = re.compile(r"[a-fA-F0-9]{32}")
BARE_VIDEO_HOST = re.compile(
    r"(?://)?(?:[a-z0-9-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com|loom\.com)(?=[/?#]|$)",
    re.ASCII | re.IGNORECASE,
)
YOUTUBE_TOKEN_FILE = os.environ.get("ENSIGN_YOUTUBE_WORKER_TOKEN_FILE")


class LinkError(ValueError):
    pass


def is_youtube(url):
    host = (url.raw_host or "").lower().rstrip(".")
    return any(host == name or host.endswith("." + name)
               for name in ("youtube.com", "youtu.be", "youtube-nocookie.com"))


def youtube_video_id(url):
    host = (url.raw_host or "").lower().rstrip(".")
    path = url.path.strip("/").split("/")
    if host == "youtu.be" and len(path) == 1:
        video_id = path[0]
    elif path == ["watch"]:
        video_id = url.query.get("v", "")
    elif len(path) == 2 and path[0] in {"shorts", "embed", "live"}:
        video_id = path[1]
    else:
        video_id = ""
    if not YOUTUBE_ID.fullmatch(video_id):
        raise LinkError("Paste a link to one YouTube recording.")
    return video_id


def is_google_drive(url):
    return (url.raw_host or "").casefold().rstrip(".") in {"drive.google.com", "docs.google.com"}


def is_loom(url):
    return (url.raw_host or "").lower().rstrip(".") in {"loom.com", "www.loom.com"}


def loom_video_id(url):
    parts = url.path.strip("/").split("/")
    if len(parts) != 2 or parts[0] not in {"share", "embed"} or not LOOM_ID.fullmatch(parts[1]):
        raise LinkError("Use a link to one Loom recording.")
    return parts[1].lower()


def check_video_host(url):
    if is_youtube(url):
        if not YOUTUBE_TOKEN_FILE:
            raise LinkError(
                "A YouTube link opens the player. Ask the student for the original recording or "
                "an MP4 they export from YouTube Studio, then choose Upload a file."
            )
        youtube_video_id(url)
    elif is_loom(url):
        if not YOUTUBE_TOKEN_FILE:
            raise LinkError("The Loom worker is unavailable. Upload the recording or try later.")
        loom_video_id(url)


def normalized_recording_url(raw):
    raw = raw.strip()
    if BARE_VIDEO_HOST.match(raw) or re.match(r"^(?://)?(?:drive|docs)\.google\.com(?=[/?#])", raw, re.I):
        raw = "https://" + raw.removeprefix("//")
    url = parse_link(raw)
    if is_youtube(url):
        return f"https://www.youtube.com/watch?v={youtube_video_id(url)}"
    if is_loom(url):
        return f"https://www.loom.com/share/{loom_video_id(url)}"
    return str(url)


def public_address(address):
    ip = ipaddress.ip_address(address)
    return (ip.is_global and not ip.is_multicast and not ip.is_reserved
            and (ip.version == 4 or ip in PUBLIC_IPV6 and ip not in SIX_TO_FOUR))


def parse_link(raw):
    message = "Paste a public HTTPS link to the recording."
    if not raw or len(raw) > 8192 or any(character.isspace() for character in raw):
        raise LinkError(message)
    try:
        url = URL(raw)
        host = (url.raw_host or "").rstrip(".")
        if url.scheme != "https" or not host or url.port != 443 or url.raw_user is not None:
            raise LinkError(message)
    except (ValueError, UnicodeError) as error:
        raise LinkError(message) from error
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Reject numeric shorthand and ambiguous hostnames before aiohttp interprets them.
        if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*", host, re.I):
            raise LinkError(message) from None
    else:
        if not public_address(address):
            raise LinkError(message)
    return url.with_fragment(None)


def link_filename(url):
    filename = PurePosixPath(url.path).name.replace("\\", "/").rsplit("/", 1)[-1]
    if PurePosixPath(filename).suffix.lower() in VIDEO_EXTENSIONS:
        return filename[:240]
    return "Linked recording"


class PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        results = await asyncio.get_running_loop().getaddrinfo(
            host, port, family=family, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP,
        )
        if not results or any(not public_address(record[4][0]) for record in results):
            raise LinkError("The link must point to a publicly reachable video.")
        # Pass the checked addresses directly to the connector. It must never resolve the host again.
        return [{"hostname": host, "host": address[0], "port": address[1],
                 "family": family, "proto": protocol, "flags": socket.AI_NUMERICHOST}
                for family, _, protocol, _, address in results]

    async def close(self):
        pass


class RecordingPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources = []
        self.base = None
        self.video_depth = 0
        self.structured_data = None

    def add(self, priority, value):
        if isinstance(value, str) and value.strip() and len(self.sources) < 64:
            self.sources.append((priority, value.strip()))

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        source = attrs.get("src") or attrs.get("data-src")
        if tag == "video":
            self.video_depth += 1
            self.add(1, source)
        elif tag == "source" and self.video_depth:
            self.add(1, source)
        elif tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"}:
                self.add(2, attrs.get("content"))
            elif key == "twitter:player":
                self.add(3, attrs.get("content"))
        elif tag == "base" and self.base is None:
            self.base = attrs.get("href")
        elif tag == "iframe" and source:
            descriptor = " ".join((attrs.get("title") or "", source.partition("?")[0]))
            if "allowfullscreen" in attrs or re.search(r"embed|player|video|recording", descriptor, re.I):
                self.add(4, source)
        elif tag == "a" and "download" in attrs:
            self.add(2, attrs.get("href"))
        elif tag == "script" and (attrs.get("type") or "").lower() == "application/ld+json":
            self.structured_data = []

    def handle_data(self, data):
        if self.structured_data is not None:
            self.structured_data.append(data)

    def handle_endtag(self, tag):
        if tag == "video" and self.video_depth:
            self.video_depth -= 1
        elif tag == "script" and self.structured_data is not None:
            raw = "".join(self.structured_data)
            self.structured_data = None
            try:
                nodes = [json.loads(raw)]
            except (ValueError, RecursionError):
                return
            while nodes and len(self.sources) < 64:
                item = nodes.pop()
                if isinstance(item, dict):
                    types = item.get("@type", [])
                    if isinstance(types, str):
                        types = [types]
                    if isinstance(types, list) and any(
                        isinstance(kind, str) and kind.rsplit("/", 1)[-1] == "VideoObject" for kind in types
                    ):
                        self.add(0, item.get("contentUrl"))
                        self.add(3, item.get("embedUrl"))
                    nodes.extend(reversed(item.values()))
                elif isinstance(item, list):
                    nodes.extend(reversed(item))

    def links(self, address):
        base = resolve_reference(address, self.base) or address
        candidates = sorted(self.sources, key=lambda item: item[0])
        return list(dict.fromkeys(
            resolved for _, raw in candidates if (resolved := resolve_reference(base, raw))
        ))


def resolve_reference(address, reference):
    if reference:
        try:
            return parse_link(str(address.join(URL(reference))))
        except (ValueError, UnicodeError):
            return None
    return None


async def read_prefix(stream, count):
    try:
        return await stream.readexactly(count)
    except asyncio.IncompleteReadError as error:
        return error.partial


async def fetch_candidate(session, url, referrer, destination, limit):
    headers = {"Referer": f"{referrer.origin()}/"} if referrer else {}
    for _ in range(6):
        if is_youtube(url) or is_loom(url):
            await download_from_workstation(url, destination, limit)
            return url, None
        async with session.get(url, allow_redirects=False, headers=headers) as response:
            if response.status in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                resolved = resolve_reference(url, response.headers["Location"])
                if not resolved:
                    raise LinkError("The link redirected to an invalid or private address.")
                url = resolved
                continue
            if response.status in {401, 403, 404, 410}:
                raise LinkError("The recording is private, unavailable, or expired. Check its sharing settings or upload the file.")
            if response.status != 200:
                raise LinkError(f"The recording host returned HTTP {response.status}. Check the link or upload the file.")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise LinkError("The recording host returned an encoded response. Try another sharing link or upload the file.")

            prefix = await read_prefix(response.content, 512)
            if response.content_type in HTML_TYPES or re.match(
                rb"(?:\xef\xbb\xbf)?\s*<(?:!doctype\s+html|html\b|head\b)", prefix, re.I
            ):
                remaining = await read_prefix(response.content, PAGE_LIMIT - len(prefix))
                page = RecordingPage()
                try:
                    encoding = response.charset or "utf-8"
                    content = (prefix + remaining).decode(encoding, errors="replace")
                except LookupError:
                    content = (prefix + remaining).decode("utf-8", errors="replace")
                page.feed(content)
                page.close()
                return url, page.links(url)

            if not prefix:
                raise LinkError("The link returned an empty download.")
            if (response.content_type not in VIDEO_TYPES
                    and not prefix.startswith(b"\x1a\x45\xdf\xa3")
                    and prefix[4:8] not in {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}):
                raise LinkError("The link did not return an MP4, MOV, WebM, or MKV video.")
            count = len(prefix)
            if count > limit or response.content_length is not None and response.content_length > limit:
                raise LinkError("The linked video exceeds the 1 GB limit.")
            with destination.open("xb") as output:
                output.write(prefix)
                async for chunk in response.content.iter_chunked(256 * 1024):
                    count += len(chunk)
                    if count > limit:
                        raise LinkError("The linked video exceeds the 1 GB limit.")
                    output.write(chunk)
            return url, None
    raise LinkError("The link redirected too many times. Try another sharing link or upload the file.")


async def download_from_workstation(url, destination, limit):
    check_video_host(url)
    if is_loom(url):
        provider, path = "Loom", f"loom/{loom_video_id(url)}"
    else:
        provider, path = "YouTube", f"recordings/{youtube_video_id(url)}"
    unavailable = f"The {provider} worker is unavailable. Leave the grading workstation running and retry the link."
    try:
        token = Path(YOUTUBE_TOKEN_FILE).read_text(encoding="ascii").strip()
        timeout = ClientTimeout(total=490, connect=8)
        async with ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.get(
                f"http://127.0.0.1:8768/{path}",
                headers={"Authorization": f"Bearer {token}"}, allow_redirects=False,
            ) as response:
                if response.status in {422, 502}:
                    message = await response.content.read(512)
                    raise LinkError(message.decode("utf-8", errors="replace").strip())
                if response.status != 200 or response.content_type != "video/mp4":
                    raise LinkError(unavailable)
                if response.content_length is None or not 0 < response.content_length <= limit:
                    raise LinkError(f"The {provider} recording exceeds the 1 GB limit or is empty.")
                with destination.open("xb") as output:
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        output.write(chunk)
    except (ClientError, TimeoutError, OSError) as error:
        raise LinkError(unavailable) from error


async def download(url, destination, limit):
    timeout = ClientTimeout(connect=12, sock_read=30)
    connector = TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    try:
        async with asyncio.timeout(600), ClientSession(
            connector=connector, cookie_jar=DummyCookieJar(), timeout=timeout,
            auto_decompress=False, trust_env=False, headers={"Accept-Encoding": "identity"},
        ) as session:
            queue = deque([(url, None, 0)])
            visited = set()
            while queue and len(visited) < 12:
                candidate, referrer, depth = queue.popleft()
                if candidate in visited:
                    continue
                visited.add(candidate)
                try:
                    address, links = await fetch_candidate(session, candidate, referrer, destination, limit)
                except (ClientError, TimeoutError, OSError, LinkError):
                    if depth == 0:
                        raise
                    destination.unlink(missing_ok=True)
                    continue
                if links is None:
                    return
                if depth < 2:
                    queue.extend((link, address, depth + 1) for link in links[:10])
            raise LinkError(
                "The viewing page did not expose a video the grader could play. "
                "Check that the recording opens without signing in, or upload a copy."
            )
    except (ClientError, TimeoutError, OSError) as error:
        raise LinkError("Could not download the recording. Check the link or upload the file.") from error
