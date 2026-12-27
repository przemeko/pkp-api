from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config import Settings

WARSAW = ZoneInfo("Europe/Warsaw")


def now_warsaw() -> datetime:
    return datetime.now(WARSAW)


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _blank_to_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    return text


def parse_departure_clock(value: object) -> time | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text == "":
        return None

    # "1.16:58:00" includes a day component; departureDay is authoritative.
    if "." in text:
        day_part, _, clock_part = text.partition(".")
        if day_part.isdigit() and clock_part.count(":") >= 1:
            text = clock_part

    parts = text.split(":")
    if len(parts) < 2:
        return None
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = int(float(parts[2])) if len(parts) > 2 else 0
        return time(hour=hours, minute=minutes, second=seconds)
    except ValueError:
        return None


def parse_local_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or value.strip() == "":
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=WARSAW)
    return parsed.astimezone(WARSAW)


def _find_station(stations: object, station_id: int) -> dict | None:
    if not isinstance(stations, list):
        return None
    for stop in stations:
        if isinstance(stop, dict) and _as_int(stop.get("stationId")) == station_id:
            return stop
    return None


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=WARSAW)
    return dt.astimezone(WARSAW)


def _platform_and_track(from_stop: dict, operating_date: str) -> tuple[str | None, str | None]:
    variants = from_stop.get("platformVariants")
    if isinstance(variants, list):
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            dates = variant.get("operatingDates")
            if isinstance(dates, list) and operating_date in dates:
                return (
                    _blank_to_none(variant.get("departurePlatform")),
                    _blank_to_none(variant.get("departureTrack")),
                )
    return (
        _blank_to_none(from_stop.get("departurePlatform")),
        _blank_to_none(from_stop.get("departureTrack")),
    )


def _match_operation(
    operations: list,
    schedule_id: object,
    order_id: object,
    operating_date: str,
    from_station_id: int,
) -> tuple[dict | None, dict | None]:
    for train in operations:
        if not isinstance(train, dict):
            continue
        if _as_int(train.get("scheduleId")) != _as_int(schedule_id):
            continue
        if _as_int(train.get("orderId")) != _as_int(order_id):
            continue
        if str(train.get("operatingDate")) != operating_date:
            continue
        stop = _find_station(train.get("stations"), from_station_id)
        if stop is not None:
            return train, stop
    return None, None


def _schedule_departure_datetime(
    operating_date: str,
    from_stop: dict,
) -> datetime | None:
    clock = parse_departure_clock(from_stop.get("departureTime"))
    if clock is None:
        return None
    try:
        base_date = date.fromisoformat(operating_date)
    except ValueError:
        return None
    day_offset = _as_int(from_stop.get("departureDay"))
    if day_offset is None:
        day_offset = 0
    calendar_date = base_date + timedelta(days=day_offset)
    return datetime.combine(calendar_date, clock, tzinfo=WARSAW)


def _delay_minutes(operation_stop: dict | None) -> int:
    if operation_stop is None:
        return 0
    delay = operation_stop.get("departureDelayMinutes")
    if isinstance(delay, int) and not isinstance(delay, bool):
        return delay
    planned = parse_local_datetime(operation_stop.get("plannedDeparture"))
    actual = parse_local_datetime(operation_stop.get("actualDeparture"))
    if planned is not None and actual is not None:
        return int((actual - planned).total_seconds() // 60)
    return 0


def _train_number(from_stop: dict, route: dict) -> str:
    departure_number = _blank_to_none(from_stop.get("departureTrainNumber"))
    if departure_number is not None:
        return departure_number
    national_number = _blank_to_none(route.get("nationalNumber"))
    if national_number is not None:
        return national_number
    return ""


def build_departures_payload(
    routes: list,
    operations: list,
    generated_at: datetime,
    limit: int,
    settings: Settings,
) -> dict:
    generated_at = _aware(generated_at).replace(microsecond=0)
    today = generated_at.date()
    tomorrow = today + timedelta(days=1)
    window = {today.isoformat(), tomorrow.isoformat()}

    candidates: list[dict] = []

    for route in routes:
        if not isinstance(route, dict):
            continue
        stations = route.get("stations")
        from_stop = _find_station(stations, settings.from_station_id)
        to_stop = _find_station(stations, settings.to_station_id)
        if from_stop is None or to_stop is None:
            continue
        if parse_departure_clock(from_stop.get("departureTime")) is None:
            continue
        from_order = _as_int(from_stop.get("orderNumber"))
        to_order = _as_int(to_stop.get("orderNumber"))
        if from_order is None or to_order is None or from_order >= to_order:
            continue

        operating_dates = route.get("operatingDates")
        if not isinstance(operating_dates, list):
            continue

        for operating_date in operating_dates:
            if not isinstance(operating_date, str) or operating_date not in window:
                continue

            operation, operation_stop = _match_operation(
                operations,
                route.get("scheduleId"),
                route.get("orderId"),
                operating_date,
                settings.from_station_id,
            )

            scheduled_dt = None
            if operation_stop is not None:
                scheduled_dt = parse_local_datetime(operation_stop.get("plannedDeparture"))
            if scheduled_dt is None:
                scheduled_dt = _schedule_departure_datetime(operating_date, from_stop)
            if scheduled_dt is None:
                continue

            delay_min = _delay_minutes(operation_stop)
            actual_dt = None
            if operation_stop is not None:
                actual_dt = parse_local_datetime(operation_stop.get("actualDeparture"))
            if actual_dt is not None:
                effective_dt = actual_dt
            else:
                effective_dt = scheduled_dt + timedelta(minutes=delay_min)

            if effective_dt < generated_at:
                continue

            cancelled = False
            if operation is not None and operation.get("trainStatus") == "X":
                cancelled = True
            if operation_stop is not None and operation_stop.get("isCancelled") is True:
                cancelled = True

            platform, track = _platform_and_track(from_stop, operating_date)
            in_minutes = max(
                0, int((effective_dt - generated_at).total_seconds() // 60)
            )
            candidates.append(
                {
                    "train_number": _train_number(from_stop, route),
                    "carrier": _blank_to_none(route.get("carrierCode")) or "",
                    "scheduled": scheduled_dt.strftime("%H:%M"),
                    "estimated": effective_dt.strftime("%H:%M"),
                    "departure_at": effective_dt.replace(microsecond=0).isoformat(),
                    "delay_min": delay_min,
                    "in_minutes": in_minutes,
                    "platform": platform,
                    "track": track,
                    "cancelled": cancelled,
                    "_sort_at": effective_dt,
                }
            )

    candidates.sort(key=lambda item: (item["_sort_at"], item["train_number"]))
    departures = []
    for item in candidates[:limit]:
        public = dict(item)
        public.pop("_sort_at")
        departures.append(public)

    return {
        "from": settings.from_station_name,
        "to": settings.to_station_name,
        "generated_at": generated_at.isoformat(),
        "departures": departures,
    }
