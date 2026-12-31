from datetime import date, timedelta
from zoneinfo import ZoneInfo

import httpx

from app.holidays import is_polish_holiday

WARSAW = ZoneInfo("Europe/Warsaw")
BASE_URL = "https://pdp-api.plk-sa.pl"
FROM_ID = 79632
TO_ID = 80416
PUBLISHED_UNTIL = date(2027, 12, 11)
NEXT_ANNUAL = date(2027, 12, 12)
MARCH_START = date(2027, 3, 14)
TEMP_START = date(2027, 1, 10)
TEMP_END = date(2027, 1, 16)

RATE_LIMIT_HEADERS = {
    "X-RateLimit-Hourly-Limit": "100",
    "X-RateLimit-Hourly-Remaining": "89",
    "X-RateLimit-Daily-Limit": "1000",
    "X-RateLimit-Daily-Remaining": "907",
}


def _hhmm(total_minutes: int) -> tuple[str, int]:
    day = total_minutes // 1440
    minutes = total_minutes % 1440
    return f"{minutes // 60:02d}:{minutes % 60:02d}", day


def _train(
    number: str,
    dep_minutes: int,
    *,
    arr_delta: int = 28,
    dep_day: int = 0,
    category: str = "K7",
    carrier: str = "KMŁ",
) -> dict:
    dep, extra_day = _hhmm(dep_minutes)
    arr, arr_extra = _hhmm(dep_minutes + arr_delta)
    return {
        "train_number": number,
        "carrier": carrier,
        "category": category,
        "dep": dep,
        "dep_day": dep_day + extra_day,
        "arr": arr,
        "arr_day": dep_day + arr_extra,
        "platform": "1",
        "track": "2",
    }


def _base_trains(count: int, *, friday_night: bool = False) -> list[dict]:
    trains = []
    for index in range(count):
        number = str(33000 + index)
        dep_minutes = 5 * 60 + index * 20
        trains.append(_train(number, dep_minutes))
    # Stable numbers used by the plan examples.
    if count >= 2:
        trains[0] = _train("33488", 22 * 60 + 36)
        trains[1] = _train("33282", 17 * 60 + 10)
        trains[2] = _train("30684", 18 * 60 + 12)
        trains[3] = _train("33052", 7 * 60 + 5, category="K7")
    if friday_night:
        trains.append(_train("33999", 15, dep_day=1))
    return trains


def march_shift(trains: list[dict], changed_count: int) -> list[dict]:
    shifted = []
    remaining = changed_count
    for train in trains:
        item = dict(train)
        if item["train_number"] == "33488":
            item["dep"] = "23:06"
            item["arr"] = "23:34"
            remaining -= 1
        elif item["train_number"] == "33282":
            dep_minutes = 16 * 60 + 53
            item["dep"] = "16:53"
            item["arr"] = "17:21"
            remaining -= 1
        elif remaining > 0 and item["train_number"] not in {"30684", "33052"}:
            dep_h, dep_m = map(int, item["dep"].split(":"))
            arr_h, arr_m = map(int, item["arr"].split(":"))
            item["dep"], extra = _hhmm(dep_h * 60 + dep_m + 10)
            item["dep_day"] = item["dep_day"] + extra
            item["arr"], arr_extra = _hhmm(arr_h * 60 + arr_m + 10)
            item["arr_day"] = item["arr_day"] + arr_extra
            remaining -= 1
        shifted.append(item)
    return shifted


def diagram_for(
    day: date,
    *,
    march: bool = False,
    temporary: bool = False,
    long_temporary: bool = False,
    special_days: bool = False,
    minor_category: bool = False,
    adhoc: date | None = None,
    annual: bool = False,
    revision_day: date | None = None,
) -> list[dict]:
    if day > PUBLISHED_UNTIL:
        if annual and day >= NEXT_ANNUAL:
            return _base_trains(41)
        return []

    holiday = is_polish_holiday(day)
    if holiday:
        count = 36 if (day.month, day.day) == (1, 6) else 37
        trains = _base_trains(count)
    elif day.weekday() == 4:
        trains = _base_trains(41, friday_night=True)
    elif day.weekday() >= 5:
        trains = _base_trains(37)
    else:
        trains = _base_trains(41)

    if march and day >= MARCH_START and not holiday:
        # Keep the same shifted train numbers on every day; weekend counts are
        # lower only because fewer of those trains operate.
        trains = march_shift(trains, 30)
    if temporary and TEMP_START <= day <= TEMP_END:
        updated = []
        for train in trains:
            item = dict(train)
            if item["train_number"] == "30684":
                arr_h, arr_m = map(int, item["arr"].split(":"))
                item["arr"], extra = _hhmm(arr_h * 60 + arr_m + 2)
                item["arr_day"] = item["arr_day"] + extra
            updated.append(item)
        trains = updated
    if long_temporary and date(2027, 1, 10) <= day <= date(2027, 2, 6):
        updated = []
        for train in trains:
            item = dict(train)
            if item["train_number"] == "33488":
                arr_h, arr_m = map(int, item["arr"].split(":"))
                item["arr"], extra = _hhmm(arr_h * 60 + arr_m + 14)
                item["arr_day"] = item["arr_day"] + extra
            updated.append(item)
        trains = updated
    if special_days and (day.month, day.day) in {(12, 31), (1, 5)}:
        trains = list(trains) + [_train("33490", 24, dep_day=1)]
    if minor_category and day >= date(2027, 1, 10):
        updated = []
        for train in trains:
            item = dict(train)
            if item["train_number"] == "33052":
                item["category"] = "K7P"
            updated.append(item)
        trains = updated
    if adhoc is not None and day >= adhoc and not holiday:
        trains = march_shift(trains, 5)
    if revision_day is not None and day == revision_day:
        updated = []
        for train in trains:
            item = dict(train)
            if item["train_number"] == "33052":
                item["dep"] = "07:15"
                item["arr"] = "07:43"
            updated.append(item)
        trains = updated
    return trains


def route_for(train: dict, day: date) -> dict:
    return {
        "scheduleId": 2026,
        "orderId": int(train["train_number"]),
        "carrierCode": train["carrier"],
        "nationalNumber": train["train_number"],
        "commercialCategorySymbol": train["category"],
        "operatingDates": [day.isoformat()],
        "stations": [
            {
                "stationId": FROM_ID,
                "orderNumber": 1,
                "departureTime": f"{train['dep']}:00",
                "departureDay": train["dep_day"],
                "departureTrainNumber": train["train_number"],
                "departureCommercialCategory": train["category"],
                "departurePlatform": train["platform"],
                "departureTrack": train["track"],
            },
            {
                "stationId": TO_ID,
                "orderNumber": 2,
                "arrivalTime": f"{train['arr']}:00" if train["arr"] else None,
                "arrivalDay": train["arr_day"],
            },
        ],
    }


def mock_schedule_calendar(
    router,
    calendar,
    *,
    fail_from: date | None = None,
) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "test-key"
        params = request.url.params
        assert params["fromStations"] == str(FROM_ID)
        assert params["toStations"] == str(TO_ID)
        assert params["fullRoute"] == "false"
        assert params["dictionaries"] == "false"
        date_from = date.fromisoformat(params["dateFrom"])
        date_to = date.fromisoformat(params["dateTo"])
        calls.append((params["dateFrom"], params["dateTo"]))
        if fail_from is not None and date_from >= fail_from:
            return httpx.Response(429, json={"title": "Too Many Requests"})
        # Live PLK omits `routes` on empty post-horizon windows.
        if date_from > PUBLISHED_UNTIL and not any(
            calendar(date_from + timedelta(days=offset))
            for offset in range((date_to - date_from).days + 1)
        ):
            return httpx.Response(
                200,
                json={"generatedAt": "2026-12-30T00:00:00Z", "dictionaries": None},
                headers=RATE_LIMIT_HEADERS,
            )
        routes = []
        cursor = date_from
        while cursor <= date_to:
            for train in calendar(cursor):
                routes.append(route_for(train, cursor))
            cursor += timedelta(days=1)
        return httpx.Response(
            200, json={"routes": routes}, headers=RATE_LIMIT_HEADERS
        )

    router.get(f"{BASE_URL}/api/v1/schedules").mock(side_effect=handler)
    return calls
