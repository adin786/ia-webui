<h1 align="center">↓ ia-webui</h1>

<p align="center"><strong>Paste on your phone. Download on your server.</strong></p>

<p align="center">
  <a href="https://github.com/adin786/ia-webui/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/adin786/ia-webui"></a>
  <a href="https://github.com/adin786/ia-webui/actions/workflows/container.yml"><img alt="Container build status" src="https://github.com/adin786/ia-webui/actions/workflows/container.yml/badge.svg"></a>
  <a href="https://github.com/adin786/ia-webui/pkgs/container/ia-webui"><img alt="Docker image on GHCR" src="https://img.shields.io/badge/Docker-GHCR-2496ED?logo=docker&amp;logoColor=white"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/adin786/ia-webui"></a>
  <a href="#ai-disclosure"><img alt="100% vibe-coded" src="https://img.shields.io/badge/AI_disclosure-100%25_vibe--coded-8b5cf6"></a>
</p>

**ia-webui is a tiny, self-hosted web UI for downloading individual Internet Archive files directly to your server.** Paste an Archive file link, optionally pick a destination, and close the tab if you like. Your server handles the download, not your phone.

I run a media server and wanted to send files from Internet Archive straight to my library without downloading them to my phone and copying them around afterward. The [official `ia` CLI](https://archive.org/developers/internetarchive/cli.html) already does the hard part. This is an unofficial, mobile-first UI on top of it.

<p align="center">
  <img src="docs/screenshots/queue-mobile.png" alt="ia-webui on a narrow screen with a URL box, download queue, speed and progress, and completed history" width="385">
  <br><sub>Mobile view with demo downloads.</sub>
</p>

## Contents

- [What it does](#what-it-does)
- [Install with Docker](#install-with-docker)
- [Optional configuration](#optional-configuration)
- [AI disclosure](#ai-disclosure)
- [Contributing](#contributing)

## What it does

- Queues one file at a time, with **live speed**, file sizes, progress, pause, resume, cancel, and retry.
- Keeps a history you can clear without deleting the downloaded files.
- Writes to a single folder out of the box. Add named destinations, file-type rules, or single-file ZIP extraction if you want them.
- Change the folder for a queued or paused download, or move a finished file without overwriting an existing one.
- Supports an optional Internet Archive session for files your account can download.

The goal is **very low resource use and a simple install**: one small container, one download worker, no database server, and no frontend framework. It accepts direct `https://archive.org/download/...` file links, including individual files linked from inside ZIPs, not whole collections. It doesn't bypass Archive permissions.

Regular downloads use `ia`. For a ZIP member the app streams just that member from Archive.org using the same session. Some member endpoints don't support resuming; those downloads restart from the beginning after a pause.

<details>
<summary>Desktop view</summary>

![ia-webui desktop queue and history with demo data](docs/screenshots/queue-desktop.png)

</details>

## Install with Docker

Docker Compose is the recommended install method. The image is `ghcr.io/adin786/ia-webui:latest` for `amd64` and `arm64`. Use a [release tag](https://github.com/adin786/ia-webui/releases) if you want to pin a version.

Save the example [`compose.yaml`](compose.yaml) in a new directory. Then create the folders and set a web password:

```sh
install -d -m 0700 credentials state downloads
docker run --rm -it --user "$(id -u):$(id -g)" \
  -v "$PWD/credentials:/credentials" \
  ghcr.io/adin786/ia-webui:latest \
  python /app/setup.py web --username admin
```

Set Compose's `user` to the UID/GID that owns those folders if it isn't `1000:1000`. Point your HTTPS reverse proxy at `127.0.0.1:8080`, then start the app with your actual HTTPS origin:

```sh
PUBLIC_ORIGIN=https://ia.example.org docker compose up -d
```

Open that URL and sign in as `admin`. Public downloads work without an Internet Archive account. The example binds to loopback; keep the backend private and access it through HTTPS.

## Optional configuration

<details>
<summary><strong>Use an Internet Archive account for login-only files</strong></summary>

Repeat the `docker run` command from setup with `python /app/setup.py archive` instead. It prompts for your Archive login and saves session cookies, not your password. Uncomment `IA_CONFIG_FILE` and the matching `ia_session` secret in `compose.yaml`, then recreate the app container. Repeat setup if the session expires.

`WEB_AUTH_FILE` and `IA_CONFIG_FILE` are paths inside the container. The example uses read-only Docker Compose secrets. Private `0400` or `0600` file mounts readable by the runtime user work too.

</details>

<details>
<summary><strong>Choose where downloads go</strong></summary>

By default, files go to `/downloads`, the picker is hidden, and any file extension is accepted. To add destinations, copy [`ia-webui.example.toml`](ia-webui.example.toml) to `ia-webui.toml` and uncomment the `APP_CONFIG_FILE` and matching volume in `compose.yaml`.

```toml
default_destination = "library"
show_destinations = true

[destinations.library]
label = "Media library"
directory = "media"

[destinations.documents]
label = "Documents"
directory = "documents"
extensions = [".pdf", ".epub"]
```

Directories are relative to `/downloads`. Keep them on the same mount as staging so publishing doesn't expose partial files or overwrite existing ones. Set `show_destinations = false` to always use the default. `extensions` and `unpack_single_zip` are optional per destination.

Set `allow_extension_override = true` to expose **Keep file as-is**. It skips the selected destination's extension check and ZIP extraction for that job. Unsafe paths and duplicate output filenames are still blocked. To change a running job's destination, pause it first. A completed job's **Move…** button moves the existing file; it doesn't download or unpack it again.

Upgrading from JSON settings? Use the TOML example to recreate your destinations and point `APP_CONFIG_FILE` at the new file. Your download history lives separately and needs no conversion.

</details>

<details>
<summary><strong>Use your reverse proxy's login instead</strong></summary>

Set `WEB_AUTH_MODE: proxy` and remove `WEB_AUTH_FILE` and its `web_auth` secret. The app then skips its own sign-in page. Only use this mode if your proxy authenticates **every route** and users cannot reach the backend directly. Archive account authentication is separate.

</details>

## AI disclosure

**This app is 100% vibe-coded.** I used AI to write it around a workflow I needed on my own media server. It turned out to be a useful little self-hosted tool, so I'm sharing it in case it saves someone else the same hassle. That's how it was made, not a claim that it's been independently security-audited.

## Contributing

**Contributions are welcome.** Bug reports, ideas, and small pull requests that make the app simpler or better on phones are all appreciated. See [`AGENTS.md`](AGENTS.md) for the project guardrails and test commands. Licensed under [MIT](LICENSE).
