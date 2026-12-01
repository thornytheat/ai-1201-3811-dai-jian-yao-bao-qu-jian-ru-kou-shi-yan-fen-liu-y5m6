from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace

import pytest

from pharmapick.desk import Desk
from pharmapick.kiosk_enrollments.contracts import ShiftConflict
from pharmapick.pickup_identity.contracts import InputProblem


def test_same_request_replays_receipt_after_restart(desk, payload, principal):
    original = desk.query(payload, principal)
    reopened = Desk(desk.editions.path)
    later = reopened.query(deepcopy(payload), principal)
    assert later == original
    restored = reopened.receipt(later['receipt'], payload['clinic'], principal)
    assert restored['pickup_entry'] == original['pickup_entry']


def test_ticket_cannot_cross_audience_or_subject(desk, payload, principal):
    ticket = desk.query(payload, principal)['receipt']
    guest = replace(principal, groups=frozenset())
    outsider = replace(principal, subject='shift-visitor')
    for person in (guest, outsider):
        with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
            desk.receipt(ticket, payload['clinic'], person)
    assert desk.activity(payload['clinic'], outsider)['counts'] == {}


def test_changed_generation_invalidates_materialized_receipt(desk, payload, principal, incident):
    decision = desk.query(payload, principal)
    desk.publish(incident)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.receipt(decision['receipt'], payload['clinic'], principal)
    revised = desk.query(payload, principal)
    assert revised['receipt'] != decision['receipt']
    assert revised['cursor'] == 2
    assert revised['generation'] == 2


def test_idempotency_key_rejects_different_query_in_same_generation(desk, payload, principal):
    desk.query(payload, principal)
    with pytest.raises(ShiftConflict, match='request_id_reused'):
        desk.query(dict(payload, text='another time'), principal)
    assert sum(desk.activity(payload['clinic'], principal)['counts'].values()) == 1


def test_concurrent_receipt_retries_produce_one_business_action(desk, payload, principal):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: desk.query(payload, principal), range(8)))
    tickets = {entry['receipt'] for entry in results}
    assert len(tickets) == 1
    assert sum(desk.activity(payload['clinic'], principal)['counts'].values()) == 1


def test_independent_queries_do_not_share_operational_candidates(desk, payload, principal):
    single = desk.query(payload, principal)
    other = dict(payload, request_id='another-realm', **{'clinic':'separate-branch'})
    outside = desk.query(other, principal)
    replay = desk.query(payload, principal)
    assert 'entrance-001' not in {row['id'] for row in outside['pickup_entry']}
    assert replay == single
    assert outside['receipt'] != single['receipt']

from dataclasses import replace
from datetime import datetime, timezone


def test_persistent_mutex_reuses_subject_assignment_across_restarts(desk, payload, principal, opening):
    from pharmapick.desk import Desk
    original = desk.query(payload, principal)
    reopened = Desk(desk.editions.path)
    next_ = reopened.query(dict(payload, request_id='same-subject'), principal)
    for field in ('arm', 'program', 'mutex_group'):
        assert next_['selection'][field] == original['selection'][field]
    assert next_['receipt'] != original['receipt']


def test_real_exposures_trip_breaker_and_retry_cannot_double_count(desk, payload, principal):
    moment = datetime(2030, 6, 5, 14, tzinfo=timezone.utc)
    for i in range(5):
        person = replace(principal, subject=f'ledger-user-{i}')
        result = desk.query(dict(payload, subject=person.subject, request_id=f'visibility-{i}'), person)
        report = {'at': payload['at'], 'failed': True}
        one = desk.observe(result['receipt'], report, person, clock=moment)
        replay = desk.observe(result['receipt'], report, person, clock=moment)
        assert one['changed'] is True
        assert replay['changed'] is False
    routed = desk.query(dict(payload, request_id='after-errors'), principal)
    assert routed['selection']['arm'] == 'stable'
    assert routed['selection']['reason'] == 'error_rate_exceeded'
    assert routed['pickup_entry'] == []
