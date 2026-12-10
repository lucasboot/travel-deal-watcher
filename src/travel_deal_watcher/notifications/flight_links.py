"""Build Google Flights search links without flight queries or dependencies.

The minimal protobuf fields match a working Google Flights URL. Field meanings:
https://github.com/AWeirdDev/flights/blob/main/fast_flights/pb/flights.proto
"""

from __future__ import annotations

from base64 import urlsafe_b64encode
from datetime import date
from urllib.parse import urlencode


def _varint(value: int) -> bytes:
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def _integer(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _message(field: int, content: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(content)) + content


def _leg(origin: str, destination: str, departure: date) -> bytes:
    def airport(code: str) -> bytes:
        return _integer(1, 1) + _message(2, code.encode("ascii"))

    return _message(
        3,
        _message(2, departure.isoformat().encode("ascii"))
        + _message(13, airport(origin))
        + _message(14, airport(destination)),
    )


def google_flights_url(
    origin: str,
    destination: str,
    departure: date,
    returned: date | None = None,
    *,
    passengers: int = 1,
    cabin_class: str = "economy",
    currency: str = "BRL",
) -> str:
    seat = {"economy": 1, "premium_economy": 2, "business": 3, "first": 4}[cabin_class]
    payload = _integer(1, 28) + _integer(2, 2) + _leg(origin, destination, departure)
    if returned is not None:
        payload += _leg(destination, origin, returned)
    payload += _integer(8, 1) * passengers  # Adult passengers, matching this monitor's trip.
    payload += _integer(9, seat) + _integer(14, 1) + _integer(19, 1 if returned else 2)
    token = urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return "https://www.google.com/travel/flights?" + urlencode(
        {
            "hl": "pt",
            "gl": "br",
            "curr": currency,
            "tfs": token,
            "tfu": "EgIIAg",
        }
    )
