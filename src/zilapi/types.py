"""Immutable response records; unknown fields remain available in ``raw``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Generic, Literal, TypeVar

JobStatus = Literal[
    "waiting_for_file", "queued", "processing", "succeeded", "failed", "canceled", "payment_required"
]
FileStatus = Literal["fetching", "uploading", "validating", "ready", "rejected", "deleted"]
"""``fetching`` (a URL being imported), ``uploading`` and ``validating`` are pending; ``ready`` is usable."""
T = TypeVar("T")


def _date(value: str) -> datetime:
    parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _optional_date(value: str | None) -> datetime | None:
    return _date(value) if value is not None else None


@dataclass(frozen=True)
class Me:
    account_id: str
    key_id: str
    mode: str
    scopes: list[str]
    balance: dict[str, Any] | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Me:
        """Parse an account response."""
        return cls(
            data["account_id"],
            data["key_id"],
            data["mode"],
            list(data["scopes"]),
            data.get("balance"),
            dict(data),
        )


@dataclass(frozen=True)
class ModelPricing:
    unit: str
    unit_price_micros: int
    min_units: int
    pricing_version: int
    display: str
    currency: str
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ModelPricing:
        """Parse model pricing."""
        return cls(
            data["unit"],
            data["unit_price_micros"],
            data["min_units"],
            data["pricing_version"],
            data["display"],
            data.get("currency", "usd"),
            dict(data),
        )


@dataclass(frozen=True)
class ModelLimits:
    max_bytes: int | None
    max_seconds: int | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ModelLimits:
        """Parse model limits."""
        return cls(data.get("max_bytes"), data.get("max_seconds"), dict(data))


@dataclass(frozen=True)
class ModelOutput:
    format: str
    bitrate_kbps: int | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ModelOutput:
        """Parse model output settings."""
        return cls(data["format"], data.get("bitrate_kbps"), dict(data))


@dataclass(frozen=True)
class Model:
    id: str
    object: str
    task: str
    name: str
    description: str
    status: str
    pricing: ModelPricing
    limits: ModelLimits
    output: ModelOutput
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Model:
        """Parse a model response."""
        return cls(
            data["id"],
            data.get("object", "model"),
            data["task"],
            data["name"],
            data["description"],
            data["status"],
            ModelPricing.from_dict(data["pricing"]),
            ModelLimits.from_dict(data["limits"]),
            ModelOutput.from_dict(data["output"]),
            dict(data),
        )


@dataclass(frozen=True)
class Credits:
    balance_micros: int
    reserved_micros: int
    available_micros: int
    currency: str
    display: str
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Credits:
        """Parse credit balances."""
        return cls(
            data["balance_micros"],
            data["reserved_micros"],
            data["available_micros"],
            data["currency"],
            data["display"],
            dict(data),
        )


@dataclass(frozen=True)
class FileError:
    code: str
    message: str
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FileError:
        """Parse a file validation error."""
        return cls(data["code"], data["message"], dict(data))


@dataclass(frozen=True)
class File:
    id: str
    object: str
    filename: str
    content_type: str
    size_bytes: int | None  # None while a URL is being fetched and its size is not yet known.
    status: str
    duration_seconds: float | None
    error: FileError | None
    mode: str
    created_at: datetime
    ready_at: datetime | None
    expires_at: datetime | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> File:
        """Parse a file response, including timestamps."""
        return cls(
            data["id"],
            data.get("object", "file"),
            data["filename"],
            data["content_type"],
            data["size_bytes"],
            data["status"],
            data.get("duration_seconds"),
            FileError.from_dict(data["error"]) if data.get("error") else None,
            data["mode"],
            _date(data["created_at"]),
            _optional_date(data.get("ready_at")),
            _optional_date(data.get("expires_at")),
            dict(data),
        )

    @property
    def is_ready(self) -> bool:
        """Whether validation has completed successfully."""
        return self.status == "ready"


@dataclass(frozen=True)
class JobInput:
    file: str
    duration_seconds: float | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobInput:
        """Parse job input details."""
        return cls(data["file"], data.get("duration_seconds"), dict(data))


@dataclass(frozen=True)
class JobOutputFile:
    name: str
    size_bytes: int | None
    format: str | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobOutputFile:
        """Parse one named output file (``audio``, ``vocals``, ``instrumental``, ``image``, ``mask``)."""
        return cls(data["name"], data.get("size_bytes"), data.get("format"), dict(data))


@dataclass(frozen=True)
class JobOutput:
    format: str
    bitrate_kbps: int | None
    size_bytes: int | None
    expires_at: datetime | None
    raw: dict[str, Any] = field(repr=False, compare=False)
    files: list[JobOutputFile] = field(default_factory=list)
    deleted: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobOutput:
        """Parse job output details; ``size_bytes`` is null for multi-file outputs (see ``files``)."""
        return cls(
            data["format"],
            data.get("bitrate_kbps"),
            data.get("size_bytes"),
            _optional_date(data.get("expires_at")),
            dict(data),
            [JobOutputFile.from_dict(item) for item in data.get("files") or []],
            bool(data.get("deleted", False)),
        )

    def file(self, name: str) -> JobOutputFile | None:
        """The output named ``name`` (for example ``image`` or ``mask``), or None when the job has none."""
        return next((f for f in self.files if f.name == name), None)

    def expected_size(self, name: str | None = None) -> int | None:
        """The stored size in bytes of output ``name`` (default: the first), or None when unknown."""
        if self.files:
            chosen = self.files[0] if name is None else next((f for f in self.files if f.name == name), None)
            size = chosen.size_bytes if chosen is not None else None
        else:
            size = self.size_bytes  # Older responses: a single output.
        return size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else None


@dataclass(frozen=True)
class JobCost:
    estimated_micros: int
    charged_micros: int | None
    display: str
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobCost:
        """Parse job cost."""
        return cls(data["estimated_micros"], data.get("charged_micros"), data["display"], dict(data))


@dataclass(frozen=True)
class JobReceipt:
    billable_seconds: int
    minimum_applied: bool
    unit_price_micros: int | None
    pricing_version: int
    charged_micros: int | None
    ledger_txn_id: str | None
    raw: dict[str, Any] = field(repr=False, compare=False)
    unit: str = "audio_second"
    billable_units: int | None = None
    unit_price_display: str | None = None
    billable_ms: int | None = None
    unit_price_micros_per_minute: int | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobReceipt:
        """Parse a billing receipt.

        ``unit`` is ``"audio_second"``, ``"video_second"`` or ``"image"`` (background removal:
        ``billable_units`` is 1, ``billable_seconds`` and ``billable_ms`` 0 and ``unit_price_micros`` the
        price of one image). Audio and video are billed by the millisecond (since 2026-11-12):
        ``billable_ms`` is the billed duration (the measured duration, 1-second minimum) and the charge is
        ceil(billable_ms x unit_price_micros_per_minute / 60000). ``billable_seconds`` is ``billable_ms``
        rounded up to whole seconds, kept for compatibility. ``billable_ms`` is None on receipts from an
        API older than that. For audio, ``unit_price_micros`` is deprecated by the API and null when the
        per-minute price is not a whole number of micros per second.
        """
        return cls(
            data["billable_seconds"],
            data["minimum_applied"],
            data.get("unit_price_micros"),
            data["pricing_version"],
            data.get("charged_micros"),
            data.get("ledger_txn_id"),
            dict(data),
            data.get("unit") or "audio_second",
            data.get("billable_units"),
            data.get("unit_price_display"),
            data.get("billable_ms"),
            data.get("unit_price_micros_per_minute"),
        )


@dataclass(frozen=True)
class JobPayment:
    amount_due_micros: int
    display: str
    expires_at: datetime | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobPayment:
        """Parse what a ``payment_required`` job owes; a top-up pays it, or it expires at ``expires_at``."""
        return cls(
            data["amount_due_micros"], data["display"], _optional_date(data.get("expires_at")), dict(data)
        )


@dataclass(frozen=True)
class JobError:
    code: str
    message: str
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobError:
        """Parse a job failure."""
        return cls(data["code"], data["message"], dict(data))


@dataclass(frozen=True)
class FillerSegment:
    start_s: float
    end_s: float
    duration_s: float
    label: str
    confidence: float | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FillerSegment:
        """Parse one removed segment (seconds on the input's timeline; ``label`` is ``filled_pause``)."""
        return cls(
            data["start_s"],
            data["end_s"],
            data["duration_s"],
            data.get("label", "filled_pause"),
            data.get("confidence"),
            dict(data),
        )


@dataclass(frozen=True)
class FillerReport:
    count: int
    removed_seconds: float
    input_duration_seconds: float | None
    output_duration_seconds: float | None
    segments: list[FillerSegment] | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FillerReport:
        """Parse a filler removal report (``result.fillers`` or the ``fillers`` JSON output).

        ``segments`` is None in job lists (the summary only); ``output_duration_seconds`` is None for
        ``timestamps_only`` jobs.
        """
        segments = data.get("segments")
        return cls(
            data["count"],
            data["removed_seconds"],
            data.get("input_duration_seconds"),
            data.get("output_duration_seconds"),
            [FillerSegment.from_dict(item) for item in segments] if segments is not None else None,
            dict(data),
        )


@dataclass(frozen=True)
class JobResult:
    fillers: FillerReport | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobResult:
        """Parse the JSON results of a succeeded job (filler removal: ``fillers``)."""
        fillers = data.get("fillers")
        return cls(FillerReport.from_dict(fillers) if fillers else None, dict(data))


@dataclass(frozen=True)
class Job:
    id: str
    object: str
    task: str
    model: str
    status: str
    progress: float
    input: JobInput
    output: JobOutput | None
    cost: JobCost
    receipt: JobReceipt
    error: JobError | None
    mode: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    raw: dict[str, Any] = field(repr=False, compare=False)
    result: JobResult | None = None
    options: dict[str, Any] = field(default_factory=dict)
    payment: JobPayment | None = None
    end_user: str | None = None
    served_by: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Job:
        """Parse a job response and nested billing details."""
        return cls(
            data["id"],
            data.get("object", "job"),
            data["task"],
            data["model"],
            data["status"],
            data["progress"],
            JobInput.from_dict(data["input"]),
            JobOutput.from_dict(data["output"]) if data.get("output") else None,
            JobCost.from_dict(data["cost"]),
            JobReceipt.from_dict(data["receipt"]),
            JobError.from_dict(data["error"]) if data.get("error") else None,
            data["mode"],
            _date(data["created_at"]),
            _optional_date(data.get("started_at")),
            _optional_date(data.get("finished_at")),
            dict(data),
            JobResult.from_dict(data["result"]) if data.get("result") else None,
            dict(data.get("options") or {}),
            JobPayment.from_dict(data["payment"]) if data.get("payment") else None,
            data.get("end_user"),
            data.get("served_by"),
        )

    @property
    def fillers(self) -> FillerReport | None:
        """The filler removal report of a succeeded filler job (``result.fillers``), else None."""
        return self.result.fillers if self.result is not None else None

    @property
    def is_terminal(self) -> bool:
        """Whether the job has succeeded, failed, or been canceled."""
        return self.status in ("succeeded", "failed", "canceled")

    @property
    def succeeded(self) -> bool:
        """Whether output was produced successfully."""
        return self.status == "succeeded"


@dataclass(frozen=True)
class OutputLink:
    url: str = field(repr=False)
    expires_at: datetime
    filename: str
    raw: dict[str, Any] = field(repr=False, compare=False)
    name: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OutputLink:
        """Parse a signed output download link (``name``: which output, e.g. ``image`` or ``mask``)."""
        return cls(data["url"], _date(data["expires_at"]), data["filename"], dict(data), data.get("name"))


@dataclass(frozen=True)
class CursorPage(Generic[T]):
    data: list[T]
    next_cursor: str | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], parser: Callable[[Mapping[str, Any]], T]) -> CursorPage[T]:
        """Parse a page using the supplied item parser."""
        return cls([parser(item) for item in data["data"]], data.get("next_cursor"), dict(data))
