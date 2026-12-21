# ZilAPI Python SDK

Website: [zilapi.com](https://zilapi.com/) · Docs: [zilapi.com/docs](https://zilapi.com/docs/) · Quickstart: [zilapi.com/docs/quickstart](https://zilapi.com/docs/quickstart/) · API reference: [zilapi.com/docs/api](https://zilapi.com/docs/api/)

`zilapi` 0.6.0 supports Python 3.9-3.13 with synchronous and asynchronous clients.
Its only runtime dependency is `httpx`. Responses are frozen, typed dataclasses;
unknown fields are preserved in `.raw`. Timestamps are timezone-aware `datetime` objects.
`JobStatus` and `FileStatus` document known states; status fields accept new server values.

```sh
pip install zilapi
export ZILAPI_KEY="<your API key>"
```

Create a key at https://zilapi.com/dashboard/keys. API reference: https://zilapi.com/docs/.
The client reads `ZILAPI_KEY`; `ZILAPI_API_KEY`, the older name, still works when `ZILAPI_KEY` is unset.

## Quickstart: remove a background

```python
from zilapi import ZilAPI

with ZilAPI() as client:
    client.images.remove_background("photo.jpg").save("photo-cutout.png")
```

That uploads the image, waits for the job (images take seconds) and saves the cut-out PNG with a
transparent background. See [Background removal](#background-removal) for the mask, URLs and async use.

The API host is `https://api.zilapi.com` for both kinds of key. Test keys (`zil_test_…`) are
free, accept uploads up to 25 MB, and produce canned output (an MP3, or a cut-out and mask)
almost immediately. Live keys (`zil_live_…`) run real processing and incur charges.

## Synchronous flow

```python
from zilapi import ZilAPI

with ZilAPI() as client:
    me = client.me()
    models = client.models.list()
    model = client.models.get("zilapi/nr-4.0")
    credits = client.credits.retrieve()

    file = client.files.create("recording.wav")  # Upload and wait for validation.
    job = client.audio.denoise(file=file)  # Uses the API's default Noise Removal model.
    job = client.jobs.wait(job)
    if job.succeeded:
        path = client.jobs.download(job, "clean.mp3")
    else:
        print(job.status, job.error)
    client.files.delete(file.id)
```

## Asynchronous flow

```python
import asyncio
from zilapi import AsyncZilAPI


async def main() -> None:
    async with AsyncZilAPI() as client:
        file = await client.files.create("recording.wav")
        job = await client.audio.denoise(file=file)
        job = await client.jobs.wait(job, timeout=3600)
        if job.succeeded:
            await client.jobs.download(job, "clean-async.mp3")
        else:
            print(job.status, job.error)
        await client.files.delete(file.id)


asyncio.run(main())
```

File creation also accepts bytes and seekable binary streams. Supply `filename`
for bytes or unnamed streams, and `content_type` when the extension is unknown.
Streams upload from their current position to the end, and caller-owned streams
remain open and retain their position. Paths stream in bounded
chunks; multipart uploads use at most `upload_concurrency=4` concurrent requests.
The async client performs bounded local file reads/writes synchronously; network
operations and retry/poll delays are asynchronous.

Use `wait=False` to return the validating file immediately, then
`client.files.wait_until_ready(file.id, timeout=600)` to wait separately.
`client.files.retrieve(file.id)` fetches current status. Upload failures trigger a
best-effort deletion of the partial file. When you pass your own
`idempotency_key` and re-run `files.create()` after an interrupted call (for example a
timeout or a crash after the upload finished), an upload that already reached the server
is not sent again: the SDK resumes waiting for validation. If the upload window has
expired, or the file was deleted (the SDK deletes the file when a storage upload fails
with `UploadError`), it raises `UploadError`; create the file again with a new key. File validation polls start at 0.5 seconds,
grow by 1.5, and cap at 5 seconds.

`jobs.wait()` fetches immediately, then polls every 15 seconds for the first five
minutes and every 60 seconds thereafter. Its default deadline is 24 hours;
`timeout=None` waits indefinitely. Failed and canceled jobs are returned, not raised.
A wait deadline bounds polling delays; an in-flight HTTP request still uses the
client's HTTP timeout. `jobs.cancel(job.id)` cancels queued jobs.

`jobs.output(job.id)` returns a short-lived signed link; its `expires_at` says when it stops
working. Downloads
stream to a temporary file in the destination directory, then replace the target
atomically. The parent directory must exist. Pass a directory to use the output's
sanitized filename; use `overwrite=True` to replace an existing file. Pass `name=` (for
example `"instrumental"`) to pick one of several outputs.

Each download is checked for completeness: the bytes received must match the job's stored
output size and the response's `Content-Length`. A short body or a dropped connection is
retried with backoff, using a fresh signed link if the old one has expired, and nothing is
left at the destination. A body that matches its `Content-Length` but not the stored size, and
a storage 400/401/403, are retried only once. When every attempt comes back short, `IncompleteDownloadError`
(a subclass of `APIConnectionError`) reports `received_bytes` and `expected_bytes`.
Downloading by job ID reads the job first to learn the expected size. If that read has no output yet
(a `payment_required` job, or one that finished just after the read), the job is read again once the
signed link exists, so every download is checked against the stored size.

## Filler removal

`audio.remove_fillers()` (`POST /v1/audio/remove-fillers`, model `zilapi/filler-1.0`) finds filled
pauses (um, uh, er) in speech and cuts them out. It costs $0.020 per audio minute of input, billed by
the millisecond with a 1-second minimum; inputs can be up to 30 minutes. Pass a ready `file` or an https
`input_url`. Works best on single-speaker speech; with overlapping speakers short words can
occasionally be cut.

```python
from zilapi import ZilAPI

with ZilAPI() as client:
    job = client.audio.remove_fillers(input_url="https://example.com/episode-142.wav")
    job = client.jobs.wait(job)
    if job.succeeded and job.fillers is not None:
        report = job.fillers  # Also job.result.fillers.
        print(report.count, "fillers,", report.removed_seconds, "s removed")
        for segment in report.segments or []:
            print(f"{segment.start_s:.2f}-{segment.end_s:.2f} s ({segment.confidence})")
        client.jobs.download(job, "episode-no-fillers.mp3", name="audio")
        client.jobs.download(job, "episode-fillers.json", name="fillers")  # The same report as JSON.
```

`timestamps_only=True` skips the edited audio: the job has only the `fillers` output, and
`output_duration_seconds` is `None`. The price is the same. In `jobs.list()` the report is a summary
(`segments` is `None`); `jobs.retrieve()` returns every segment.

## Noise removal, speech enhancement and vocal separation

Each takes a ready `file` (a `File` or its ID) or an https `input_url` the API downloads; pass exactly one.
Audio is billed by the millisecond with a 1-second minimum. `model=None` uses the API's default model.
Every audio method (including `remove_fillers()`) also takes optional `webhook_url` (where the signed
`job.succeeded` / `job.failed` webhook goes) and `end_user` (your ID for the person or tenant the job is for).

- `audio.denoise()` (`POST /v1/audio/denoise`, Noise Removal, $0.033 per audio minute) removes background
  noise and keeps the voice. Output: `audio`.
- `audio.enhance()` (`POST /v1/audio/enhance`, Speech Enhancement, $0.043 per audio minute) turns noisy,
  echoey, muffled or phone-quality speech into clear speech. Output: `audio`.
- `audio.separate()` (`POST /v1/audio/separate`, Vocal Separation, $0.033 per audio minute) splits a
  recording into two outputs: `vocals` (the voice) and `instrumental` (everything else).

```python
from zilapi import ZilAPI

with ZilAPI() as client:
    job = client.jobs.wait(client.audio.separate(input_url="https://example.com/interview.wav"))
    if job.succeeded:
        client.jobs.download(job, "interview-voice.mp3", name="vocals")
        client.jobs.download(job, "interview-background.mp3", name="instrumental")
```

This example assumes the usual prepaid account. `jobs.wait()` returns once a job has succeeded, failed or
been canceled; it does not stop on `payment_required`. On a bill-after account, poll with `jobs.retrieve()`
instead and download the outputs when the job is `succeeded` or `payment_required` (the output request pays
a `payment_required` job from your credit first, or answers `402`).

## Background removal

`images.remove_background()` (`POST /v1/image/remove-background`, model `zilapi/bgr-1.0`, $0.01 per
image) cuts the subject out of a PNG, JPEG or WebP photo. Pass exactly one input:

- a local image as the first argument: a path, `bytes` or a seekable binary stream (give `filename`
  for bytes and unnamed streams). Up to 20 MiB it is sent in one multipart request, read into memory
  once so a retry resends the same bytes; a larger image is streamed with `files.create()` and passed
  by file ID, so memory stays bounded;
- `file=`: an uploaded file's ID or `File` (from `files.create()`);
- `input_url=`: an https URL the API downloads.

The API is asynchronous: it creates a job, which you poll or receive by webhook. By default
`remove_background()` waits for it, polling every second for the first minute and every five seconds
after that, up to `timeout=600` seconds (`WaitTimeoutError` carries the last job). It returns a
`BackgroundRemoval` (`AsyncBackgroundRemoval` on the async client) with two outputs:

- `image`: the cut-out, a PNG with an alpha channel (RGBA, straight alpha), the same size as the
  input after its EXIF orientation is applied;
- `mask`: the alpha matte, an 8-bit greyscale PNG of the same size.

```python
from zilapi import ZilAPI

with ZilAPI() as client:
    result = client.images.remove_background("photo.jpg", end_user="user-42")
    if result.succeeded:
        result.save("photo-cutout.png")  # The cut-out (a directory uses photo-cutout.png).
        result.save_mask("photo-mask.png")  # The alpha matte.
        png_bytes = result.read()  # Or keep it in memory; read_mask() for the mask.
        print(result.job.receipt.unit_price_display)  # "$0.01 / image"
    else:
        print(result.error.code if result.error else result.status)  # For example invalid_image.

    # From a URL, without waiting: take a webhook or wait later.
    pending = client.images.remove_background(
        input_url="https://example.com/shoe.webp",
        webhook_url="https://example.com/hooks/zilapi",
        wait=False,
    )
    done = pending.wait(timeout=120)
```

Webhook deliveries are signed. Verify each one before trusting it (signing secret, HMAC-SHA256 over
the raw body, constant-time comparison, timestamp window) as described in
https://zilapi.com/docs/webhooks/#verify.

The async client is the same with `await`:
`result = await client.images.remove_background("photo.jpg")`, then `await result.save(...)`.

Failed and canceled jobs are returned, not raised (check `succeeded` and `error`); `save()`, `read()`
and their mask versions raise `JobFailedError` (with `code`, `message` and `job`) when the job did not
succeed. A `payment_required` job (bill after) can be saved too: the output endpoint pays it from
your credit first, or answers `402 payment_required` (`result.job.payment` says what is due). A job
that already finished is returned by `wait()` without polling. The server validates images (format, file size, pixel limits); the SDK does not duplicate
those limits. A rejected image usually comes back as a failed job (`invalid_image`,
`image_too_large`), but some rejections are request errors raised at creation, as `APIStatusError`
subclasses: for example `FileTooLargeError` (413) for an oversized upload, or
`UnprocessableEntityError` (422 `invalid_image`) for an audio `file=`. The API's `options` field is
not exposed: background removal takes no options. Outputs are kept for 7
days; `jobs.download(job, path, name="mask")` works on any image job too.

### Coming from remove.bg

remove.bg answers a request with the image itself; ZilAPI runs a job, and the SDK's wait hides that.
A drop-in helper for scripts that called remove.bg:

```python
from zilapi import ZilAPI

client = ZilAPI()  # Reads ZILAPI_KEY; reuse one client for many images.


def remove_background(src: str, dst: str) -> None:
    """Like remove.bg's image_file -> PNG: raises JobFailedError if the image was rejected."""
    client.images.remove_background(src).save(dst, overwrite=True)


remove_background("photo.jpg", "photo-no-bg.png")
```

| remove.bg (`POST /v1.0/removebg`) | ZilAPI |
|---|---|
| `image_file` | first argument (path, bytes or stream) |
| `image_url` | `input_url=` |
| `X-Api-Key` header | `ZILAPI_KEY` / `ZilAPI(api_key=...)` |
| response body (PNG) | `result.save(path)` / `result.read()` |
| `type=`, `size=`, `bg_color=`, `format=` | not supported: the output is always a full-size PNG cut-out plus its mask |

## Errors and retries

```python
from zilapi import APIStatusError, FileRejectedError, RateLimitError, WaitTimeoutError, ZilAPI

with ZilAPI() as client:
    try:
        file = client.files.create("recording.wav")
    except FileRejectedError as exc:
        print(exc.code, exc.message)
    except WaitTimeoutError as exc:
        print(exc.last.id, exc.last.status)  # Resume polling later.
    except RateLimitError as exc:
        print(exc.code, exc.retry_after)
    except APIStatusError as exc:
        print(exc.status, exc.code, exc.detail, exc.request_id)
```

All SDK error classes derive from `ZilAPIError`. HTTP errors expose `.headers` and
`.body`, including rate-limit headers. Transport failures raise `APIConnectionError`
or `APITimeoutError`. Failed storage PUTs raise `UploadError` with `.part_number`
and `.status_code`. A success status whose body is not a JSON object (for example an
HTML page from a proxy), an unexpected empty body, or a body missing required fields
raises `APIResponseValidationError`, a subclass of `APIStatusError`.

Storage uploads and downloads use their own connection pool (signed URLs never carry
your API key) and, like API calls, honour `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`,
`SSL_CERT_FILE` and `SSL_CERT_DIR`. A custom `http_client` applies to API calls only.

The API request layer retries GETs and POSTs carrying an idempotency key, with two
retries by default. It retries transport failures, 429, and all 5xx responses.
DELETE and POST without a key are never retried. Backoff starts at 0.5 seconds,
doubles up to 8 seconds, and uses jitter between half and all of that delay.
`Retry-After` seconds or HTTP dates override backoff; values over 60 seconds fail
immediately. Storage PUTs allow three retries. Downloads use the client's retry limit.

Creating POSTs generate an idempotency key once and reuse it on retries (a local image is read
once, so a retry resends the same bytes). Supply `idempotency_key` to `files.create()`,
any audio method (`denoise()`, `enhance()`, `separate()`, `remove_fillers()`) or
`images.remove_background()` when coordinating your
own retries; use the same key only with the same body. The server retains replay
records for 24 hours. File completion uses `<key>:complete`, so file-create keys
are limited to 246 characters to keep both keys within the API's 255-character limit.
Job keys may use all 255 characters.

## Configuration

```python
import httpx
from zilapi import ZilAPI

with ZilAPI(
    # api_key defaults to ZILAPI_KEY (then the older ZILAPI_API_KEY); base_url to ZILAPI_BASE_URL,
    # then https://api.zilapi.com.
    base_url="https://api.zilapi.com",
    timeout=httpx.Timeout(60.0, connect=10.0),
    max_retries=2,
    default_headers={"X-Application": "audio-worker"},
) as client:
    credits = client.with_options(max_retries=0, timeout=5.0).credits.retrieve()
```

Explicit configuration overrides environment variables. A float timeout uses that
value for HTTPX timeouts and `min(10, timeout)` for connecting. `with_options()`
returns a shallow view sharing connections; keep its original client open. Closing
a view does not close the original. If you supply `http_client`, you retain ownership
and must close it yourself. The SDK owns and closes its separate storage client.

Storage requests never receive API authorization or custom API headers. SDK DEBUG
logs on the `zilapi` logger include request status, request ID, attempt, and retry
delay; storage URLs are reduced to scheme and host. The SDK also adds a filter to
the `httpx` logger that redacts signed query strings, and storage error bodies are
never kept in exceptions. Lower-level wire tracing (e.g. `httpcore` at TRACE) is not
filtered, so avoid it when handling credentials or signed URLs.

## Pagination

```python
with ZilAPI() as client:
    for job in client.jobs.list(limit=100, status="succeeded"):
        print(job.id)
    page = client.jobs.list_page(limit=20)
    if page.next_cursor is not None:
        next_page = client.jobs.list_page(limit=20, cursor=page.next_cursor)
```

`limit` is page size (1-100), not a total result limit. Iteration loads pages lazily.
The async equivalent is `async for job in client.jobs.list(...)` inside an
`async with AsyncZilAPI()` block; `list_page()` is awaited. Both support a `model` filter.

## Development

```sh
pip install -e ".[dev]"
pytest -q
ruff check .
ruff format --check .
mypy --strict src tests
```

Default tests use mocked HTTP; they never require credentials or make network calls.
Development versions are pinned to the supplied tooling, with Python 3.9 compatible
pytest/pytest-asyncio fallbacks and mypy installed only on Python 3.10+.

Live tests generate a two-second WAV, upload it, denoise it, and download the MP3:

```sh
export ZILAPI_KEY="<your test key>"
pytest -m live
```

They also remove the background of a generated 16x16 PNG. They skip without a key, and refuse
non-test keys unless `ZILAPI_ALLOW_LIVE=1`. The host defaults to `https://api.zilapi.com`
(`ZILAPI_BASE_URL` overrides it). CI runs mocked tests on Python 3.9-3.13; lint and typing
run on 3.12.

License: MIT. See [LICENSE](LICENSE).
