from copy import deepcopy

from pharmapick.guardrail_traffic.service import breaker


def test_higher_priority_program_takes_over_a_family_that_already_joined(desk, payload, principal, opening):
    before = desk.query(payload, principal)
    new_program = deepcopy(opening['changes'][0])
    new_program['id'] = 'new-program'
    new_program['body']['attributes']['launch_priority'] = 100
    desk.publish({'publication': 'propose-replacement', 'expected_cursor': 1, 'changes': [new_program]})
    rerouted = desk.query(dict(payload, request_id='after-new-program'), principal)
    assert before['selection']['program'] == 'entrance-001'
    assert rerouted['selection']['program'] == 'new-program'
    assert rerouted['selection']['mutex_group'] == before['selection']['mutex_group']
    assert rerouted['pickup_entry'][0]['id'] == 'new-program'


def test_equal_priority_keeps_the_family_on_its_first_program(desk, payload, principal, opening):
    before = desk.query(payload, principal)
    duplicate = deepcopy(opening['changes'][0])
    duplicate['id'] = 'same-priority'
    desk.publish({'publication': 'equal-priority', 'expected_cursor': 1, 'changes': [duplicate]})
    again = desk.query(dict(payload, request_id='same-priority'), principal)
    assert again['selection']['program'] == before['selection']['program']
    assert again['pickup_entry'][0]['id'] == 'entrance-001'


def test_sample_ratio_breaker_waits_for_sufficient_actual_exposures():
    assert breaker((1, 0, 0), 5000, .2, 5) == 'warming_up'
    assert breaker((8, 8, 0), 5000, .2, 5) == 'healthy'
    assert breaker((45, 1, 0), 5000, .2, 5) == 'sample_ratio_mismatch'
    assert breaker((12, 10, 5), 5000, .2, 5) == 'error_rate_exceeded'
