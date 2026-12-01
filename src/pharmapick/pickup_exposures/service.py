import json
from secrets import token_hex
from .contracts import audience_signature, input_signature, same_edition, same_principal, ticket_id
from ..pickup_identity.contracts import InputProblem
from ..kiosk_enrollments.contracts import ShiftConflict, serialize


LOG_DDL = """
CREATE TABLE IF NOT EXISTS entrance_receipts (
    ticket TEXT PRIMARY KEY, subject TEXT NOT NULL, scope TEXT NOT NULL,
    audience TEXT NOT NULL, generation INTEGER NOT NULL, cursor INTEGER NOT NULL,
    safety_epoch INTEGER NOT NULL, request_hash TEXT NOT NULL, created TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS entrance_subject_receipts ON entrance_receipts(scope, subject, cursor, created);
"""


def setup(con):
    con.executescript(LOG_DDL)
    con.executescript(OPERATIONS_DDL)
    con.executescript(FOLLOWUP_DDL)
    con.executescript(EVENT_DDL)


def look_up(con, ticket):
    return con.execute('SELECT * FROM entrance_receipts WHERE ticket=?', (ticket,)).fetchone()


def check_replay(con, request, principal, view, payload):
    identity = ticket_id(request, principal, view) if request.request_id is not None else token_hex(14)
    existing = look_up(con, identity)
    if existing is None:
        return identity, None
    if not same_principal(existing, principal) or not same_edition(existing, view):
        raise ShiftConflict('receipt_identity_conflict', head=view.cursor)
    if existing['request_hash'] != input_signature(payload):
        raise ShiftConflict('request_id_reused', head=view.cursor)
    recorded = json.loads(existing['result'])
    if (safety_changed(recorded, view) or potential_expiry(recorded, request.at)
            or assignment_superseded(con, existing, recorded)):
        raise ShiftConflict('request_receipt_expired', head=view.cursor)
    return identity, recorded


def file_receipt(con, evidence, request, principal, view, payload, ticket):
    result = dict(evidence, receipt=ticket)
    con.execute('INSERT INTO entrance_receipts VALUES (?,?,?,?,?,?,?,?,?,?)',
                (ticket, principal.subject, request.scope, audience_signature(principal.groups),
                 view.generation, view.cursor, view.safety_epoch, input_signature(payload),
                 request.at.isoformat(), serialize(result)))
    store_duty_projection(con, ticket, result)
    return result


def open_receipt(con, ticket, principal, view):
    stored = look_up(con, ticket)
    if stored is not None and same_principal(stored, principal) and same_edition(stored, view):
        saved = json.loads(stored['result'])
        if not safety_changed(saved, view) and not assignment_superseded(con, stored, saved):
            return saved
    return None


def assignment_superseded(con, stored, result):
    """True once another experiment has taken over this family's group slot."""
    selection = result.get('selection') or {}
    program, mutex = selection.get('program'), selection.get('mutex_group')
    if not isinstance(program, str) or not isinstance(mutex, str) or not mutex:
        return False
    held = con.execute('SELECT program FROM entrance_assignments WHERE scope=? AND subject=? AND mutex=?',
                       (stored['scope'], stored['subject'], mutex)).fetchone()
    return held is None or held['program'] != program


def summarize(con, principal, scope, view):
    counters = {}
    for row in con.execute('SELECT result FROM entrance_receipts WHERE scope=? AND subject=? AND audience=? AND cursor=? LIMIT 500',
                           (scope, principal.subject, audience_signature(principal.groups), view.cursor)):
        action = json.loads(row['result'])['action']
        counters[action] = counters.get(action, 0) + 1
    return {'counts': counters, 'cursor': view.cursor, 'generation': view.generation,
            'duty_readings': duty_readings(con, scope, principal, view.cursor),
            'recent_handovers': handover_history(con, principal, scope, view.cursor)}


from datetime import timedelta

EVENT_DDL = """
CREATE TABLE IF NOT EXISTS entrance_assignments (
    scope TEXT NOT NULL, subject TEXT NOT NULL, mutex TEXT NOT NULL,
    program TEXT NOT NULL, arm TEXT NOT NULL, PRIMARY KEY(scope,subject,mutex)
);
CREATE TABLE IF NOT EXISTS entrance_exposures (
    receipt TEXT PRIMARY KEY REFERENCES entrance_receipts(ticket),
    program TEXT NOT NULL, scope TEXT NOT NULL, arm TEXT NOT NULL,
    occurred TEXT NOT NULL, failed INTEGER NOT NULL CHECK(failed IN (0,1))
);
CREATE INDEX IF NOT EXISTS entrance_exposure_window ON entrance_exposures(program, scope, occurred);
"""


def session(con):
    def stored(subject, scope, mutex):
        return con.execute('SELECT program, arm FROM entrance_assignments WHERE scope=? AND subject=? AND mutex=?',
                           (scope, subject, mutex)).fetchone()

    def owner(subject, scope, mutex):
        row = stored(subject, scope, mutex)
        return row['program'] if row is not None else None

    def assign(subject, scope, mutex, program, arm):
        # The rank stage already decided whether a live experiment outranks the incumbent, so the
        # winner takes the slot atomically. The (scope,subject,mutex) key keeps one holder per
        # family. Once a family is on a program its arm is frozen, so changing terminals or
        # replaying the same configuration cannot move it to another bucket.
        existing = stored(subject, scope, mutex)
        if existing is not None and existing['program'] == program:
            return existing['arm']
        con.execute('INSERT INTO entrance_assignments VALUES (?,?,?,?,?) '
                    'ON CONFLICT(scope,subject,mutex) DO UPDATE SET program=excluded.program, arm=excluded.arm',
                    (scope, subject, mutex, program, arm))
        return stored(subject, scope, mutex)['arm']

    def counts(program, request):
        cut = request.at - timedelta(minutes=35)
        # Only families still assigned to this program count, so a takeover cannot make one
        # family a sample of two experiments inside the same observation window.
        values = con.execute(
            'SELECT e.arm AS arm, COUNT(*) AS observations, SUM(e.failed) AS errors '
            'FROM entrance_exposures e '
            'JOIN entrance_receipts r ON r.ticket=e.receipt '
            'WHERE e.program=? AND e.scope=? AND e.occurred>? AND e.occurred<=? '
            'AND EXISTS (SELECT 1 FROM entrance_assignments a WHERE a.scope=e.scope '
            'AND a.subject=r.subject AND a.program=e.program) GROUP BY e.arm',
            (program, request.scope, cut.isoformat(), request.at.isoformat()),
        ).fetchall()
        groups = {row['arm']: row['observations'] for row in values}
        return groups.get('control', 0), groups.get('variant', 0), sum(row['errors'] for row in values)

    return {'owner': owner, 'assignment': assign, 'counts': counts}


def record_exposure(con, ticket, principal, at, failed, received_at):
    from ..pickup_identity.contracts import instant
    if type(failed) is not bool:
        raise InputProblem('boolean_required', 'failed')
    receipt = look_up(con, ticket)
    if receipt is None or (not principal.operator and not same_principal(receipt, principal)):
        raise InputProblem('unknown_receipt', 'receipt')
    recorded_at = instant(receipt['created'])
    if not recorded_at <= at <= min(received_at, recorded_at + timedelta(minutes=15)):
        raise InputProblem('observation_outside_receipt_window', 'at')
    selection = json.loads(receipt['result'])['selection']
    arm, program = selection.get('arm'), selection.get('program')
    if arm not in ('control', 'variant') or not program:
        raise InputProblem('receipt_was_not_exposed_to_experiment', 'receipt')
    # A receipt only reports exposure while its program still owns the family's group slot.
    # Otherwise a family that switched after a takeover would count as a sample of two programs.
    mutex = selection.get('mutex_group')
    held = None if not isinstance(mutex, str) or not mutex else con.execute(
        'SELECT program FROM entrance_assignments WHERE scope=? AND subject=? AND mutex=?',
        (receipt['scope'], receipt['subject'], mutex)).fetchone()
    if held is None or held['program'] != program:
        raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
    prior = con.execute('SELECT occurred, failed FROM entrance_exposures WHERE receipt=?', (ticket,)).fetchone()
    if prior is not None:
        if (prior['occurred'], prior['failed']) != (at.isoformat(), int(failed)):
            raise ShiftConflict('exposure_already_registered', head=receipt['cursor'])
        return {'accepted': True, 'receipt': ticket, 'arm': arm, 'changed': False}
    con.execute('INSERT INTO entrance_exposures VALUES (?,?,?,?,?,?)',
                (ticket, program, receipt['scope'], arm, at.isoformat(), int(failed)))
    return {'accepted': True, 'receipt': ticket, 'arm': arm, 'changed': True}


OPERATIONS_DDL = """
CREATE TABLE IF NOT EXISTS entrance_duty_projection (
    receipt TEXT NOT NULL REFERENCES entrance_receipts(ticket) ON DELETE CASCADE,
    choice_id TEXT NOT NULL, choice_position INTEGER NOT NULL,
    label TEXT NOT NULL, source TEXT, operational_value REAL,
    dispensing_counter TEXT,
    locker_service_end TEXT,
    PRIMARY KEY(receipt, choice_id)
);
"""


def operational_evidence(item):
    source = item['evidence']
    dispensing_counter = source.get('counter_group')
    locker_service_end = source.get('service_ends')
    return (
        dispensing_counter,
        locker_service_end,
    )


def store_duty_projection(con, ticket, outcome):
    for position, choice in enumerate(outcome['pickup_entry'], start=1):
        detail = operational_evidence(choice)
        con.execute(
            'INSERT INTO entrance_duty_projection VALUES (?,?,?,?,?,?,?,?)',
            (ticket, choice['id'], position, choice['label'], choice['source'], choice['value'], *detail),
        )


def duty_readings(con, scope, principal, cursor):
    return dict(con.execute("""
        SELECT COUNT(*) AS offered_choices,
            COUNT(DISTINCT dispensing_counter) AS distinct_dispensing_counter,
            MIN(locker_service_end) AS first_locker_service_end,
            MAX(locker_service_end) AS last_locker_service_end
        FROM entrance_duty_projection offer
        JOIN entrance_receipts review ON review.ticket=offer.receipt
        WHERE review.scope=? AND review.subject=? AND review.audience=? AND review.cursor=?
        """, (scope, principal.subject, audience_signature(principal.groups), cursor)).fetchone())


from ..pickup_identity.contracts import key


FOLLOWUP_DDL = """
CREATE TABLE IF NOT EXISTS entrance_duty_acceptance (
    origin TEXT NOT NULL REFERENCES entrance_receipts(ticket),
    entrance_choice TEXT NOT NULL, operator_subject TEXT NOT NULL,
    checked_at TEXT NOT NULL, pickup_proof TEXT NOT NULL,
    PRIMARY KEY(origin, entrance_choice)
);
CREATE INDEX IF NOT EXISTS entrance_handover_clock ON entrance_duty_acceptance(checked_at);
"""


def register_handover(con, receipt, choice, scope, view, principal, moment):
    key(choice, 'entrance_choice')
    source = open_receipt(con, receipt, principal, view)
    if source is None or source['clinic'] != scope:
        raise InputProblem('unknown_or_invalidated_receipt', 'receipt')
    limit = source['decision_window']['valid_by_choice'].get(choice)
    if limit is not None and not source['as_of'] <= moment.isoformat() < limit:
        raise InputProblem('handover_outside_current_proof_window', 'choice')
    if choice in view.masked:
        raise ShiftConflict('entrance_choice_on_operational_hold', head=view.cursor)
    candidates = [entry for entry in source['pickup_entry'] if entry['id'] == choice]
    if len(candidates) != 1:
        raise InputProblem('not_on_entrance_decision', 'choice')
    evidence = candidates[0]['evidence']
    if 'pickup_proof' not in evidence:
        raise InputProblem('missing_pickup_proof', 'evidence')
    marker = serialize(evidence['pickup_proof'])
    sql = ('INSERT OR IGNORE INTO entrance_duty_acceptance '
           '(origin,entrance_choice,operator_subject,checked_at,pickup_proof) VALUES (?,?,?,?,?)')
    status = con.execute(sql, (receipt, choice, principal.subject, moment.isoformat(), marker))
    recorded = con.execute('SELECT * FROM entrance_duty_acceptance WHERE origin=? AND entrance_choice=?',
                           (receipt, choice)).fetchone()
    return {'receipt': receipt, 'entrance_choice': choice, 'action': 'handoff-kiosk', 'label': '代煎领取窗口交接',
             'first_checked_at': recorded['checked_at'], 'changed':status.rowcount == 1,
             'pickup_proof':json.loads(recorded['pickup_proof']), 'cursor':view.cursor}


def handover_history(con, principal, scope, cursor):
    query = """SELECT h.entrance_choice, h.checked_at, h.pickup_proof
        FROM entrance_duty_acceptance h JOIN entrance_receipts r ON r.ticket=h.origin
        WHERE r.scope=? AND r.subject=? AND r.audience=? AND r.cursor=?
        ORDER BY h.checked_at DESC, h.entrance_choice LIMIT 40"""
    values = con.execute(query, (scope, principal.subject, audience_signature(principal.groups), cursor))
    return [dict(row) | {'pickup_proof':json.loads(row['pickup_proof'])} for row in values]



def safety_changed(result, view):
    return any(choice['id'] in view.masked for choice in result.get('pickup_entry', ()))


def potential_expiry(result, at):
    deadline = result.get('decision_window', {}).get('earliest_recheck_at')
    return deadline is not None and at.isoformat() >= deadline
