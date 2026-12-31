from datetime import datetime

RISK_POINTS = {
    "very high": 40,
    "high": 30,
    "moderate": 20,
    "low": 10,
}

OUTCOME_ADJUSTMENTS = {
    "scheduled": -40,
    "refused": -50,
    "reached": -25,
    "wrong_number": -10,
    "voicemail": -5,
    "no_answer": -3,
}


def normalize_opt_out(value: object) -> str:
    if value is None:
        return "unknown"
    token = str(value).strip().lower()
    if token in {"y", "yes", "true", "1", "opt_out", "opted_out"}:
        return "yes"
    if token in {"n", "no", "false", "0", "opt_in"}:
        return "no"
    return "unknown"


def is_phone_valid(phone: object) -> bool:
    if not phone:
        return False
    raw = str(phone).strip()
    if raw.upper() in {"N/A", "NONE", "NULL", "UNKNOWN"}:
        return False
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) not in (10, 11):
        return False
    if len(set(digits)) == 1 or digits.endswith("5550100"):
        return False
    return True


def compute_priority_score(
    risk_level: str,
    open_gaps: list[str],
    last_contact_at: str | None,
    last_contact_outcome: str | None,
    snapshot_date: str = "2026-12-15",
) -> int:
    score = RISK_POINTS.get(risk_level.strip().lower(), 5)
    score += len(open_gaps) * 15
    if "GSD" in open_gaps:
        score += 3
    if "EED" in open_gaps:
        score += 3

    if last_contact_outcome:
        score += OUTCOME_ADJUSTMENTS.get(last_contact_outcome.strip().lower(), 0)

    if last_contact_at:
        try:
            contact_dt = datetime.fromisoformat(last_contact_at.replace("Z", "+00:00"))
            ref_dt = datetime.fromisoformat(f"{snapshot_date}T23:59:59+00:00")
            age_days = max(0, (ref_dt - contact_dt).days)
            if age_days < 14:
                score -= 15
            elif age_days > 60:
                score += 5
        except ValueError:
            pass
    return score