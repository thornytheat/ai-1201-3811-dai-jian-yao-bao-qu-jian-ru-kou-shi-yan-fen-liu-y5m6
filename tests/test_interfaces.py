import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from pharmapick.api import create_app


DATA = Path(__file__).resolve().parents[1] / 'sample_data'


def test_docs_discover_named_domain_command(desk):
    with TestClient(create_app(desk.editions.path)) as client:
        assert client.get('/docs').status_code == 200
        schema = client.get('/openapi.json').json()
        assert f'/entrance/pickup-entry' in schema['paths']
        assert client.get('/health').json()['generation'] == 1


def test_http_operator_publishes_and_account_groups_are_not_caller_supplied(desk, opening, payload, monkeypatch):
    monkeypatch.setenv('APP_OPERATOR_TOKEN', 'local-process-check')
    monkeypatch.setenv('APP_OPERATOR_GROUPS', 'entrance-desk')
    with TestClient(create_app(desk.editions.path)) as client:
        blocked = client.post('/entrance/publications', json=opening)
        assert blocked.status_code == 403
        rejected = client.post('/entrance/pickup-entry', json=payload)
        assert rejected.status_code == 403
        auth = {'Authorization':'Bearer local-process-check'}
        current = client.post('/entrance/pickup-entry', json=payload, headers=auth)
        assert current.status_code == 200, current.text
        assert current.json()['action'] == 'route-herbal-pickup'
        assert current.json()['pickup_entry'][0]['id'] == 'entrance-001'


def test_stale_http_switch_returns_actual_cursor(desk, monkeypatch):
    monkeypatch.setenv('APP_OPERATOR_TOKEN', 'operator-testing')
    with TestClient(create_app(desk.editions.path)) as client:
        mismatch = client.post('/entrance/edition-switch', headers={'Authorization':'Bearer operator-testing'},
                               json={'generation':1,'expected_cursor':0})
    assert mismatch.status_code == 409
    assert mismatch.json() == {'reason':'stale_cursor','cursor':1}


def test_cli_demonstrates_normal_change_and_switch_from_real_files(tmp_path):
    user_db = tmp_path / 'active.sqlite'
    run = subprocess.run([sys.executable, '-m', 'pharmapick.cli', '--db', str(user_db), '--data', str(DATA), 'demo'],
                         text=True, capture_output=True, check=True, timeout=10, env=os.environ | {'PYTHONPATH':str(DATA.parent/'src')})
    response = json.loads(run.stdout)
    assert response['normal']['action'] == 'route-herbal-pickup'
    assert response['incident']['quarantined'][0]['reason'] == 'missing_label'
    assert response['degraded']['generation'] == 2
    assert response['after_switch']['generation'] == 1
    assert response['after_switch']['cursor'] == 3
    assert not user_db.exists()
    assert response['after_switch']['action'] == 'serve-stable-pickup'


def test_bad_cli_submission_returns_json_and_distinct_exit_status(tmp_path):
    db = tmp_path / 'empty.sqlite'
    args = [sys.executable, '-m', 'pharmapick.cli', '--db', str(db), 'pickup-entry', '--from', '-']
    finished = subprocess.run(args, input='{"subject":"operator"}', text=True, capture_output=True, timeout=8, env=os.environ | {'PYTHONPATH':str(DATA.parent/'src')})
    assert finished.returncode == 2
    assert json.loads(finished.stderr) == {'reason':'invalid_identifier','field':'clinic'}
    assert finished.stdout == ''
