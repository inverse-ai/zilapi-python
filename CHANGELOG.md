# Changelog

## Unreleased

- `jobs.wait()` (and every `wait=True` call) polls every 2 seconds for the first five minutes, then every minute
  (was every 15 seconds): most jobs finish in 2 to 7 seconds, so a wait used to return up to 15 seconds late.

## 0.6.0

- `audio.enhance()` (Speech Enhancement, `POST /v1/audio/enhance`) and `audio.separate()` (Vocal Separation,
  `POST /v1/audio/separate`, outputs `vocals` and `instrumental`), sync and async: pass a ready `file` or an
  https `input_url`.
- `audio.denoise()` accepts `input_url` as well as `file` (exactly one). Calls that pass `file=` are unchanged.
- Every audio method takes optional `webhook_url` and `end_user`, like `images.remove_background()`.
- Every audio method raises `ValueError` before any request unless exactly one of `file` / `input_url` is given.

## 0.5.1

- `audio.denoise()`, `audio.remove_fillers()` and `images.remove_background()` no longer pin a model: by
  default the request omits `model` and the API uses the task's default model (Noise Removal is now
  `zilapi/nr-4.0`). Pass `model=` to choose one explicitly. 0.5.0 sent `zilapi/nr-4.1`, `zilapi/filler-1.0`
  and `zilapi/bgr-1.0`; those models stay available, so 0.5.0 keeps working.

## 0.5.0

First release on PyPI.

- The client reads the API key from `ZILAPI_KEY`, the name the ZilAPI docs use. `ZILAPI_API_KEY`, the older
  name, still works when `ZILAPI_KEY` is unset; when both are set, `ZILAPI_KEY` wins. The missing-key error
  names both.
- `jobs.download()` (sync and async): when the first job read has no output (a `payment_required` job, or one
  that finished just after the read), the job is read again after the output link succeeds, so the bytes are
  checked against the stored size of the output the link names.
- `FileStatus` includes `fetching` (a URL being imported, pending for `files.wait_until_ready()`), and
  `File.size_bytes` is `int | None` (unknown while fetching).
- A base URL ending in `/v1` is trimmed to the host.

- `JobReceipt` gains `billable_ms` (the billed duration in milliseconds) and `unit_price_micros_per_minute`.
  The API bills audio and video by the millisecond with a 1-second minimum since 2026-11-12: the charge is
  ceil(billable_ms x unit_price_micros_per_minute / 60000). `billable_seconds` stays an integer
  (`billable_ms` rounded up). Both new fields are None on receipts from an older API.

## 0.4.0

- New `images.remove_background()` for `POST /v1/image/remove-background` (model `zilapi/bgr-1.0`,
  task `image.remove_background`), sync and async. Inputs: a local image (path, bytes or seekable
  stream, sent as one multipart request), a ready `file`, or an `input_url`; optional `model`,
  `webhook_url`, `end_user` and `idempotency_key`. Local images above 20 MiB are streamed with
  `files.create()` (idempotency key `<key>:file`) and passed by file ID instead, keeping memory bounded. Waits by default (`wait=True`, `timeout=600`,
  polling every second for a minute, then every five seconds); `wait=False` returns at once.
- New `BackgroundRemoval` / `AsyncBackgroundRemoval` result: `job`, `id`, `status`, `succeeded`,
  `error`, `image` and `mask` (`JobOutputFile`), `expires_at`, and `wait()`, `refresh()`, `save()`,
  `save_mask()`, `read()`, `read_mask()` (size-checked downloads, like `jobs.download()`).
- New `JobFailedError` (`code`, `message`, `job`), raised when saving or reading the output of a job that
  did not succeed (`payment_required` jobs go to the output endpoint, which pays first or answers 402).
- `JobOutput.file(name)` returns one named output. `JobReceipt` gains `unit` (`audio_second` | `image`),
  `billable_units` and `unit_price_display`; `unit_price_micros` is typed `int | None`, since the API
  returns null for audio prices that are not a whole number of micros per second.
- `JobStatus` lists `waiting_for_file` and `payment_required`; `Job.payment` (`JobPayment`: `amount_due_micros`,
  `display`, `expires_at`), `Job.end_user`, `Job.served_by`, `JobOutput.deleted` and `OutputLink.name` are typed.
- `.png`, `.jpg`, `.jpeg` and `.webp` are recognised for uploads.
- The package metadata lists the project URLs, keywords and classifiers for PyPI.

## 0.3.0

- New `audio.remove_fillers()` for `POST /v1/audio/remove-fillers` (model `zilapi/filler-1.0`): a ready
  `file` or an `input_url`, and `timestamps_only=True` to return only the report.
- Typed results: `Job.result` (`JobResult`) with `fillers` (`FillerReport`: `count`, `removed_seconds`,
  `input_duration_seconds`, `output_duration_seconds`, `segments` of `FillerSegment` with `start_s`,
  `end_s`, `duration_s`, `label`, `confidence`), and the shortcut `Job.fillers`. `Job.options` returns the
  options accepted at creation.
- `jobs.download(job, path, name="fillers")` saves the JSON report (size-checked like any output).

## 0.2.0

- `jobs.download()` now checks that the downloaded output is complete: the bytes received must match the
  response's `Content-Length` and the job's stored output size (`output.files[].size_bytes`, or
  `output.size_bytes`). Nothing is written to the destination until a complete file has arrived, and a
  Ctrl-C or task cancellation removes the temporary file.
- Retry rules for downloads:
  - A body cut short of its `Content-Length`, or a connection drop, is retried with backoff up to the
    client's `max_retries` (three attempts by default).
  - A body that matches its `Content-Length` but not the stored size is retried once, with a fresh link.
  - A storage 400/401/403 (usually an expired signature) is retried once with a fresh link, only on the
    first failure or when the link is about to expire; then it is raised.
  - A link about to expire (within 60 seconds) is refreshed before any retry. A refresh is a single
    request with no retries of its own.
- New `IncompleteDownloadError` (a subclass of `APIConnectionError`) with `received_bytes` and
  `expected_bytes`. It is raised when every allowed attempt came back short, including a connection drop
  on the last attempt after some bytes had arrived.
- `jobs.output()` and `jobs.download()` accept `name=` to pick one output (for example `vocals` or
  `instrumental`). `JobOutput` gains `files` (`JobOutputFile` with `name`, `size_bytes`, `format`) and
  `expected_size(name)`; `JobOutput.size_bytes` is typed `int | None`, since the API returns null for
  multi-output jobs.
- Downloading by job ID now reads the job first (one extra GET) to learn the expected size. Passing a
  `Job` that already has its output skips that request.

## 0.1.0

- Add typed synchronous and asynchronous clients for accounts, models, credits, files, and audio jobs.
- Support streaming uploads, concurrent multipart uploads, validation polling, and atomic output downloads.
- Add idempotent request retries, structured API errors, and lazy job pagination.
- Include mocked tests, opt-in live tests, Python 3.9-3.13 CI, and a manual release workflow.
