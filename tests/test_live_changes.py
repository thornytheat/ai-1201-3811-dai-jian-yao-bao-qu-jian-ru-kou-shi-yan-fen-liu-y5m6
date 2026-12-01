from copy import deepcopy
from dataclasses import replace

from pharmapick.guardrail_traffic.service import breaker


def test_different_program_cannot_take_over_persisted_mutex(desk, payload, principal, opening):
    before = desk.query(payload,principal)
    duplicate = deepcopy(opening['changes'][0])
    duplicate['id']='new-program'
    duplicate['body']['attributes']['launch_priority']=100
    stop = {'id':'retire-first-program','kind':'block','op':'put',
            'body':{'scope':payload['clinic'],'target':'entrance-001'}}
    desk.publish({'publication':'propose-replacement','expected_cursor':1,'changes':[duplicate,stop]})
    rerouted = desk.query(payload,principal)
    assert before['selection']['program'] == 'entrance-001'
    assert rerouted['selection']['arm'] == 'stable'
    another = replace(principal,subject='new-payer')
    new_subject = desk.query(dict(payload,subject=another.subject,request_id='new-program'),another)
    assert new_subject['selection']['program'] == 'new-program'
    assert new_subject['selection']['arm'] in ('variant','control')


def test_sample_ratio_breaker_waits_for_sufficient_actual_exposures():
    assert breaker((1, 0, 0), 5000, .2, 5) == 'warming_up'
    assert breaker((8, 8, 0), 5000, .2, 5) == 'healthy'
    assert breaker((45, 1, 0), 5000, .2, 5) == 'sample_ratio_mismatch'
    assert breaker((12, 10, 5), 5000, .2, 5) == 'error_rate_exceeded'
