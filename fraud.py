"""
Fraud and infraction scanner (pure logic, easy to test).

It runs over a member's recorded events and reports to the GMD and to the member's assigned executive. It only REPORTS and
recommends; the consequences themselves stay as the rules and the Terms and Conditions already set them for each tier.

The ladder, from mild to serious:
  clear         nothing to report
  notice        a procedural slip (for example a first late-payment warning): reported to the executive
  near_fraud    a pattern that suggests intent to deceive: reported to the GMD and the executive, and a review is needed
  actual_fraud  confirmed deceit, or near-fraud signals that piled up: reported to the GMD and the executive, and the
                consequence for the member's tier follows (and the guarantor's collateral consequence)

The weights and thresholds below are the starting values and are meant to be reviewed.
"""
from datetime import datetime, timedelta

WINDOW_DAYS = 180            # signals older than this stop counting towards the score
NOTICE_AT = 1.0
NEAR_FRAUD_AT = 3.0
ACTUAL_FRAUD_AT = 6.0

# kind: (weight, confirmed_deceit, what it means)
SIGNALS = {
    # procedural slips
    "funding_reminder":              (1.0, False, "The linked account was not funded within the hour; a reminder was sent."),
    "remittance_first_warning":      (1.0, False, "The profit-share remittance was late and a first warning was issued."),
    "not_in_community":              (1.0, False, "The member's Telegram ID is not in the RDS Bubbling Community."),
    "missed_checkin":                (0.25, False, "The member missed a weekly check-in."),
    # signs of intent
    "remittance_final_warning":      (2.0, False, "The profit-share remittance was still late after the first warning."),
    "details_mismatch_first":        (2.0, False, "Details did not match and the one-more-chance rule was used."),
    "guarantor_details_mismatch":    (2.0, False, "The guarantor's details did not match what the member gave."),
    "document_flagged":              (3.0, False, "The document-fraud service flagged an uploaded document."),
    "document_reused":               (3.0, False, "The same document was used in more than one application."),
    "bank_account_mismatch":         (3.0, False, "A payment used an account other than the one registered, or in a different name."),
    "multiple_accounts_suspected":   (3.0, False, "The same person appears to hold more than one RDS profile."),
    "waiver_repeated":               (2.0, False, "Waivers were requested repeatedly for the same rule."),
    "negative_attestation":          (2.0, False, "The guarantor gave a negative character attestation."),
    "face_mismatch":                 (3.0, False, "The selfie did not match the photo on the NIN record after repeated tries."),
    "bank_loan_misuse":              (3.0, False, "The N20,000 deposit loan was not used to place the security deposit in time."),
    "bank_loan_default":             (2.0, False, "The deposit loan was not repaid after the security deposit was forfeited."),
    # confirmed deceit: straight to actual fraud
    "document_forged_confirmed":     (10.0, True, "An uploaded document was confirmed forged or altered."),
    "guarantor_age_deceit":          (10.0, True, "The age claimed for a guarantor differed from the verified age."),
    "second_mismatch_hard_reject":   (10.0, True, "A second mismatch on the same application led to a hard reject."),
    "identity_mismatch_confirmed":   (10.0, True, "The identity or date of birth given did not match official records."),
}
LEVELS = ("clear", "notice", "near_fraud", "actual_fraud")


def assess(events: list[dict], now: datetime) -> dict:
    """events: [{"kind": ..., "at": datetime}]. Returns the level, the score and the reasons."""
    since = now - timedelta(days=WINDOW_DAYS)
    score, reasons, confirmed = 0.0, [], False
    for e in events:
        if e["kind"] not in SIGNALS or e["at"] < since or e["at"] > now:
            continue
        weight, deceit, meaning = SIGNALS[e["kind"]]
        score += weight
        confirmed = confirmed or deceit
        reasons.append(meaning)
    if confirmed or score >= ACTUAL_FRAUD_AT:
        level = "actual_fraud"
    elif score >= NEAR_FRAUD_AT:
        level = "near_fraud"
    elif score >= NOTICE_AT:
        level = "notice"
    else:
        level = "clear"
    return {"level": level, "score": round(score, 2), "confirmed_deceit": confirmed, "reasons": reasons}


def progression(previous_level: str, new_level: str) -> str:
    """escalated | unchanged | cleared"""
    a, b = LEVELS.index(previous_level), LEVELS.index(new_level)
    return "escalated" if b > a else "unchanged" if b == a else "cleared"


def recipients(level: str) -> list[str]:
    """Who is told: a notice goes to the executive; near-fraud and actual fraud go to the GMD and the executive."""
    return {"clear": [], "notice": ["executive"], "near_fraud": ["gmd", "executive"], "actual_fraud": ["gmd", "executive"]}[level]


def recommended_action(level: str, express: bool = False) -> str:
    if express and level == "actual_fraud":
        return ("EXPRESS ADMISSION MEMBER: a confirmed breach of character means a lifetime ban, with no parole and no second opportunity, "
                "with the GMD's approval. No consequence falls on the sponsoring Executive.")
    if express and level == "near_fraud":
        return "Review the member's file now. This is an Express Admission member: there is no waiver."
    return {
        "clear": "No action.",
        "notice": "Keep an eye on it. No action is needed yet.",
        "near_fraud": "Review the member's file and hold any waiver request until the review is done.",
        "actual_fraud": "Apply the consequence for the member's tier and the guarantor's collateral consequence, with the GMD's approval.",
    }[level]


def scan(members: dict, previous_levels: dict, now: datetime, express_ids=frozenset()) -> list[dict]:
    """members: {telegram_id: events}; previous_levels: {telegram_id: level}.
    Returns a report for every member whose level went up (so nobody is reported twice for the same thing)."""
    reports = []
    for tid, events in members.items():
        result = assess(events, now)
        before = previous_levels.get(tid, "clear")
        if progression(before, result["level"]) == "escalated":
            reports.append({"telegram_id": tid, "from": before, "to": result["level"], "score": result["score"],
                            "reasons": result["reasons"], "tell": recipients(result["level"]),
                            "action": recommended_action(result["level"], tid in express_ids), "express": tid in express_ids})
    return reports


def report_text(report: dict, member_name: str) -> str:
    label = {"notice": "NOTICE", "near_fraud": "NEAR-FRAUD", "actual_fraud": "ACTUAL FRAUD"}[report["to"]]
    lines = [f"{label}: {member_name}{' (Express Admission member)' if report.get('express') else ''} moved from {report['from'].replace('_', ' ')} to {report['to'].replace('_', ' ')} (score {report['score']})."]
    lines += [f"- {r}" for r in report["reasons"]]
    lines.append(f"Recommended: {report['action']}")
    return "\n".join(lines)


if __name__ == "__main__":
    from datetime import timezone
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    d = lambda days: now - timedelta(days=days)
    assert assess([], now)["level"] == "clear"
    assert assess([{"kind": "missed_checkin", "at": d(3)}] * 3, now)["level"] == "clear"           # 0.75 is still clear
    assert assess([{"kind": "funding_reminder", "at": d(3)}], now)["level"] == "notice"
    assert assess([{"kind": "remittance_first_warning", "at": d(5)}, {"kind": "remittance_final_warning", "at": d(5)}], now)["level"] == "near_fraud"
    assert assess([{"kind": "document_flagged", "at": d(2)}], now)["level"] == "near_fraud"
    assert assess([{"kind": "document_flagged", "at": d(2)}, {"kind": "bank_account_mismatch", "at": d(1)}], now)["level"] == "actual_fraud"   # piling up
    a = assess([{"kind": "guarantor_age_deceit", "at": d(1)}], now); assert a["level"] == "actual_fraud" and a["confirmed_deceit"]       # one confirmed deceit is enough
    assert assess([{"kind": "document_flagged", "at": d(400)}], now)["level"] == "clear"                                                   # too old to count
    assert progression("clear", "near_fraud") == "escalated" and progression("near_fraud", "near_fraud") == "unchanged" and progression("actual_fraud", "clear") == "cleared"
    assert recipients("notice") == ["executive"] and recipients("near_fraud") == ["gmd", "executive"] and recipients("clear") == []
    ev = {1: [{"kind": "document_flagged", "at": d(1)}], 2: [{"kind": "missed_checkin", "at": d(1)}], 3: [{"kind": "document_forged_confirmed", "at": d(1)}]}
    reps = scan(ev, {1: "near_fraud", 3: "near_fraud"}, now)
    assert [r["telegram_id"] for r in reps] == [3] and reps[0]["to"] == "actual_fraud"                  # 1 is unchanged, 2 is clear, 3 escalated
    assert "ACTUAL FRAUD" in report_text(reps[0], "Ada") and "confirmed forged" in report_text(reps[0], "Ada")
    assert recommended_action("actual_fraud", True).startswith("EXPRESS ADMISSION MEMBER") and "lifetime ban" in recommended_action("actual_fraud", True)
    assert recommended_action("near_fraud", True).endswith("no waiver.") and recommended_action("notice", True) == recommended_action("notice")
    rep = scan({9: [{"kind": "document_forged_confirmed", "at": d(1)}]}, {}, now, express_ids={9})[0]
    assert rep["express"] and "lifetime ban" in rep["action"] and "Express Admission member" in report_text(rep, "Ada")
    print("fraud ladder self-check passed")
