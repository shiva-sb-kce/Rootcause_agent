"""Detection: compare each hour with the same hour of day in the trusted past."""
from statistics import median

BASELINE_DAYS = 14


def robust_z(value, history):
    mid = median(history)
    mad = median(abs(x - mid) for x in history)
    scale = max(1.4826 * mad, 0.03 * abs(mid), 1e-9)  # floor avoids divide-by-zero
    return (value - mid) / scale, mid


def signals(row, history):
    """Abnormal signals for one hour. `history` = healthy rows for the same hour of day."""
    found = []
    for metric in ("revenue", "orders"):
        z, mid = robust_z(row[metric], [r[metric] for r in history])
        change = (row[metric] - mid) / mid if mid else 0
        if abs(z) > 4 and abs(change) > 0.12:
            found.append({"metric": metric, "value": round(row[metric], 2), "expected": round(mid, 2),
                          "change_pct": round(100 * change, 1), "z": round(z, 1)})
    # A single region going quiet barely moves the total, so watch each region too.
    for region in row["regions"]:
        z, mid = robust_z(row["regions"][region], [r["regions"].get(region, 0) for r in history])
        change = (row["regions"][region] - mid) / mid if mid else 0
        if z < -4 and change < -0.5:
            found.append({"metric": f"orders from {region}", "value": row["regions"][region],
                          "expected": round(mid, 1), "change_pct": round(100 * change, 1), "z": round(z, 1)})
    return found


def scan(rows):
    """Return the current incident (or None). Anomalous hours never enter the baseline."""
    by_hod, anomalies = {}, {}
    for row in rows:
        history = by_hod.setdefault(row["hour"] % 24, [])
        found = signals(row, history[-BASELINE_DAYS:]) if len(history) >= 5 else []
        if found:
            anomalies[row["hour"]] = found
        else:
            history.append(row)
    if not rows or rows[-1]["hour"] not in anomalies:
        return None
    end = start = rows[-1]["hour"]
    while start - 1 in anomalies:
        start -= 1
    main = max(anomalies[end], key=lambda s: abs(s["z"]))
    return {"onset": start, "latest": end, "hours": end - start + 1, "signal": main,
            "signals": anomalies[end]}
