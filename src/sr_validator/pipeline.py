from dataclasses import dataclass
from pathlib import Path

from sr_validator.extract.claude_cli import ExtractionResult, extract_with_claude
from sr_validator.extract.text import file_to_text
from sr_validator.normalize import to_shipping_request
from sr_validator.rules import validate
from sr_validator.schema import Booking, Issue, ShippingRequest


@dataclass
class CheckResult:
    sr: ShippingRequest
    issues: list[Issue]
    extraction: ExtractionResult


def check_raw(raw: dict, bookings: dict[str, Booking]) -> tuple[ShippingRequest, list[Issue]]:
    sr = to_shipping_request(raw)
    return sr, validate(sr, bookings)


def check_file(path: Path, bookings: dict[str, Booking], extractor=extract_with_claude) -> CheckResult:
    ext = extractor(file_to_text(path))
    sr, issues = check_raw(ext.raw, bookings)
    return CheckResult(sr, issues, ext)
