import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from .guardrail_traffic.contracts import Principal
from .kiosk_enrollments.contracts import ShiftConflict
from .pickup_identity.contracts import InputProblem
from .desk import Desk, demonstration


def document(path):
    if path == '-':
        return json.load(sys.stdin)
    with Path(path).open(encoding='utf-8') as stream:
        return json.load(stream)


def subject_for(args, payload=None):
    subject = args.subject or (payload or {}).get('subject', 'operator')
    groups = frozenset(filter(None, args.groups.split(',')))
    return Principal(subject, groups, True)


def arguments():
    parser = argparse.ArgumentParser(prog='pharmapick', description='代煎药包取件入口实验分流')
    parser.add_argument('--db', default=os.getenv('APP_DB', 'state/pharmapick.sqlite'))
    parser.add_argument('--data', default=os.getenv('APP_DATA', 'sample_data'))
    sub = parser.add_subparsers(dest='operation', required=True)
    sub.add_parser('seed', help='发布开库业务资料')
    sub.add_parser('status', help='查看当前代际、发布游标和停用计数')
    sub.add_parser('history', help='查看最近发布回执')
    sub.add_parser('demo', help='在临时库演示正常决策、变更退化和切回旧版')
    record = sub.add_parser('pickup-entry', help='提交绑定家庭领药账户的取件引导曝光回执决策请求')
    record.add_argument('--from', dest='input', required=True)
    record.add_argument('--groups', default='', help='本地操作者声明经过核验的用户组')
    record.add_argument('--subject')
    event = sub.add_parser('publish', help='发布目录或运行规则变更单')
    event.add_argument('--from', dest='input', required=True)
    restore = sub.add_parser('switch', help='切回旧代际并保留当前停用规则')
    restore.add_argument('--generation', required=True, type=int)
    restore.add_argument('--cursor', required=True, type=int)
    proof = sub.add_parser('receipt', help='读取本人当前版本的决策回执')
    proof.add_argument('--ticket', required=True)
    proof.add_argument('--scope', required=True)
    proof.add_argument('--subject', required=True)
    proof.add_argument('--groups', default='')
    activity = sub.add_parser('activity', help='汇总当前版本的本人裁决')
    activity.add_argument('--scope', required=True)
    activity.add_argument('--subject', required=True)
    activity.add_argument('--groups', default='')
    exposure = sub.add_parser('observe', help='登记客户端实际曝光与失败情况')
    exposure.add_argument('--ticket', required=True)
    exposure.add_argument('--from', dest='input', required=True)
    exposure.add_argument('--subject', required=True)
    exposure.add_argument('--groups', default='')
    accept = sub.add_parser('handoff-kiosk', help='代煎领取窗口交接')
    accept.add_argument('--ticket', required=True)
    accept.add_argument('--choice', required=True)
    accept.add_argument('--scope', required=True)
    accept.add_argument('--subject', required=True)
    accept.add_argument('--groups', default='')
    return parser


def execute(args):
    op = args.operation
    if op == 'demo':
        with TemporaryDirectory(prefix='pharmapick-') as folder:
            return demonstration(args.data, Path(folder)/'demo.sqlite')
    desk = Desk(args.db)
    if op == 'pickup-entry':
        raw = document(args.input)
        if not isinstance(raw, dict):
            raise InputProblem('expected_object', 'request')
        return desk.query(raw, subject_for(args, raw))
    if op == 'seed':
        return desk.seed(args.data)
    if op == 'status':
        return desk.status()
    if op == 'history':
        return {'editions': desk.history()}
    if op == 'publish':
        return desk.publish(document(args.input))
    if op == 'switch':
        return desk.rollback(args.generation, args.cursor)
    if op == 'receipt':
        return desk.receipt(args.ticket, args.scope, subject_for(args))
    if op == 'activity':
        return desk.activity(args.scope, subject_for(args))
    if op == 'observe':
        return desk.observe(args.ticket, document(args.input), subject_for(args))
    if op == 'handoff-kiosk':
        return desk.handover(args.ticket, args.scope, {'choice':args.choice}, subject_for(args))
    raise ValueError(f'unknown operation {op}')


def main(argv=None):
    args = arguments().parse_args(argv)
    try:
        response = execute(args)
    except InputProblem as error:
        print(json.dumps({'reason': error.code, 'field': error.field}, ensure_ascii=False), file=sys.stderr)
        return 2
    except ShiftConflict as error:
        print(json.dumps({'reason': error.code, 'cursor': error.head}), file=sys.stderr)
        return 3
    except (OSError, ValueError, sqlite3.Error) as error:
        print(json.dumps({'reason': 'operation_failed', 'detail': str(error)}, ensure_ascii=False), file=sys.stderr)
        return 4
    print(json.dumps(response, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
