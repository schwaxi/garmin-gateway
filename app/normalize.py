"""Antwortformen von Garmin (Personal API und python-garminconnect) vereinheitlichen."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


# ---------------------------------------------------------------- Sportarten
def normalize_activity_types(raw: Any) -> list[dict[str, Any]]:
    """Liste aus {"typeId", "typeKey", "parentTypeId"} - egal ob Garmin Liste oder dict liefert."""
    if isinstance(raw, dict):
        raw = raw.get("activityTypes") or raw.get("items") or list(raw.values())
    out: list[dict[str, Any]] = []
    for t in raw or []:
        if isinstance(t, dict) and t.get("typeKey"):
            out.append({"typeId": t.get("typeId"), "typeKey": t.get("typeKey"),
                        "parentTypeId": t.get("parentTypeId")})
    return out


# ---------------------------------------------------------------- Ausrüstung
def gear_names(raw: Any) -> list[str]:
    """Namen aus den verschiedenen Garmin-Antwortformen (alt: filterGear, neu: v2) herausholen."""
    if isinstance(raw, dict):
        raw = raw.get("gearList") or raw.get("gear") or raw.get("items") or raw.get("gearDTOs") or [raw]
    names: list[str] = []

    def add(v: Any) -> None:
        v = str(v).strip() if v else ""
        if v and v.lower() not in ("other", "none", "null") and v not in names:
            names.append(v)

    for g in raw or []:
        if not isinstance(g, dict):
            continue
        add(g.get("displayName"))
        add(g.get("customMakeModel"))
        add(g.get("name"))
        add(" ".join(str(x) for x in (g.get("gearMakeName"), g.get("gearModelName")) if x and x != "Other"))
        add(" ".join(str(x) for x in (g.get("brand"), g.get("model")) if x))
    return names


# ---------------------------------------------------------------- Gewicht
def _kg(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    v = float(value)
    if v <= 0:
        return None
    # Garmin liefert Gewichte üblicherweise in Gramm (80500 = 80,5 kg); kleine Werte gelten als kg.
    return round(v / 1000.0, 2) if v > 400 else round(v, 2)


def _date(entry: dict[str, Any]) -> str:
    for key in ("calendarDate", "date"):
        v = entry.get(key)
        if isinstance(v, str):
            text = v.strip()
            if len(text) >= 10 and text[4] == "-" and text[7] == "-":
                return text[:10]
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            ts = v / 1000 if v > 1e11 else v
            return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
    return ""


def normalize_weight_entry(entry: dict[str, Any]) -> dict[str, Any]:
    weight = entry.get("weight")
    if weight is None:
        weight = entry.get("weightInKg")
    return {
        "date": _date(entry),
        "kg": _kg(weight),
        "bodyFat": entry.get("bodyFat"),
        "bmi": entry.get("bmi"),
        "source": entry.get("sourceType") or entry.get("source"),
    }


def _weight_entries(payload: Any) -> list[Any]:
    """Einzelne Wiege-Einträge aus den verschiedenen Garmin-Antwortformen holen.

    - Personal API: {"dailyWeightSummaries": [{"summaryDate", "latestWeight", "allWeightMetrics": [...]}]}
    - python-garminconnect: {"dateWeightList": [...]}
    - direkt eine Liste
    """
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    summaries = payload.get("dailyWeightSummaries")
    if isinstance(summaries, list):
        entries: list[Any] = []
        for day in summaries:
            if not isinstance(day, dict):
                continue
            metrics = day.get("allWeightMetrics")
            if isinstance(metrics, list) and metrics:
                entries.extend(metrics)
            elif isinstance(day.get("latestWeight"), dict):
                entries.append(day["latestWeight"])
        return entries
    for key in ("dateWeightList", "weightList", "weights", "items"):
        v = payload.get(key)
        if isinstance(v, list):
            return v
    return []


def normalize_weights(payload: Any) -> list[dict[str, Any]]:
    """Wiege-Einträge aus der Personal API oder von get_body_composition auf eine Liste bringen."""
    entries = _weight_entries(payload)
    out: list[dict[str, Any]] = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        n = normalize_weight_entry(e)
        if n["date"] and n["kg"] is not None:
            out.append(n)
    out.sort(key=lambda x: x["date"])
    return out
