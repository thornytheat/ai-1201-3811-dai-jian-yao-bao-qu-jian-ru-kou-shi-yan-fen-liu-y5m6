from .handover import attach_handover, validity_evidence
from .contracts import Finding, clean_time, number, private_groups
from ..family_buckets.contracts import reachable


def admit(candidate, view, request, groups):
    row = candidate.row
    if candidate.identity in view.masked:
        return Finding(candidate, False, 'operational_hold')
    if not reachable(row, request):
        return Finding(candidate, False, 'outside_effective_scope')
    required = private_groups(row)
    if required and required.isdisjoint(groups):
        return Finding(candidate, False, 'restricted_material')
    attributes = row.get('attributes', {})
    reason, value, evidence = check(attributes, request.facts, request.at)
    if reason:
        return Finding(candidate, False, reason)
    return attach_handover(Finding(candidate, True, 'admissible', value, 'catalog', evidence), request)


def evaluate(candidates, view, request, groups):
    return [validity_evidence(admit(candidate, view, request, groups), request) for candidate in candidates]


def check(route, client, at):
    if client.get('needs_proxy') and route.get('proxy_supported') is not True:
        return 'proxy_verification_required', None, None
    if client.get('cold_pack') and route.get('refrigerated') is not True:
        return 'temperature_control_unavailable', None, None
    threshold = number(route, 'remaining_pickups', minimum=1, maximum=2000)
    if threshold is None:
        return 'pickup_window_full', None, None
    end = clean_time(route.get('service_ends'), 'service_ends')
    if end is None or end <= at:
        return 'pickup_service_closed', None, None
    if client.get('arrive_at', at) >= end:
        return 'pickup_after_service_hours', None, None
    return None, threshold, {'counter_group': route.get('counter_group'), 'service_ends': end.isoformat()}



def duty_review(findings, request):
    count = {}
    for finding in findings:
        if not finding.eligible:
            count[finding.reason] = count.get(finding.reason, 0) + 1
    result = {'observed':len(findings), 'admissible':len(findings)-sum(count.values())}
    if result['admissible']:
        return result
    missing = []
    intake = request.facts
    if 'kiosk_type' not in intake:
        missing.append('kiosk_type')
    if 'needs_proxy' not in intake:
        missing.append('needs_proxy')
    if 'cold_pack' not in intake:
        missing.append('cold_pack')
    highest = min(count, key=lambda reason: (-count[reason], reason), default='no_live_candidate')
    result.update(top_blocker=highest, unresolved_fields=missing, operator_action='请核对代取授权并确认药包运输温区')
    return result
