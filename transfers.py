"""Apply daily assignment rules to a copy of the original uploaded amounts."""
import json

FIELDS = ('선불', '착불')

def decode_rule(text):
    if not text:
        return {}
    rule = json.loads(text)
    if not isinstance(rule, dict) or not isinstance(rule.get('fields'), list):
        raise ValueError('이관설정 형식 오류')
    if len(set(rule['fields'])) != len(rule['fields']) or any(f not in FIELDS for f in rule['fields']):
        raise ValueError('이관 항목 오류')
    if rule['fields'] and not rule.get('to'):
        raise ValueError('이관 대상 누락')
    return rule

def apply_transfers(rows):
    result = [dict(row, _source_sales={f:row[f] for f in FIELDS}) for row in rows]
    by_key = {(r['날짜'],r['EM번호']):r for r in result}
    if len(by_key) != len(result):
        raise ValueError('중복 정산 내역')
    active = [r for r in result if r.get('_transfer',{}).get('fields')]
    senders = {(r['날짜'],r['EM번호']) for r in active}
    for source in active:
        rule = source['_transfer']; key = (source['날짜'],rule['to'])
        if key in senders:
            raise ValueError('연속·순환 이관은 지원하지 않습니다. 기존 이관을 취소하세요.')
        if key not in by_key:
            raise ValueError('이관받는 직원의 정산 내역이 없습니다.')
        target = by_key[key]
        for field in rule['fields']:
            amount = source['_source_sales'][field]
            source[field] -= amount
            target[field] += amount
    for row in result:
        row['합계'] = row['선불'] + row['착불'] - row['공제금액']
        row['미입금금액'] = row['합계'] - row.get('입금금액',0)
    return result

def transfer_events(row, names=None):
    """Read both current audit records and the original memo-based rule format."""
    import re
    rule = row.get('_transfer') or {}
    if rule.get('events') is not None:
        return [dict(e) for e in rule['events']]
    if not rule.get('id'):
        return []
    notes = list(rule.get('notes',{}).values())
    note = notes[0] if notes else ''
    fields = rule.get('fields') or [f for f in FIELDS if f+' 전체' in note]
    amounts = {}
    for field in fields:
        match = re.search(re.escape(field)+r' 전체\(설정 시 ([\d,]+)\)', note)
        amounts[field] = int(match.group(1).replace(',','')) if match else row.get('_source_sales',row).get(field,0)
    time = re.search(r'\((\d{4}-\d{2}-\d{2} \d{2}:\d{2})\)\s*$',note)
    target_name = (names or {}).get(rule.get('to'),rule.get('to',''))
    match = re.search(r'\d{4}-\d{2}-\d{2} (.+?)에게 이관',note)
    if match: target_name = match.group(1)
    return [{'id':rule['id'],'day':rule.get('day',row['날짜']),
             'source':row['EM번호'],'source_name':row['성명'],'target':rule.get('to',''),
             'target_name':target_name,'fields':fields,'amounts':amounts,
             'action':'cancel' if '이관취소:' in note else 'transfer','at':time.group(1) if time else '',
             'undoes':''}]

def transfer_history(rows, names=None):
    result = {}; cancelled = set()
    for row in rows:
        for event in transfer_events(row,names):
            result[event['id']] = event
            if event.get('undoes'): cancelled.add(event['undoes'])
    for event in result.values():
        event['status'] = '이관 취소' if event['action']=='cancel' else '취소됨' if event['id'] in cancelled else '적용 중'
    return sorted(result.values(),key=lambda e:(e.get('at',''),e['day'],e['id']),reverse=True)
