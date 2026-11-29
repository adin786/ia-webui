# ia-webui

A small, unofficial web companion to the Internet Archive [`ia` CLI](https://archive.org/developers/internetarchive/cli.html).
Paste a direct `https://archive.org/download/...` file URL and let your server
download it. One worker, a persistent queue, progress and real transfer speed,
pause/resume/cancel, and dismissible history. No database server or frontend
build. Use it for files you are authorized to download; it does not bypass
Archive permissions or collect whole items.

See [the benchmark](BENCHMARKS.md) for image size, memory, CPU, and how the
mobile UI and deployment compare with other self-hosted download managers.

## Install with Docker

The default image is `ghcr.io/adin786/ia-webui:latest` (amd64 and arm64).
Use a version tag or digest for a pinned deployment. Save the example
[`compose.yaml`](compose.yaml) to an empty directory, and run:

```sh
install -d -m 0700 credentials state downloads
docker run --rm -it --user "$(id -u):$(id -g)" \
  -v "$PWD/credentials:/credentials" \
  ghcr.io/adin786/ia-webui:latest \
  python /app/setup.py web --username admin
PUBLIC_ORIGIN=https://ia.example.org docker compose up -d
```

Set Compose's `user` to the UID/GID that owns the directories if it isn't
`1000:1000`. Put the app behind a trusted HTTPS reverse proxy forwarding to the
loopback port `8080`. `PUBLIC_ORIGIN` must be the exact HTTPS URL without a path
or trailing slash; separate multiple allowed origins with commas. Use a private
network. Web sessions expire after eight hours or on restart.

### Optional Archive login

Public downloads need no Archive credentials. If a file requires your authorized
Archive session, run the same `docker run` command above with
`python /app/setup.py archive` instead of `python /app/setup.py web --username admin`.
Then enable `IA_CONFIG_FILE` and its secret in the example Compose. Setup prompts
without echoing input and saves only session cookies, not the account password
or S3 keys. Rerun setup if the session expires. Recreate the web container after
replacing a file-backed Compose secret.

`WEB_AUTH_FILE` points to a locally generated password hash file.
`IA_CONFIG_FILE` points to the optional `ia` configuration file. Set both to
paths mounted read-only; the app accepts Docker Compose secrets, or ordinary
file mounts with `0400` or `0600` permissions readable by the runtime user.
For local Compose, the secret source file's host permissions and ownership
matter. Do not put credentials or state in Git. The browser only receives the
app's separate, HttpOnly web session cookie.

### Optional reverse-proxy login

Local login is on by default. If an existing reverse proxy already requires
authentication for **all routes**, set `WEB_AUTH_MODE=proxy` and remove the
`WEB_AUTH_FILE` setting and `web_auth` secret. This hides the app's sign-in page;
the app then trusts the proxy to restrict access. Keep the backend inaccessible
to users directly (e.g. bind only to loopback on the proxy host). The HTTPS
origin check remains on. This does not change Archive account authentication.

## Optional destinations

With no configuration, files go directly to `/downloads`, the destination
selector is hidden, and all file extensions are accepted. For named
destinations, mount a read-only JSON file and set `APP_CONFIG_FILE` to its path:

```json
{
  "default_destination": "general",
  "show_destinations": true,
  "staging": ".ia-webui-staging",
  "destinations": {
    "general": {"label": "Downloads", "directory": "general"},
    "documents": {
      "label": "Documents",
      "directory": "documents",
      "extensions": [".pdf", ".epub"],
      "unpack_single_zip": true
    }
  }
}
```

Directories are relative to `/downloads` and must be on the same mount as the
staging directory. Set `show_destinations` to `false` to always use the default.
The optional extension list applies only to that destination. ZIP files stay
intact unless `unpack_single_zip` is enabled; that mode extracts exactly one
matching member. Completed files are published without overwriting existing
files. Clearing history never deletes downloads. Pausing retains partial data;
the CLI resumes it when the server supports ranges.

Downloads are limited to 32 GiB each, with 4 GiB of disk space held in reserve.
Downloaded content is not scanned for malware; only queue trusted files.

## Develop locally

Run tests with `python3 -m unittest -v`. Build with `docker build -t ia-webui .`.
The browser UI is plain HTML, CSS and JavaScript with no third-party assets.
