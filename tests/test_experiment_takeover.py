"""取件入口实验接管与观测窗唯一性的验收场景。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from pharmapick.desk import Desk
from pharmapick.guardrail_traffic.contracts import assignment_key
from pharmapick.pickup_identity.contracts import InputProblem


CLOCK = datetime(2030, 6, 5, 14, 5, tzinfo=timezone.utc)


def higher_priority(opening, identity='entrance-new', priority=100, **attributes):
    change = deepcopy(opening['changes'][0])
    change['id'] = identity
    change['body']['label'] = f'Pickup kiosk family access flow / {identity}'
    change['body']['attributes']['launch_priority'] = priority
    change['body']['attributes'].update(attributes)
    return change


def test_priority_launch_reaches_family_that_joined_the_previous_experiment(desk, payload, principal, opening):
    before = desk.query(payload, principal)
    assert before['pickup_entry'][0]['id'] == 'entrance-001'

    desk.publish({'publication': 'new-launch', 'expected_cursor': 1,
                  'changes': [higher_priority(opening)]})
    after = desk.query(dict(payload, request_id='after-launch'), principal)

    assert after['selection']['program'] == 'entrance-new'
    assert after['selection']['mutex_group'] == before['selection']['mutex_group']
    assert after['pickup_entry'][0]['id'] == 'entrance-new'


def test_old_receipt_cannot_report_exposure_after_its_family_was_taken_over(
        desk, payload, principal, opening):
    old = desk.query(payload, principal)
    desk.publish({'publication': 'new-launch', 'expected_cursor': 1,
                  'changes': [higher_priority(opening)]})
    new = desk.query(dict(payload, request_id='after-launch'), principal)

    report = {'at': payload['at'], 'failed': False}
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.observe(old['receipt'], report, principal, clock=CLOCK)
    accepted = desk.observe(new['receipt'], report, principal, clock=CLOCK)
    assert accepted['changed'] is True


def test_superseded_receipt_is_not_readable_or_confirmable(desk, payload, principal, opening):
    old = desk.query(payload, principal)
    desk.publish({'publication': 'new-launch', 'expected_cursor': 1,
                  'changes': [higher_priority(opening)]})
    desk.query(dict(payload, request_id='after-launch'), principal)

    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.receipt(old['receipt'], payload['clinic'], principal, clock=CLOCK)
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.handover(old['receipt'], payload['clinic'], {'choice': 'entrance-001'}, principal, clock=CLOCK)


def test_one_family_has_one_owner_when_both_ends_request_at_once(desk, payload, principal, opening):
    first = desk.query(payload, principal)
    desk.publish({'publication': 'new-launch', 'expected_cursor': 1,
                  'changes': [higher_priority(opening)]})

    def call(label):
        return desk.query(dict(payload, request_id=label), principal)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(call, ('end-north', 'end-south')))

    owners = {entry['selection']['program'] for entry in results}
    assert owners == {'entrance-new'}
    with desk.editions.connection() as con:
        rows = con.execute('SELECT program FROM entrance_assignments WHERE scope=? AND subject=? AND mutex=?',
                           (payload['clinic'], principal.subject, first['selection']['mutex_group'])).fetchall()
    assert [row['program'] for row in rows] == ['entrance-new']


def test_bucket_and_arm_are_stable_for_fixed_inputs_across_terminals(desk, payload, principal, opening):
    first = desk.query(payload, principal)
    identification = opening['changes'][0]['body']['attributes']
    expected = int(assignment_key(identification['salt'], payload['clinic'], principal.subject)[:16], 16) \
        * 10000 // (1 << 64)
    assert first['selection']['bucket'] == expected
    assert first['selection']['arm'] == ('variant' if expected < identification['variant_basis_points'] else 'control')

    # A second terminal may use another local clock/idempotency key, yet the family keeps its bucket.
    other = dict(payload, request_id='other-terminal', text='pickup kiosk')
    second = Desk(desk.editions.path).query(other, principal)
    assert second['selection']['program'] == first['selection']['program']
    assert second['selection']['arm'] == first['selection']['arm']
    assert second['selection']['bucket'] == first['selection']['bucket']


def test_family_is_not_stranded_when_its_program_is_retired(desk, payload, principal, opening):
    before = desk.query(payload, principal)
    assert before['selection']['program'] == 'entrance-001'
    replacement = higher_priority(opening, priority=100)
    stop = {'id': 'retire-first', 'kind': 'block', 'op': 'put',
            'body': {'scope': payload['clinic'], 'target': 'entrance-001'}}
    desk.publish({'publication': 'retire-and-launch', 'expected_cursor': 1,
                  'changes': [replacement, stop]})
    moved = desk.query(dict(payload, request_id='after-retire'), principal)
    assert moved['selection']['program'] == 'entrance-new'
    assert moved['pickup_entry'][0]['id'] == 'entrance-new'


def test_malformed_policy_on_taking_over_experiment_falls_back_to_stable_page(
        desk, payload, principal, opening):
    desk.query(payload, principal)
    broken = higher_priority(opening, variant_basis_points=0)
    desk.publish({'publication': 'broken-launch', 'expected_cursor': 1, 'changes': [broken]})

    refused = desk.query(dict(payload, request_id='broken-launch'), principal)
    assert refused['action'] == 'serve-stable-pickup'
    assert refused['pickup_entry'] == []
    assert refused['selection']['arm'] == 'stable'
    assert refused['selection']['reason'] == 'malformed_policy'


def test_family_holding_old_receipt_requests_from_both_ends_after_takeover(
        desk, payload, principal, opening):
    old = desk.query(payload, principal)
    desk.publish({'publication': 'new-launch', 'expected_cursor': 1,
                  'changes': [higher_priority(opening)]})

    def call(label):
        return desk.query(dict(payload, request_id=label), principal)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ends = list(pool.map(call, ('north-desk', 'south-desk')))

    assert {entry['selection']['program'] for entry in ends} == {'entrance-new'}
    assert {entry['selection']['mutex_group'] for entry in ends} == {old['selection']['mutex_group']}
    with pytest.raises(InputProblem, match='unknown_or_invalidated_receipt'):
        desk.observe(old['receipt'], {'at': payload['at'], 'failed': False}, principal, clock=CLOCK)
    for entry in ends:
        assert desk.observe(entry['receipt'], {'at': payload['at'], 'failed': False},
                            principal, clock=CLOCK)['accepted']
