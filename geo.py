"""Geographic distance (haversine) and coordinate validation helpers."""
import math

EARTH_RADIUS_M = 6371000.0


def validate_location(lat, lon, acc):
    """Validate and coerce GPS coordinates and accuracy.

    Raises ValueError if values are missing, non-finite (NaN/Inf),
    out of valid geographic bounds, or negative accuracy.
    """
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError) as exc:
        raise ValueError("missing_coords") from exc

    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        raise ValueError("non_finite_coords")
    if not (-90.0 <= lat_f <= 90.0) or not (-180.0 <= lon_f <= 180.0):
        raise ValueError("out_of_bounds_coords")

    if acc is None:
        raise ValueError("missing_accuracy")
    try:
        acc_f = float(acc)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_accuracy") from exc

    if not math.isfinite(acc_f) or acc_f < 0.0:
        raise ValueError("invalid_accuracy")

    return lat_f, lon_f, acc_f


def distance_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in meters using numerically stable haversine."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    a = min(1.0, max(0.0, a))
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
