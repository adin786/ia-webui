# Footprint and interface comparison

One Linux/amd64 Docker host, empty queue, no published ports or external
network, and a 15-second warm-up. Reported values are the local Docker image
size and one `docker stats --no-stream` sample, rounded. This is a deployment
footprint comparison, not a throughput test or a claim about peak RAM.

| App / tested images | Image size | Container RAM | Sample CPU |
| --- | ---: | ---: | ---: |
| ia-webui (Alpine, Python, `ia`) | 18.7 MB | 28.8 MiB | 0.01% |
| `p3terx/aria2-pro` + `p3terx/ariang` | 13.8 MB combined | 8.6 MiB combined | 0.00% |
| `liwei2633/gopeed:latest` | 60.4 MB | 68.6 MiB | 0.05% |
| `jlesage/jdownloader-2:v26.11.2` | 205 MB | 226 MiB | 38.76% (startup snapshot; not steady state) |

aria2 + AriaNg is smaller in this sample and supports more protocols, but
requires a downloader daemon and a separate RPC web client; Archive session
management is up to the operator. Gopeed uses Go and Flutter and offers a
responsive general download manager. The JDownloader image brings a Java
desktop UI to the browser, with broader host integrations.

ia-webui is narrower: Archive file URLs, an optional Archive session, and
server-defined destination folders. Its phone-first UI uses a single column,
44 px minimum action heights, stacking controls, native progress bars, and the
system light/dark theme. An ordinary queue page transfers about 13 KB of
uncompressed HTML, CSS, and JavaScript, with no external fonts or framework.
Polling backs off with an idle queue and skips requests when the tab is hidden.
