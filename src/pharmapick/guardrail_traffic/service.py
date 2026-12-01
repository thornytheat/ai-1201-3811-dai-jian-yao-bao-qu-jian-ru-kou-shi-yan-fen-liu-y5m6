from .contracts import Selection, assignment_key, eligible, list_rejections, safe_scalar


def selected_item(finding, *, citation=False):
    value = finding.candidate
    row = value.row
    output = {'id': value.identity, 'label': row['label'], 'channels': list(value.channels),
              'value': finding.operational, 'source': finding.source, 'evidence': finding.facts or {},
              'matched_terms': sorted(value.terms)}
    if citation:
        output['quote'] = row.get('text', '')
        output['span'] = row.get('attributes', {}).get('span')
    return output


def choose(findings, request, metadata, runtime):
    rejections = list_rejections(findings)
    approved = eligible(findings)
    ordered, measures = rank(approved, request, metadata, runtime)
    unique = []
    keys = set()
    for item in ordered:
        if item.candidate.identity in keys:
            continue
        keys.add(item.candidate.identity)
        unique.append(item)
        if len(unique) == request.limit:
            break
    evidence = dict(measures, eligible_count=len(approved), unique_selected=len(unique))
    return Selection(tuple(unique), rejections, evidence)


def decision_envelope(selection, request, view, retrieval):
    listed = [selected_item(finding, citation=False) for finding in selection.ordered]
    result = {
        'action': 'route-herbal-pickup' if listed else 'serve-stable-pickup',
        'clinic': request.scope,
        'as_of': request.at.isoformat(),
        'generation': view.generation,
        'cursor': view.cursor,
        'safety_epoch': view.safety_epoch,
        'snapshot': view.digest,
        'pickup_entry': listed,
        'reasons': selection.reasons,
        'selection': selection.evidence,
        'retrieval': retrieval,
    }
    return result


from math import sqrt


def specification(attrs):
    mutex = attrs.get('mutex')
    salt = attrs.get('salt')
    share = attrs.get('variant_basis_points')
    if not isinstance(mutex, str) or not mutex or not isinstance(salt, str) or not salt:
        return None
    if type(share) is not int or not 1 <= share <= 9999:
        return None
    error_limit = safe_scalar(attrs.get('error_limit'), 0.2)
    minimum = safe_scalar(attrs.get('minimum_observations'), 20)
    if not 0 < error_limit <= 1 or not 5 <= minimum <= 5000:
        return None
    return mutex, salt, share, error_limit, minimum


def launch_priority(attrs):
    return safe_scalar(attrs.get('launch_priority'), 0)


def breaker(history, share, error_limit, minimum):
    control, variant, errors = history
    total = control + variant
    if total < minimum:
        return 'warming_up'
    proportion = share / 10000
    expected = total * proportion
    spread = sqrt(total * proportion * (1 - proportion))
    if errors / total > error_limit:
        return 'error_rate_exceeded'
    if abs(variant - expected) > 3.5 * spread:
        return 'sample_ratio_mismatch'
    return 'healthy'


def guarded(item, request, runtime):
    """Resolve one active experiment to its health and arm, or a stable reason."""
    spec = specification(item.candidate.row['attributes'])
    if spec is None:
        return None, {'arm': 'stable', 'reason': 'malformed_policy', 'program': item.candidate.identity}
    mutex, salt, share, error_limit, minimum = spec
    health = breaker(runtime['counts'](item.candidate.identity, request), share, error_limit, minimum)
    if health not in ('warming_up', 'healthy'):
        return None, {'arm': 'stable', 'reason': health, 'program': item.candidate.identity}
    assigned = int(assignment_key(salt, request.scope, request.subject)[:16], 16) * 10000 // (1 << 64)
    arm = 'variant' if assigned < share else 'control'
    return (mutex, salt, share, arm, health, assigned), None


def rank(experiments, request, metadata, runtime):
    if not experiments:
        return (), {'arm': 'stable', 'reason': 'no_eligible_program'}

    pools = {}
    for item in experiments:
        attrs = item.candidate.row.get('attributes', {})
        mutex = attrs.get('mutex')
        if isinstance(mutex, str) and mutex:
            pools.setdefault(mutex, []).append(item)
    if not pools:
        return (), {'arm': 'stable', 'reason': 'mutex_owned_or_malformed_policy'}

    def priority(item):
        return launch_priority(item.candidate.row.get('attributes', {}))

    # Evaluate mutex pools in a fixed order so the same request cannot fill two groups.
    for mutex in sorted(pools):
        ranked = sorted(pools[mutex], key=lambda item: (-priority(item), item.candidate.identity))
        owner = runtime['owner'](request.subject, request.scope, mutex)
        incumbent = next((item for item in ranked if item.candidate.identity == owner), None)
        # A family keeps its program unless a live experiment outranks it. A strictly higher
        # priority takes over at once (no waiting, so the launch does not miss its ramp-up); the
        # old receipt is invalidated instead of being allowed to keep reporting exposure. Once the
        # incumbent is no longer eligible (blocked or expired) it is absent from `ranked`, so any
        # live program can claim the family rather than leaving it stranded on the stable page.
        if incumbent is not None and priority(incumbent) >= priority(ranked[0]):
            winner = incumbent
        else:
            winner = ranked[0]
        resolved, refused = guarded(winner, request, runtime)
        if refused is not None:
            return (), dict(refused, mutex_group=mutex)
        _, _, _, arm, health, assigned = resolved
        stored_arm = runtime['assignment'](request.subject, request.scope, mutex, winner.candidate.identity, arm)
        return [winner], {'arm': stored_arm, 'bucket': assigned, 'program': winner.candidate.identity,
                          'mutex_group': mutex, 'health': health}
    return (), {'arm': 'stable', 'reason': 'mutex_owned_or_malformed_policy'}


def review_offer(selection, request):
    offers = selection.ordered
    if not offers:
        return {'offered': 0, 'handover_ready': False, 'requires_review': sorted(selection.reasons)}
    inspected = set()
    duplicate_ids = set()
    state = []
    for selected in offers:
        evidence = selected.facts or {}
        bank = selected.candidate.identity
        if bank in inspected:
            duplicate_ids.add(bank)
        inspected.add(bank)
        operational_data = {}
        if 'pickup_proof' in evidence:
            operational_data['pickup_identity_proof'] = evidence['pickup_proof']
        if 'compartment' in evidence:
            operational_data['locker_mode'] = evidence['compartment']
        if 'late_margin_minutes' in evidence:
            operational_data['arrival_slack'] = evidence['late_margin_minutes']
        state.append({'choice':bank, 'availability_basis':selected.source, 'handover':operational_data})
    return {'offered':len(inspected), 'handover_ready':not duplicate_ids and all(item['handover'] for item in state),
            'first_action': state[0]['handover'].get('arrival_slack'), 'offer_notes':state}



def verify_handover(decision):
    audit = decision['handover']
    choices = decision['pickup_entry']
    if len(choices) != audit['offered']:
        raise OperationalResultError('receipt_choice_tally_conflict')
    records = audit.get('offer_notes', [])
    if [offer['choice'] for offer in records] != [choice['id'] for choice in choices]:
        raise OperationalResultError('confirmation_order_differs')
    if not choices:
        return {'can_confirm':False, 'policy': 'manual_review'}
    first = records[0]['handover']
    if 'pickup_identity_proof' not in first or 'locker_mode' not in first:
        raise OperationalResultError('missing_pickup_identity_proof_or_locker_mode')
    if not audit['handover_ready']:
        raise OperationalResultError('invalid_arrival_slack_handover')
    return {'can_confirm':True, 'policy':'pickup-entry', 'receipt_field':'pickup_identity_proof',
            'primary':choices[0]['id'], 'arrival_slack':first.get('arrival_slack')}


class OperationalResultError(RuntimeError):
    """A choice and its acceptance evidence must agree before a receipt can be filed."""



def approval_deadline(decision):
    choices = decision['pickup_entry']
    offer_limits = {}
    for item in choices:
        evidence = item.get('evidence', {})
        close = evidence.get('proof_expires')
        if not isinstance(close, str) or close <= decision['as_of']:
            raise OperationalResultError('entrance_proof_has_no_live_window')
        offer_limits[item['id']] = close
    return {'earliest_recheck_at':min(offer_limits.values(), default=None), 'valid_by_choice':offer_limits}
