"""Form and query parsing for the Web_App (Req 11.11, 13.5, 13.6, 14.3).

Each parser takes the submitted strings as a ``Mapping[str, str]`` (Starlette's
``FormData`` and ``QueryParams`` both qualify) and returns a ``FormResult``:

* ``value`` is the parsed value, or ``None`` when there are errors or the form
  was not submitted.
* ``errors`` maps a form field name to the message shown next to that field.
* ``raw`` holds the submitted strings (whitespace stripped) so a template can
  show the form again with what the user typed.

Parsing happens in two steps. First every field is converted from text, and
all conversion errors are reported together ("This field is required.",
"Enter a number."). When every field converts, the library validates the
values (``validate_farmer``, ``config_from_daily``), and the field named in its
``ValidationError`` selects the input that shows the message. The library
stops at its first error, so at most one validation message is shown then.

Field names:

* Farmer form: ``name``, ``area_ha``, ``crop``, ``stage``, ``soil_moisture``,
  ``position``, ``conveyance_efficiency``. These match the library field names.
* Settings form: ``cycle_days``, ``et0_mm_per_day``, ``available_water``,
  ``extraction_limit``, ``pump_rate_m3_per_h``, and ``window1_start`` /
  ``window1_end`` up to ``window4_start`` / ``window4_end`` as ``HH:MM``.
  Errors in one time go on that time's field. Errors about the set of windows
  as a whole, such as overlap, use the key ``"windows"``.
* Outage query: ``start`` and ``end`` in hours from the cycle start, plus an
  optional second Outage ``start2`` / ``end2``.
* Shortage query: ``available_pct`` and ``extraction_pct``.

"Not submitted" convention for the scenario queries: when none of the query's
fields is present, the parser returns ``FormResult(value=None, errors={})`` so
the route can show an empty form. ``FormResult.submitted`` tells this case
apart from a submission with errors.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from fairflow.config import MINUTES_PER_DAY
from fairflow.errors import ValidationError
from fairflow.models import Farmer
from fairflow.registry import validate_farmer
from fairflow.scenarios import Outage, Shortage
from fairflow.web.store import MAX_DAILY_WINDOWS, config_from_daily
from fairflow.web.types import DailySettings, FarmerFields

T = TypeVar("T")

REQUIRED = "This field is required."
NOT_A_NUMBER = "Enter a number."
NOT_FINITE = "Enter a finite number."
NAME_MAX_LENGTH = 100

FARMER_FIELDS: tuple[str, ...] = (
    "name",
    "area_ha",
    "crop",
    "stage",
    "soil_moisture",
    "position",
    "conveyance_efficiency",
)
SETTINGS_NUMBER_FIELDS: tuple[str, ...] = (
    "cycle_days",
    "et0_mm_per_day",
    "available_water",
    "extraction_limit",
    "pump_rate_m3_per_h",
)
WINDOW_FIELDS: tuple[tuple[str, str], ...] = tuple(
    (f"window{i}_start", f"window{i}_end") for i in range(1, MAX_DAILY_WINDOWS + 1)
)
SETTINGS_FIELDS: tuple[str, ...] = SETTINGS_NUMBER_FIELDS + tuple(f for pair in WINDOW_FIELDS for f in pair)
WINDOWS_KEY = "windows"
"""Error key for problems with the set of Power_Windows as a whole."""

OUTAGE_FIELDS: tuple[str, ...] = ("start", "end", "start2", "end2")
SHORTAGE_FIELDS: tuple[str, ...] = ("available_pct", "extraction_pct")

_SETTINGS_ERROR_FIELDS: Mapping[str, str] = {
    **{name: name for name in SETTINGS_NUMBER_FIELDS},
    "daily_windows": WINDOWS_KEY,
    "windows": WINDOWS_KEY,
}
_FARMER_ERROR_FIELDS: Mapping[str, str] = {name: name for name in FARMER_FIELDS}

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


@dataclass(frozen=True)
class FormResult(Generic[T]):
    """The outcome of parsing one form or query."""

    value: T | None
    errors: Mapping[str, str] = field(default_factory=dict)
    raw: Mapping[str, str] = field(default_factory=dict)
    submitted: bool = True

    @property
    def ok(self) -> bool:
        """True when parsing produced a value and no errors."""
        return self.value is not None and not self.errors


# --------------------------------------------------------------------------- helpers


def error_field_for(exc: ValidationError, mapping: Mapping[str, str], default: str) -> str:
    """Return the form field that should show ``exc``, or ``default`` if unmapped."""
    return mapping.get(exc.field, default)


def error_message(exc: ValidationError) -> str:
    """The library message as a sentence: first letter upper case, final period."""
    text = exc.message.strip() or "Invalid value"
    text = text[0].upper() + text[1:]
    return text if text.endswith(".") else text + "."


def _raw(data: Mapping[str, str], names: tuple[str, ...]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name in names:
        value = data.get(name)
        result[name] = "" if value is None else str(value).strip()
    return result


def _parse_number(text: str, name: str, errors: dict[str, str]) -> float | None:
    """Parse ``text`` as a finite float, recording an error under ``name`` on failure."""
    if text == "":
        errors[name] = REQUIRED
        return None
    try:
        value = float(text)
    except ValueError:
        errors[name] = NOT_A_NUMBER
        return None
    if not math.isfinite(value):
        errors[name] = NOT_FINITE
        return None
    return value


def _parse_time(text: str, name: str, errors: dict[str, str], *, is_end: bool) -> int | None:
    """Parse ``HH:MM`` into minutes after midnight. ``24:00`` is accepted only as an end."""
    match = _TIME_RE.match(text)
    if match is None:
        errors[name] = "Enter a time as HH:MM, for example 06:30."
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours == 24 and minutes == 0:
        if is_end:
            return MINUTES_PER_DAY
        errors[name] = "A window cannot start at 24:00."
        return None
    if hours > 23 or minutes > 59:
        errors[name] = "Enter a time from 00:00 to 23:59."
        return None
    return hours * 60 + minutes


def format_number(value: float) -> str:
    """Show ``value`` without a trailing ``.0`` for whole numbers."""
    value = float(value)
    return str(int(value)) if value.is_integer() else repr(value)


def format_time(minutes: int) -> str:
    """Minutes after midnight as ``HH:MM`` (1440 becomes ``24:00``)."""
    return f"{int(minutes) // 60:02d}:{int(minutes) % 60:02d}"


# --------------------------------------------------------------------------- farmer


def farmer_form_values(fields: FarmerFields | Farmer) -> dict[str, str]:
    """The strings that pre-fill the Farmer form for an existing Farmer."""
    return {
        "name": fields.name,
        "area_ha": format_number(fields.area_ha),
        "crop": fields.crop,
        "stage": fields.stage,
        "soil_moisture": format_number(fields.soil_moisture),
        "position": format_number(fields.position),
        "conveyance_efficiency": format_number(fields.conveyance_efficiency),
    }


def parse_farmer_form(form: Mapping[str, str]) -> FormResult[FarmerFields]:
    """Parse and validate the add or edit Farmer form."""
    raw = _raw(form, FARMER_FIELDS)
    errors: dict[str, str] = {}

    name = raw["name"]
    if name == "":
        errors["name"] = REQUIRED
    elif len(name) > NAME_MAX_LENGTH:
        errors["name"] = f"Name must be at most {NAME_MAX_LENGTH} characters."
    for text_field in ("crop", "stage"):
        if raw[text_field] == "":
            errors[text_field] = REQUIRED
    numbers = {
        name_: _parse_number(raw[name_], name_, errors)
        for name_ in ("area_ha", "soil_moisture", "position", "conveyance_efficiency")
    }
    if errors:
        return FormResult(value=None, errors=errors, raw=raw)

    fields = FarmerFields(
        name=name,
        area_ha=numbers["area_ha"],  # type: ignore[arg-type]
        crop=raw["crop"],
        stage=raw["stage"],
        soil_moisture=numbers["soil_moisture"],  # type: ignore[arg-type]
        position=numbers["position"],  # type: ignore[arg-type]
        conveyance_efficiency=numbers["conveyance_efficiency"],  # type: ignore[arg-type]
    )
    try:
        validate_farmer(
            Farmer(
                farmer_id="F00",  # placeholder; the Data_Store assigns the real identifier
                name=fields.name,
                area_ha=fields.area_ha,
                crop=fields.crop,
                stage=fields.stage,
                soil_moisture=fields.soil_moisture,
                position=fields.position,
                conveyance_efficiency=fields.conveyance_efficiency,
            )
        )
    except ValidationError as exc:
        key = error_field_for(exc, _FARMER_ERROR_FIELDS, "name")
        return FormResult(value=None, errors={key: error_message(exc)}, raw=raw)
    return FormResult(value=fields, errors={}, raw=raw)


# --------------------------------------------------------------------------- settings


def settings_form_values(daily: DailySettings) -> dict[str, str]:
    """The strings that pre-fill the Settings form for the stored Cycle_Config."""
    values = {name: format_number(getattr(daily, name)) for name in SETTINGS_NUMBER_FIELDS}
    windows = sorted(daily.daily_windows)
    for index, (start_name, end_name) in enumerate(WINDOW_FIELDS):
        if index < len(windows):
            values[start_name] = format_time(windows[index][0])
            values[end_name] = format_time(windows[index][1])
        else:
            values[start_name] = ""
            values[end_name] = ""
    return values


def parse_settings_form(form: Mapping[str, str]) -> FormResult[DailySettings]:
    """Parse and validate the Settings form.

    Empty window pairs are skipped. A pair with only one time filled in is an
    error on the empty field. A pair whose end is not after its start is an
    error on the end field. Overlapping windows are reported under ``"windows"``.
    """
    raw = _raw(form, SETTINGS_FIELDS)
    errors: dict[str, str] = {}
    numbers = {name: _parse_number(raw[name], name, errors) for name in SETTINGS_NUMBER_FIELDS}

    windows: list[tuple[int, int]] = []
    for start_name, end_name in WINDOW_FIELDS:
        start_text, end_text = raw[start_name], raw[end_name]
        if start_text == "" and end_text == "":
            continue
        if start_text == "":
            errors[start_name] = REQUIRED
        if end_text == "":
            errors[end_name] = REQUIRED
        start = _parse_time(start_text, start_name, errors, is_end=False) if start_text else None
        end = _parse_time(end_text, end_name, errors, is_end=True) if end_text else None
        if start is None or end is None:
            continue
        if end <= start:
            errors[end_name] = "End time must be after start time."
            continue
        windows.append((start, end))
    if errors:
        return FormResult(value=None, errors=errors, raw=raw)

    daily = DailySettings(
        cycle_days=numbers["cycle_days"],  # type: ignore[arg-type]
        et0_mm_per_day=numbers["et0_mm_per_day"],  # type: ignore[arg-type]
        available_water=numbers["available_water"],  # type: ignore[arg-type]
        extraction_limit=numbers["extraction_limit"],  # type: ignore[arg-type]
        pump_rate_m3_per_h=numbers["pump_rate_m3_per_h"],  # type: ignore[arg-type]
        daily_windows=tuple(sorted(windows)),
    )
    try:
        config_from_daily(daily)
    except ValidationError as exc:
        key = error_field_for(exc, _SETTINGS_ERROR_FIELDS, WINDOWS_KEY)
        return FormResult(value=None, errors={key: error_message(exc)}, raw=raw)
    return FormResult(value=daily, errors={}, raw=raw)


# --------------------------------------------------------------------------- scenarios


def _not_submitted(params: Mapping[str, str], names: tuple[str, ...]) -> bool:
    return all(params.get(name) is None for name in names)


def parse_outage_query(params: Mapping[str, str]) -> FormResult[list[Outage]]:
    """Parse one or two Outages given in hours from the cycle start.

    ``start`` and ``end`` are required once the form is submitted. ``start2``
    and ``end2`` are optional, but both must be given together. Each start
    must be 0 or more and each end must be after its start. The returned
    Outages are in minutes, in the order entered.
    """
    raw = _raw(params, OUTAGE_FIELDS)
    if _not_submitted(params, OUTAGE_FIELDS):
        return FormResult(value=None, errors={}, raw=raw, submitted=False)

    errors: dict[str, str] = {}
    outages: list[Outage] = []
    for start_name, end_name, optional in (("start", "end", False), ("start2", "end2", True)):
        if optional and raw[start_name] == "" and raw[end_name] == "":
            continue
        start = _parse_number(raw[start_name], start_name, errors)
        end = _parse_number(raw[end_name], end_name, errors)
        if start is not None and start < 0:
            errors[start_name] = "Enter 0 or more hours."
            start = None
        if start is None or end is None:
            continue
        if end <= start:
            errors[end_name] = "End must be after start."
            continue
        outages.append(Outage(start=start * 60.0, end=end * 60.0))
    if errors:
        return FormResult(value=None, errors=errors, raw=raw)
    return FormResult(value=outages, errors={}, raw=raw)


def parse_shortage_query(params: Mapping[str, str]) -> FormResult[Shortage]:
    """Parse the shortage percentages.

    Once the form is submitted, an empty percentage means 0, so a user can cut
    only one of the two limits. Each value must be from 0 to 100.
    """
    raw = _raw(params, SHORTAGE_FIELDS)
    if _not_submitted(params, SHORTAGE_FIELDS):
        return FormResult(value=None, errors={}, raw=raw, submitted=False)

    errors: dict[str, str] = {}
    values: dict[str, float] = {}
    for name in SHORTAGE_FIELDS:
        value = 0.0 if raw[name] == "" else _parse_number(raw[name], name, errors)
        if value is None:
            continue
        if not 0 <= value <= 100:
            errors[name] = "Enter a percentage from 0 to 100."
            continue
        values[name] = value
    if errors:
        return FormResult(value=None, errors=errors, raw=raw)
    return FormResult(
        value=Shortage(
            available_reduction_pct=values["available_pct"],
            extraction_reduction_pct=values["extraction_pct"],
        ),
        errors={},
        raw=raw,
    )
