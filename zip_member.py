"""Stream an Archive ZIP member, which is not an ordinary ia CLI file."""

import re
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from app import MAX_BYTES, MIN_FREE


class TransferError(Exception):
    pass


def member_url(item, outer, member):
    path = "/".join((quote(item, safe=""), quote(outer), quote(member, safe="")))
    return f"https://archive.org/download/{path}"


def allowed_url(url):
    address = urlsplit(url)
    return address.scheme == "https" and bool(
        re.fullmatch(
            r"(?:archive\.org|www\.archive\.org|ia\d+\.(?:us|eu)\.archive\.org)", address.netloc
        )
    )


def open_member(session, url, offset):
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    for _ in range(6):
        if not allowed_url(url):
            raise TransferError("Archive redirected to an unsupported host.")
        response = session.get(url, headers=headers, timeout=30, stream=True, allow_redirects=False)
        if response.status_code not in {301, 302, 303, 307, 308}:
            return response
        with response:
            location = response.headers.get("Location")
            if not location:
                raise TransferError("Archive redirect did not specify a destination.")
            url = urljoin(url, location)
    raise TransferError("Too many Archive redirects.")


def transfer(session, url, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    offset = target.stat().st_size if target.exists() else 0
    with open_member(session, url, offset) as response:
        status = response.status_code
        if status not in {200, 206}:
            raise TransferError(f"Archive returned HTTP {status}.")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise TransferError("Unexpected content encoding.")
        content_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
        if content_type == "text/html" and target.suffix.lower() not in {".html", ".htm"}:
            raise TransferError("Archive returned an HTML page instead of the file.")
        if status == 206:
            match = re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
            )
            if not match:
                raise TransferError("Invalid partial response.")
            start, end, total = map(int, match.groups())
            if start != offset or not start <= end == total - 1:
                raise TransferError("Archive returned an unexpected byte range.")
        else:
            offset = 0  # ZIP member endpoints may ignore Range; never append a full response.
            length = response.headers.get("Content-Length", "")
            total = int(length) if length.isdecimal() else None
        if total is not None and not 0 < total <= MAX_BYTES:
            raise TransferError("Archive file is empty or exceeds the size limit.")
        if total is not None:
            print(f"IA_WEBUI_TOTAL={total}", file=sys.stderr, flush=True)
        written = offset
        last_report = 0
        with target.open("ab" if offset else "wb") as stream:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                written += len(chunk)
                if (
                    written > MAX_BYTES
                    or (total is not None and written > total)
                    or shutil.disk_usage(target.parent).free < MIN_FREE + len(chunk)
                ):
                    raise TransferError("Download stopped: file too large or disk space is low.")
                stream.write(chunk)
                now = time.monotonic()
                if total and now - last_report >= 1:
                    print(f"{written * 100 // total}%|", file=sys.stderr, flush=True)
                    last_report = now
        if not written or (total is not None and written != total):
            raise TransferError("Incomplete Archive response.")


def main():
    from internetarchive import get_session

    item, outer, member, output, *config = sys.argv[1:]
    try:
        with get_session(config_file=config[0] if config else None) as session:
            transfer(session, member_url(item, outer, member), Path(output))
    except TransferError as error:
        print(error, file=sys.stderr)
        return 1
    except Exception:
        print("Archive ZIP member could not be downloaded.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
