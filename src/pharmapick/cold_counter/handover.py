from dataclasses import replace
from .contracts import clean_time


def handover_facts(finding, request):
    catalog = finding.candidate.row['attributes']

    handover = request.facts.get('arrive_at', request.at)
    end = clean_time(catalog['service_ends'], 'service_ends')
    custody = 'chilled-compartment' if request.facts.get('cold_pack') else 'sealed-room-temperature'
    ownership = 'delegate-badge-and-account-code' if request.facts.get('needs_proxy') else 'account-code'
    late_minutes = (end-handover).total_seconds()/60
    assistance = 'queue-officer' if late_minutes <= 15 else 'kiosk-entry'
    return dict(finding.facts, pickup_proof=ownership, compartment=custody,
                late_margin_minutes=late_minutes, assist_channel=assistance)



def attach_handover(finding, request):
    if not finding.eligible:
        return finding
    facts = handover_facts(finding, request)
    return replace(finding, facts=facts)


def explain_limits(findings):
    descriptions = []
    for inspected in findings:
        if not inspected.eligible:
            descriptions.append(inspected.reason)
    return tuple(sorted(set(descriptions)))


from datetime import timedelta


def proof_end(row, request):
    anchor = request.at
    expires = anchor + timedelta(minutes=8)
    event = 'desk-recheck-period'
    that = row.get('attributes', {})
    stops = [('valid_until', row.get('valid_until'), 'published-effective-window')]
    stops.append(('service_ends', that.get('service_ends'), 'dispensing-counter-close'))
    for field, raw, explanation in stops:
        if raw is None:
            continue
        time = clean_time(raw, field)
        if time is None:
            return None, 'invalid_proof_expiry'
        if time < expires:
            expires, event = time, explanation
    if expires <= anchor:
        return None, event
    return expires, event


def validity_evidence(finding, request):
    if not finding.eligible:
        return finding
    closes, explanation = proof_end(finding.candidate.row, request)
    if closes is None:
        return replace(finding, eligible=False, reason=explanation, facts=None)
    payload = dict(finding.facts or {}, proof_expires=closes.isoformat(), proof_boundary=explanation)
    return replace(finding, facts=payload)
